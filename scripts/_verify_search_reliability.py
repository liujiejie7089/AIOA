# -*- coding: utf-8 -*-
"""联网检索可靠性端到端哨兵（2026-12-05）。

用户反馈「模型回答效果一般且找不到答案」后改造的四项，**抓 SSE 帧**验证，不看 UI：
  [S1] 搜索结果带 score / authority / matchedTerms，顶层 relevance 有 verdict + advice；
  [S2] 评估日志三类信息**分开**下发（search.eval 的 query / score / verdict 三个 stage）；
  [S3] 搜索轮次上限：模型连发 web_search，第 4 次被拦（不执行、但回注「已达上限」而非空结果）；
  [S4] web_fetch 不计入搜索轮次（上限后仍可执行）；
  [S5] 跑题结果触发工具内缩短重查（rewrittenFrom 回显），不把「查询形态问题」当「网上没有」。

实现方式：FastAPI TestClient 在**进程内**起真实路由，只桩「模型解析 + 上游 HTTP + 搜索页 HTML」
—— 路由、SSE 帧化、图、tools 节点闸门全是真的。

用法：`./agent/.venv/Scripts/python.exe scripts/_verify_search_reliability.py`
退出码 0 = 全过。
"""
from __future__ import annotations

try:
    import sys
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

os.environ["AIOS_HITL"] = "true"
os.environ["AIOS_CHECKPOINT_URL"] = ""
os.environ["AIOS_TEST_FAKE_KEY"] = "k"

from fastapi.testclient import TestClient  # noqa: E402

from aios_ai.llm import Provider  # noqa: E402
from aios_ai.tools.client import ToolClient  # noqa: E402
sys.path.insert(0, str(Path(__file__).parent))
from _svc_token import svc_headers  # noqa: E402

FAKE = Provider(key="fake", driver="openai_compatible", base_url="http://fake.invalid",
                model="fake-1", api_key_env="AIOS_TEST_FAKE_KEY")

RUN_ID = "run_search_sentinel_0001"
RESULTS: list[tuple[str, bool, str]] = []

# 跑题页：问「新职业」却只有节假日安排（真实发生过的形态）
OFF_TOPIC = """
<html><body><ol id="b_results">
<li class="b_algo"><h2><a href="https://example.com/a">2026年节假日安排</a></h2>
<p>国务院办公厅关于2026年部分节假日安排的通知。</p></li>
</ol></body></html>
"""
# 切题页：缩短重查后命中
ON_TOPIC = """
<html><body><ol id="b_results">
<li class="b_algo"><h2><a href="https://www.mohrss.gov.cn/a">第八批新职业发布</a></h2>
<p>人力资源社会保障部发布第八批新职业，含 11 个新职业、23 个新工种。</p></li>
<li class="b_algo"><h2><a href="https://bbs.example.com/b">新职业讨论贴</a></h2>
<p>大家聊聊新职业。</p></li>
</ol></body></html>
"""


def chk(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))


def parse_sse(text: str) -> list[tuple[int, str, dict]]:
    out: list[tuple[int, str, dict]] = []
    seq, event, data = None, None, None
    for line in text.splitlines():
        if line.startswith("id:"):
            seq = int(line[3:].strip())
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            raw = line[5:].strip()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = {"_raw": raw}
        elif line == "" and event is not None:
            out.append((seq if seq is not None else 0, event, data or {}))
            seq, event, data = None, None, None
    if event is not None:
        out.append((seq if seq is not None else 0, event, data or {}))
    return out


def _make_stream():
    """编排（受 MAX_TOOL_ROUNDS=4 约束，只有前 4 次决策轮挂工具）：

    r1~r3：每轮**并行**发 2 个 web_search（同轮并行只算 1 轮搜索）⇒ 用满 3 轮搜索；
    r4   ：再发 1 个 web_search（应被拦）+ 1 个 web_fetch（应照常执行）；
    r5   ：工具已全部撤掉（rounds 达 MAX_TOOL_ROUNDS）⇒ 只能写正文收尾。
    """
    state = {"n": 0}

    def _search_call(i):
        return {"id": f"s{i}", "type": "function",
                "function": {"name": "web_search",
                             "arguments": json.dumps({"query": "新职业 报告", "top_k": 8},
                                                     ensure_ascii=False)}}

    async def fake_stream(http, provider, api_key, messages, tools, temperature=0.3):
        state["n"] += 1
        n = state["n"]
        names = [((t.get("function") or {}).get("name")) for t in (tools or [])]
        state.setdefault("tools_seen", []).append(names)
        if n <= 3:
            yield ("done", {"role": "assistant", "content": None,
                            "tool_calls": [_search_call(n * 2 - 1), _search_call(n * 2)]},
                   {"prompt_tokens": 5, "completion_tokens": 1})
        elif n == 4:
            yield ("done", {"role": "assistant", "content": None, "tool_calls": [
                _search_call(99),
                {"id": "f1", "type": "function",
                 "function": {"name": "web_fetch",
                              "arguments": json.dumps({"url": "https://www.mohrss.gov.cn/a"},
                                                      ensure_ascii=False)}}]},
                {"prompt_tokens": 5, "completion_tokens": 1})
        else:
            for piece in ("已", "基于", "检索", "结果", "作答"):
                yield ("delta", piece)
            yield ("done", {"role": "assistant", "content": "已基于检索结果作答"},
                   {"prompt_tokens": 6, "completion_tokens": 3})
    return fake_stream, state


