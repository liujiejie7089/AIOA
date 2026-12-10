#!/usr/bin/env python3
"""验证「关思考」在当前网关/模型上**真的生效**（生产容器内跑）。

背景（2026-12-11 生产事故）：`_thinking_off_params` 原先只对 base_url 含 `deepseek`
的网关下发 `thinking: {"type":"disabled"}`，火山方舟被漏掉。方舟默认
`thinking={"type":"enabled"}` ⇒ 豆包默认就在思考，关思考等于没关；快速模式 12s
时限全花在思维链上（`chunks=377 visible=0`），正文只挤出 2 字，兜底成
「本次生成被时限中断」。本地测的是 DeepSeek 所以全绿。

这个脚本**不依赖 agent 进程**：直接用同一份 env（`{KEY}_API_KEY` / `{KEY}_BASE_URL` /
`{KEY}_MODEL` 或注册表默认值）向上游发两条完全相同的流式请求，只差 `thinking` 字段：

    A. 不下发 thinking        → 期望：reasoning 片 > 0（证明默认就在思考）
    B. thinking=disabled      → 期望：reasoning 片 == 0、首字更快

判据（**以思维链片数为唯一硬判据**；耗时只打印不判定 —— 同一模型两次调用本身
就有抖动，拿它当判据会误报，实测 deepseek-chat A=0.81s / B=0.89s 就是噪声）：
    1. A 片数 == 0              → 这个模型默认就不思考，关思考无害（PASS）；
    2. A 片数 > 0 且 B 片数 == 0 → 关思考生效（PASS）；
    3. A 片数 > 0 且 B 片数 > 0  → **没生效**（FAIL，事故现场）。

用法（在 deploy 目录下；agent 镜像里**没有** scripts/ 目录，所以走 stdin 喂进去，
容器 WORKDIR=/app 下 `import aios_ai` 直接可用）：

    docker compose exec -T agent python - < ../scripts/_verify_thinking_off.py
    docker compose exec -T -e VERIFY_KEY=ark agent python - < ../scripts/_verify_thinking_off.py
    docker compose exec -T -e VERIFY_MODEL=doubao-seed-2-1-lite-260915 agent \
        python - < ../scripts/_verify_thinking_off.py

本地（装了 agent 依赖的 venv）：
    PYTHONPATH=agent ./agent/.venv/Scripts/python.exe scripts/_verify_thinking_off.py

退出码：0 = 关思考生效；1 = 未生效（就是事故现场）；2 = 环境不可用/配置缺失。
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import replace as _replace

import httpx

try:
    from aios_ai.llm import Provider, get_provider
    from aios_ai.llm.upstream import (
        _forget_thinking_unsupported,
        _gateway_supports_thinking_switch,
        _thinking_off_params,
    )
except ModuleNotFoundError:
    sys.exit("找不到 aios_ai：请在 agent 容器内（WORKDIR=/app）运行，"
             "或本地设 PYTHONPATH=agent。")

PROMPT = "请用一句话说明成都有哪些非遗项目。"


def _collect(client: httpx.Client, provider: Provider, api_key: str,
             thinking: dict | None) -> tuple[int, str, float, float | None]:
    """返回 (reasoning 片数, 正文, 总耗时, 首字耗时)。"""
    body: dict = {
        "model": provider.model,
        "messages": [{"role": "user", "content": PROMPT}],
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if thinking:
        body["thinking"] = thinking
    url = provider.base_url.rstrip("/") + "/chat/completions"
    started = time.monotonic()
    first: float | None = None
    n_reason = 0
    text_parts: list[str] = []
    with client.stream("POST", url, json=body, headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream"}) as resp:
        if resp.status_code != 200:
            resp.read()
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        for line in resp.iter_lines():
            if not line or not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if payload == "[DONE]":
                break
            try:
                delta = (json.loads(payload).get("choices") or [{}])[0].get("delta") or {}
            except json.JSONDecodeError:
                continue
            if delta.get("reasoning_content"):
                n_reason += 1
            piece = delta.get("content") or ""
            if piece:
                if first is None:
                    first = time.monotonic() - started
                text_parts.append(piece)
    return n_reason, "".join(text_parts), time.monotonic() - started, first


def main() -> int:
    key = os.getenv("VERIFY_KEY", "ark").strip()
    provider = get_provider(key)
    model = os.getenv("VERIFY_MODEL", "").strip()
    if model:
        provider = _replace(provider, model=model)
    api_key = provider.api_key()
    if not api_key:
        print(f"[SKIP] provider={key} 没有可用 api_key（{provider.api_key_env} 为空）。")
        print("       用 -e VERIFY_KEY=<注册名> 换一个，或在容器里补上 Key。")
        return 2

    _forget_thinking_unsupported()
    print(f"网关 base_url = {provider.base_url}")
    print(f"模型 model    = {provider.model}")
    print(f"判据支持下发  = {_gateway_supports_thinking_switch(provider)}")
    params = _thinking_off_params(_replace(provider, thinking_off=True))
    print(f"agent 实际会下发的字段 = {params or '（不下发 ⇒ 关思考不生效！）'}")
    print(f"问句 = {PROMPT}\n")

    with httpx.Client(timeout=httpx.Timeout(90.0)) as client:
        try:
            a_reason, a_text, a_total, a_first = _collect(client, provider, api_key, None)
        except Exception as exc:
            print(f"[ERROR] A（不下发 thinking）失败：{exc}")
            return 2
        print(f"A 不下发 thinking  : reasoning 片={a_reason:<5} 正文={len(a_text):<5}字 "
              f"首字={_fmt(a_first)} 总={a_total:.2f}s")

        try:
            b_reason, b_text, b_total, b_first = _collect(
                client, provider, api_key, {"type": "disabled"})
        except Exception as exc:
            print(f"[ERROR] B（thinking=disabled）被拒或失败：{exc}")
            print("        ⇒ 该网关不认这个字段。agent 有 400 兜底会去参数重发，")
            print("          但**关思考就没法真正关掉**，只能靠换非推理模型。")
            return 1
        print(f"B thinking=disabled: reasoning 片={b_reason:<5} 正文={len(b_text):<5}字 "
              f"首字={_fmt(b_first)} 总={b_total:.2f}s\n")

    ok_reason = b_reason == 0
    if ok_reason and a_reason == 0:
        print("[PASS] 这个模型默认就不思考（A 也是 0 片）⇒ 关思考无需下发，无害。")
        print("       （生产若换回会思考的模型，这一项会变成下面的 FAIL 形态。）")
        return 0
    if ok_reason:
        print(f"[PASS] 关思考已生效：A 有 {a_reason} 片思维链，B 降到 0 片"
              f"（总耗时 {a_total:.2f}s → {b_total:.2f}s）。")
        return 0
    print(f"[FAIL] B 仍有 {b_reason} 片思维链（A 有 {a_reason} 片）⇒ thinking=disabled "
          "没生效 —— 这正是 2026-12-11 生产事故的现场。")
    print("       （耗时只作参考不作判据：同一模型两次调用本身就有抖动，"
          "思维链片数才是直接证据。）")
    return 1


def _fmt(v: float | None) -> str:
    return "  n/a" if v is None else f"{v:5.2f}s"


if __name__ == "__main__":
    raise SystemExit(main())