def main() -> int:
    from app.main import app

    fake_stream, stream_state = _make_stream()
    executed: list[str] = []

    async def counting_invoke(self, name, arguments=None):
        executed.append(name)
        from aios_ai.tools.client import ToolOutcome
        if name == "web_fetch":
            return ToolOutcome(name=name, arguments=arguments or {}, ok=True,
                               data={"url": "x", "text": "正文", "images": [], "imageCount": 0})
        # web_search 走真实工具实现（下面只桩 _get 的页面）
        from aios_ai.tools import web_search as ws
        ok, data, err = await ws.invoke(name, arguments or {})
        return ToolOutcome(name=name, arguments=arguments or {}, ok=ok, data=data, error=err)

    pages = [OFF_TOPIC, ON_TOPIC]

    async def fake_get(url, timeout, *, follow_redirects=True):
        return pages.pop(0) if len(pages) > 1 else pages[0]

    body = {"run_id": RUN_ID, "conversation_id": 1,
            "text": "介绍未来5年潜力大的3个新职业", "model_ref": "fake", "user_token": "tok",
            "user_context": {"user_id": 1, "tenant_id": 1}}

    patches = [
        patch("aios_ai.entry.resolve", return_value=FAKE),
        patch("aios_ai.graph.nodes.gateway.resolve", return_value=FAKE),
        patch("aios_ai.graph.nodes._post_stream", fake_stream),
        patch.object(ToolClient, "list_tools", AsyncMock(return_value=[])),
        patch.object(ToolClient, "list_mcp_tools", AsyncMock(return_value=[])),
        patch.object(ToolClient, "invoke", counting_invoke),
        patch("aios_ai.tools.web_search._get", fake_get),
    ]
    for p in patches:
        p.start()
    try:
        with TestClient(app, headers=svc_headers()) as client:
            r = client.post("/internal/v1/runs", json=body)
            frames = parse_sse(r.text)
            types = [t for _, t, _ in frames]

            evals = [d for _, t, d in frames if t == "search.eval"]
            stages = [d.get("stage") for d in evals]
            chk("S1 搜索结果带 score/authority/matchedTerms 且有 relevance 判定",
                any({"score", "authority", "matchedTerms"} <= set(d) for d in evals)
                and any(d.get("stage") == "verdict" and d.get("verdict") for d in evals),
                f"stages={stages[:8]}")
            chk("S2 评估日志三类分开下发（query / score / verdict）",
                {"query", "score", "verdict"} <= set(stages),
                f"stages={sorted(set(stages))}")

            # 缩短重查：模型给的「报告」噪声词导致跑题，工具内改写后命中
            query_evals = [d for d in evals if d.get("stage") == "query"]
            chk("S5 跑题时触发工具内缩短重查（rewrittenFrom）",
                any("rewrittenFrom" in json.dumps(d, ensure_ascii=False) for d in evals)
                or any(d.get("query") == "新职业" for d in query_evals),
                f"queries={[d.get('query') for d in query_evals]}")

            # 轮次闸门：搜索执行**轮数** = 3（上限），第 4 轮被拦
            searches = [n for n in executed if n == "web_search"]
            chk("S3 搜索执行轮数被限制在 3 轮（同轮并行算 1 轮）", len(searches) == 6,
                f"executed={executed}")
            blocked = [d for _, t, d in frames
                       if t == "tool.result" and "已达上限" in str(d.get("summary") or "")]
            chk("S3b 被拦的搜索调用回注「已达上限」而非空结果", bool(blocked),
                f"tool.result={[d.get('summary') for _, t, d in frames if t == 'tool.result'][-2:]}")
            chk("S3c 上限后工具表里不再有 web_search",
                any("web_search" not in names for names in stream_state.get("tools_seen", [])[3:4]),
                f"tools_seen={[len(n) for n in stream_state.get('tools_seen', [])]}")

            chk("S4 web_fetch 不计入搜索轮次（上限后仍执行）", "web_fetch" in executed,
                f"executed={executed}")

            chk("S6 本轮正常收尾（message.completed + run.completed）",
                "message.completed" in types and "run.completed" in types, f"types={types[-6:]}")
    finally:
        for p in patches:
            p.stop()

    ok = True
    for name, passed, detail in RESULTS:
        print(("✅" if passed else "❌"), name, ("| " + detail) if detail else "")
        ok = ok and passed
    print(f"\n{'ALL PASS' if ok else 'FAILED'}：{sum(1 for _, p, _ in RESULTS if p)}/{len(RESULTS)}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
