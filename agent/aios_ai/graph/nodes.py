"""图的节点实现：把原 `agent_runtime.run()` 的线性循环拆成 4 个职责单一的节点。

对照关系（重建前后行为必须一致）：
  prepare  ← run() 开头：护栏 / 解析 provider / 合并专家配置 / 构造 messages / 拉工具 / KB 预检索
  agent    ← 循环内的「决策轮」：调模型、逐字产出 message.delta、解析 tool_calls
  tools    ← 循环内的「执行轮」：同层并发执行工具、产出 tool.call / tool.result、结果回注
  finalize ← run() 结尾：message.completed + run.completed

事件通过 `get_stream_writer()` 以 custom 流实时写出，由 facade 按到达顺序编号 seq——
顺序即图执行顺序，因此 message.delta 与 tool.* 的先后关系与重建前一致。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import replace as _dc_replace
from typing import Any
from urllib.parse import urlparse

import httpx
from langgraph.config import get_stream_writer
from langgraph.types import interrupt

from aios_ai import cancellation
from aios_ai import capabilities
from aios_ai import aggregate as aggregate_tool
from aios_ai.config import settings
from aios_ai.contracts import RunRequest
from aios_ai.graph import delivery
from aios_ai.graph.answer_sanitize import (
    LiveTextSieve, ThinkJargonSieve, scrub_think_text, extract_md_images,
    EN_THINK_OMITTED_NOTE, is_english_only,
    fix_headerless_tables, restore_markdown_structure,
    strip_internal_jargon, strip_internal_rules, strip_leading_narration,
    strip_delivery_meta, strip_process_recap, trim_truncated_tail,
    drop_repeated_blocks, trim_dangling_sentence, trim_dangling_word,
    drop_placeholder_table,
    drop_constant_example_column, drop_multi_question_preamble,
    normalize_caliber_heading, repair_flattened_tables,
    drop_self_correction_arrows)
from aios_ai.graph.answer_quality import LiveQualitySieve, enforce, is_data_question
from aios_ai.graph.dsml_sieve import DsmlThinkSieve, strip_dsml
from aios_ai.guard import WallClock, check_text_len
from aios_ai.intent import intake as worker_intake
from aios_ai.intent import leave_apply as leave_apply_tool
from aios_ai.knowledge import retrieval
from aios_ai.knowledge.kb import _citations_from_tool
from aios_ai.llm import gateway
from aios_ai.llm.upstream import UpstreamError, _post_non_stream, _post_stream
from aios_ai.prompt.builder import build_messages
from aios_ai.prompt.routing import choose_profile, choose_system_profile
from aios_ai.tools import ask_user as ask_user_tool
from aios_ai.tools import entity_clarify as entity_clarify_tool
from aios_ai.tools import request_confirm as request_confirm_tool
from aios_ai.tools import request_form as request_form_tool
from aios_ai.tools import web_search as web_search_tool
from aios_ai.tools.intent_filter import detect_mcp_intent, filter_mcp_tools_by_intent
from aios_ai.tools.client import (MAX_SEARCH_ROUNDS, MAX_TOOL_ROUNDS, ToolClient, ToolOutcome)
from aios_ai.tools.orchestrator import SubTask, stream_run

logger = logging.getLogger("aios.ai.graph")

# 快速模式到点后仍允许把答案写到的长度（2026-12-09）。
# 起因：数据类问句在快速模式下是「先检索 5-6s、再写答案」，8s 到点时正文只有两三个字，
# 截断后不足 10 字 ⇒ 兜底成「本次生成被时限中断，没有产出可用内容」（真机 3/3）。
# 60 字≈一句完整结论 + 一个数字，够用户拿到他要的东西；再多就交给硬上限兜底。
_FAST_MIN_ANSWER_CHARS = 60
# 深度模式的「软截止」：到点先给答案一个最小成形窗口，仍无正文则收口。
_DEEP_MIN_ANSWER_CHARS = 80
_DEEP_GRACE_SECONDS = 15.0

# 用户明确要图时的确定性兜底（2026-12-09 真机 run_20261209221444_119446）：
# 图片工具已经拿到 image_url，但快速模式墙钟截断时模型只写下名录，图一个没写。
# 提示词只能降低概率，收口处按「有图就贴」补一次，最多 4 张，避免刷屏。
_IMAGE_INTENT_RE = re.compile(r"图片|照片|配图|图像|贴图|看看长什么样|找几张图")
_MD_IMG_URL_RE = re.compile(r"!\[[^\]\n]*\]\(\s*(https?://[^\s)]+|/[^\s)]+)\s*\)")

# Markdown 表格的分隔行：`|---|---|` / `| :--- | ---: |`
_TABLE_SEP_RE = re.compile(r"^\|[\s:|-]+\|$")
# 句末标点。★ 2026-12-11 起**不含冒号**（见 `_answer_looks_formed` 的事故记录）。
_SENTENCE_END = "。！？!?）)」』”\"'；;"
_HAS_DIGIT_RE = re.compile(r"\d")


def _answer_looks_formed(text: str) -> bool:
    """到点时这段正文算不算「已经成形的答案」。

    ★ 2026-12-10 八组合矩阵实测（快速模式 + 连接器关 ⇒ 走联网检索）：
      web_search 一轮就吃掉 12.27s，到点时正文只有 76 字
      「目前能确认的只有零散信息：四川省」—— 旧判据只看长度
      （`_FAST_MIN_ANSWER_CHARS = 60`），76 ≥ 60 就算「成形」，
      于是**立刻截断、也不触发快模型兜底**，用户拿到 70 字 + 「（回答已简化）」。

    三条同时满足才算成形（缺一条就继续写到硬上限）：
      1. 长度 ≥ ``_FAST_MIN_ANSWER_CHARS``；
      2. 末尾落在句末标点上，**或**以 ``|`` 收尾（表格末行 —— 半截表格行由
         ``trim_truncated_tail`` 单独处理，不在这里判）；
      3. 含数字**或**含表格（一句「目前能确认的只有零散信息：」不含任何可核对的量）。

    ★ 2026-12-11 生产同形态复现（思考关·知识库开·连接器关，run_...462120）：
      web_search 一轮吃到 12.76s，模型写出 66 字
      「绵阳市共有国家级非遗代表性项目 7 项，其中「羌年」同时列入联合国教科文组织
      人类非物质文化遗产代表作名录。以下为已核实的项目与类别：」
      就撞上 12s 时限 —— 旧判据里**冒号算句末标点**、正文又含数字 ⇒ 判「成形」
      ⇒ 立刻截断，表格一行没写出来，用户拿到 66 字引导句 + 「（回答已简化）」。
      冒号恰恰是「后面还有内容」的信号（引导语），不是收尾证据，故从
      ``_SENTENCE_END`` 里剔除；分号保留（句内并列已结束）。
    """
    if not text or len(text) < _FAST_MIN_ANSWER_CHARS:
        return False
    tail = text.rstrip()
    if not tail or (tail[-1] not in _SENTENCE_END and tail[-1] != "|"):
        return False
    return bool(_HAS_DIGIT_RE.search(tail)) or "|" in tail


# 「模型是不是还在写」的静默间隔：最后一片正文距今小于它，就说明上游正在产出。
# ★ 2026-12-11 用户截图：表格只写了 1 行数据就被判「成形」截断
#   （末尾是 `|`、正文含数字 ⇒ `_answer_looks_formed` 放行）。任何静态判据都分不清
#   「表格写完了」和「表格只写了 1 行」—— 但**产出速率能分清**：正在打字时截断必然不完整。
# 阈值取 1.5s：本地实测 message.delta 间隔最大 0.95s（表头写完等第一行数据），
# 1.5s 留出余量又不至于让「慢慢挤牙膏」无限拖 —— 快速模式本就有 2× 时限的硬上限兜底。
_FAST_STILL_WRITING_GAP = 1.5


def _fast_still_writing(last_delta_at: float, now: float) -> bool:
    """到点那一刻上游是不是还在出正文片（纯函数，便于单测）。"""
    return bool(last_delta_at) and (now - last_delta_at) < _FAST_STILL_WRITING_GAP


# 「拒绝式措辞」：命中且没有表 ⇒ 用户拿到一句「查不到」，等于没回答。
# 口径与 scripts/_verify_conn_matrix.py 的 _REFUSE_RE 保持一致（判据同源）。
_REFUSAL_RE = re.compile(
    r"未检索到|检索不到|无法给出|无法提供|没有找到|查不到|未找到|无法确认|暂无|未公开|没有公开")
_TABLE_SEP_LINE_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
_TABLE_ROW_LINE_RE = re.compile(r"^\s*\|.+\|\s*$")


def _has_data_table(text: str) -> bool:
    """正文里有没有「至少 1 行数据」的 Markdown 表格（表头 + 分隔行不算）。"""
    if not text or "|" not in text:
        return False
    rows = 0
    for ln in text.split("\n"):
        if _TABLE_ROW_LINE_RE.match(ln) and not _TABLE_SEP_LINE_RE.match(ln):
            rows += 1
    return rows >= 2   # 表头 + 至少 1 行数据


# ---------------------------------------------------------------------------
# 时限到点 + 正文零产出 + 快模型救援也失败时的兜底摘要（2026-12-11 用户要求）
# ---------------------------------------------------------------------------
# 生产真机 run_20261211001529_269157：深度模式 74s 到硬上限，正文零产出，
# 用户只拿到「本次思考已达到时限，没有产出可用内容。请重试，或改用快速模式。」
# —— 可工具数据其实**已经取到了**，等一分多钟只换来一句道歉。
#
# 三条硬约束：
#   ① 不编造：表格里每个字都必须来自工具真实返回的字段，不推算、不估算、不补合计/占比；
#   ② 不外泄内部口径：不出现工具名、字段名、JSON 报文；
#   ③ 解析不了就退化：只报「已取到 N 个结果」，绝不把原始 JSON 甩给用户。
_DIGEST_MAX_ROWS = 10        # 数据行上限（兜底是「让用户看到取到了什么」，不是倒全量）
_DIGEST_MAX_COLS = 6         # 列上限（宽表在手机端横向溢出，且兜底不该是全字段 dump）
_DIGEST_CELL_MAX = 60        # 单元格字数上限

# 内部键：绝不进表头。真实 scfy 返回的行是 {kind, fields, source} 三层，
# 扁平行里也可能混进 tool/mode/query 这类取数口径。
_DIGEST_INTERNAL_KEYS = frozenset({
    "kind", "fields", "source", "tool", "mode", "query", "ok", "error",
    "warnings", "notice", "label", "results", "data",
})
_DIGEST_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 纯英文标识符（snake_case / camelCase / 单个英文词）⇒ 视为内部字段名，不当表头。
_DIGEST_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _digest_cell(v) -> str:
    """把一个字段值转成单元格文本：逐字保留，不做任何加工。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        s = v.strip()
    else:
        # 嵌套结构不展开（展开就等于把内部结构甩给用户）
        s = ""
    s = s.replace("|", "／").replace("\n", " ")
    return s if len(s) <= _DIGEST_CELL_MAX else s[:_DIGEST_CELL_MAX] + "…"


def _digest_flatten_row(row) -> dict:
    """把一行归一成「展示列名 → 值」，并剔除内部键。

    ★ 真实形态（2026-12-11 临时 dump 抓到）：`results` 元素是三层 ——
        {'kind': 'countAndCategory/pieChartList',
         'fields': {'num': 2, 'project_type': '传统体育、游艺、杂技'},
         'source': {'kind': 'scfy', 'label': '四川非遗数据库（scfy）'}}
    业务值在 `fields` 里；首版把整行当扁平行，渲染出 `| kind | fields | source |`，
    用户直接看到内部标识 ⇒ 这里先展平 `fields`，再剔除内部键。
    """
    if not isinstance(row, dict):
        return {}
    inner = row.get("fields")
    base = inner if isinstance(inner, dict) else row
    return {str(k): v for k, v in base.items()
            if str(k) not in _DIGEST_INTERNAL_KEYS}


def _digest_rows_from_data(data) -> list[dict]:
    """从工具返回的 data 里取出「可渲染成表的行」。认不出来的形态返回空表。"""
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict):
        rows = data.get("results")
    else:
        return []
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        flat = _digest_flatten_row(r)
        if flat:
            out.append(flat)
    return out


def _digest_columns_are_safe(rows: list[dict]) -> list[str]:
    """列名必须**全部**是中文业务列才渲染；只要有一个像内部字段名就整表放弃。

    真实 scfy 的列名是 `num` / `project_type` —— 渲染出去等于把接口口径甩给用户。
    ★ 不做「挑中文列渲染」：那会产出半真半假的表，比不渲染更糟。
    返回安全列名列表；不安全返回空列表。
    """
    cols: list[str] = []
    for r in rows:
        for k in r.keys():
            if k not in cols:
                cols.append(k)
    if not cols:
        return []
    for c in cols:
        if not _DIGEST_CJK_RE.search(c) and _DIGEST_IDENT_RE.match(c):
            return []          # 纯英文标识符 ⇒ 内部字段名，整表不渲染
    return cols[:_DIGEST_MAX_COLS]


def _tool_digest_markdown(messages, mode_label: str) -> str:
    """把已取到的工具结果整理成可读的兜底正文。**拿不到可用数据就返回空串**。

    返回空串时调用方仍走原来的道歉文案 —— 宁可道歉，也不给用户一堆看不懂的东西。
    """
    if not messages:
        return ""
    tables: list[str] = []
    ok_count = 0
    row_total = 0          # 已取到的**数据行**总数（退化文案优先报它，对用户更有意义）
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "tool":
            continue
        try:
            payload = json.loads(m.get("content") or "")
        except Exception:
            continue                      # content 不是合法 JSON ⇒ 跳过，不让兜底本身抛异常
        if not isinstance(payload, dict) or not payload.get("ok"):
            continue                      # ok=False 只是失败回注，不算「已取到数据」
        data = payload.get("data")
        if data in (None, "", [], {}):
            continue
        # ★ 明确是「查无数据」的形态（results 是空数组 / data 本身是空数组）不算
        #   「已取到数据」—— 那只是工具如实回答「没有」，报「已取得 1 个结果」会误导。
        #   认不出形态（dict 里没有 results 键）则算有内容，走下面的「无法直接展示」。
        if isinstance(data, list) and not data:
            continue
        if isinstance(data, dict) and isinstance(data.get("results"), list) \
                and not data.get("results"):
            continue
        ok_count += 1
        rows = _digest_rows_from_data(data)
        if not rows:
            continue
        row_total += len(rows)
        # ★ 列名必须全部是中文业务列才渲染；含内部字段名（num / project_type）
        #   就整表放弃 —— 宁可只报条数，也不把接口口径当表头甩给用户。
        cols = _digest_columns_are_safe(rows)
        if not cols:
            continue
        head = "| " + " | ".join(cols) + " |"
        sep = "|" + "|".join(["---"] * len(cols)) + "|"
        body = []
        for r in rows[:_DIGEST_MAX_ROWS]:
            body.append("| " + " | ".join(_digest_cell(r.get(c)) for c in cols) + " |")
        block = "\n".join([head, sep] + body)
        if len(rows) > _DIGEST_MAX_ROWS:
            block += f"\n\n（共 {len(rows)} 条，以上为前 {_DIGEST_MAX_ROWS} 条）"
        tables.append(block)

    if not tables and not ok_count:
        return ""
    # ★ 引导语按「有没有表格」分两套：说「以下是原始结果」却没给结果，是自相矛盾。
    if tables:
        parts = [f"本次{_digest_mode_text(mode_label)}已到时限，答案没来得及整理完，"
                 f"但数据已经取到，以下为已取到的数据："]
        parts.append("\n\n".join(tables))
    else:
        parts = [f"本次{_digest_mode_text(mode_label)}已到时限，答案没来得及整理完，但数据已经取到。"]
        # 认不出形态 / 列名是内部字段名 ⇒ 只报条数，绝不甩原始 JSON。
        # ★ 优先报**数据条数**（对用户有意义），拿不到行数才退到「几个工具结果」。
        if row_total:
            parts.append(f"已取到 {row_total} 条数据，但结果结构无法直接展示，请重试。")
        else:
            parts.append(f"已取得 {ok_count} 个工具结果，但结果结构无法直接展示，请重试。")
    return "\n\n".join(parts).strip()


def _digest_mode_text(mode_label: str) -> str:
    """`mode_label` 传进来的是「深度模式 / 快速模式」，直接用；异常值兜底成「本次」。"""
    s = str(mode_label or "").strip()
    return s if s.endswith("模式") else "本次"


def _has_header_only_table(text: str) -> bool:
    """文本里是否存在「只有表头 + 分隔行、零数据行」的表格。

    2026-12-10 真机（H5 快捷问「请用一张表汇总…」）：到时限时模型只写出了表头和分隔线，
    `trim_truncated_tail` 剪掉半截行后剩下 `| 类别 | 数量 |` + `|---|---|`。
    这种内容 `_kept` **非空**，所以原先的「无正文 ⇒ 快模型兜底」不会触发；
    而前端对零数据行的表会渲染成「本轮只列出了表头，没有取得可展示的数据。」
    —— 用户看到的是一句抱怨，不是他要的表。判定口径必须与前端一致（零数据行才算空）。
    """
    if not text or "|" not in text:
        return False
    lines = [ln.strip() for ln in text.split("\n")]
    i, n = 0, len(lines)
    while i < n:
        if lines[i].startswith("|"):
            j = i
            while j < n and lines[j].startswith("|"):
                j += 1
            block = [x for x in lines[i:j] if x]
            sep_at = next((k for k, x in enumerate(block)
                           if _TABLE_SEP_RE.match(x)), -1)
            if sep_at >= 0 and len(block) - sep_at - 1 <= 0:
                return True
            i = j
        else:
            i += 1
    return False



def _collect_image_items(value: Any, out: list[dict] | None = None) -> list[dict]:
    """收集「图片地址 + 所属名称」，供补图时写有意义的 alt（`![锅庄舞](url)`）。

    只认 image_url/imageUrl；同一字典里的 `name` 作为该图名称（连接器载荷
    `image_data[*] = {image_url, name, id, type}`）。JSON 文本先解析再递归 ——
    见 `_collect_image_urls` 的真机根因说明。
    """
    out = out if out is not None else []
    if isinstance(value, str):
        s = value.strip()
        if s[:1] in ("{", "["):
            try:
                _collect_image_items(json.loads(s), out)
            except Exception:       # noqa: BLE001
                return out
        return out
    if isinstance(value, dict):
        url = None
        for key in ("image_url", "imageUrl"):
            val = value.get(key)
            if isinstance(val, str) and val.startswith(("http://", "https://", "/")):
                url = val
                break
        if url:
            # 上游 `name` 有脏数据（如 ",羌族水磨漆艺"），前导标点会让 alt 显示成「，羌族…」
            name = str(value.get("name") or value.get("title") or "").lstrip(" ,，、;；:：")
            if all(x["url"] != url for x in out):
                out.append({"url": url, "name": name.strip()[:40]})
        for val in value.values():
            if isinstance(val, (dict, list)):
                _collect_image_items(val, out)
    elif isinstance(value, list):
        for val in value:
            _collect_image_items(val, out)
    return out


def _collect_field(value: Any, field: str, out: list[str] | None = None,
                   limit: int = 12) -> list[str]:
    """递归收集某个字段的字符串值（JSON 文本先解析）。用于取工具返回的保护区名称。"""
    out = out if out is not None else []
    if len(out) >= limit:
        return out
    if isinstance(value, str):
        s = value.strip()
        if s[:1] in ("{", "["):
            try:
                _collect_field(json.loads(s), field, out, limit)
            except Exception:       # noqa: BLE001
                return out
        return out
    if isinstance(value, dict):
        val = value.get(field)
        if isinstance(val, str) and val.strip() and val.strip() not in out:
            out.append(val.strip())
        for v in value.values():
            if isinstance(v, (dict, list)):
                _collect_field(v, field, out, limit)
    elif isinstance(value, list):
        for v in value:
            _collect_field(v, field, out, limit)
    return out


def _collect_image_urls(value: Any, out: list[str] | None = None) -> list[str]:
    """从工具结果里递归收集真实图片地址（只认 image_url/imageUrl，不碰普通 url）。

    ★ 2026-12-09 真机根因（run_20261209232927_280139）：MCP 连接器把结构化结果
    **序列化成 JSON 文本**交给 ToolClient（`outcome.data` 是 str，形如
    `{"ok":true,"data":{"imageList":[...]}}`），而这里只递归 dict/list ⇒ 永远收集到
    0 张图，收口补图等于没接线。真机「四川有哪些文化生态保护区？给出图片」整轮
    拿到 4 个 image_url 却一张没贴，就是这条。故：JSON 文本先解析再递归。
    """
    out = out if out is not None else []
    for item in _collect_image_items(value):
        if item["url"] not in out:
            out.append(item["url"])
    return out


def _drop_dead_md_images(content: str, alive: set[str]) -> str:
    """删掉正文里地址打不开的 Markdown 图片（保留能打开的）。

    2026-12-10：模型按提示词写了 `![羌年](https://…jpg)`，但上游对象已被删除。
    贴出去就是一屏破图 —— 比不给图更糟（用户会以为是我们渲染坏了）。
    只认 `![alt](url)`；alt 单独出现（`![羌年]`）不动，那是正文文字。

    删完还要收尾：图片被拿掉后，原本「## 相关图片」「羌族文化生态保护区…：」
    这类**引导句和标题就悬空了**，页面看起来像内容被吞了（真机复验即如此）。
    故再做一轮结构清理 —— 只删「后面确实什么都没有」的标题/冒号引导句。
    """
    if not content:
        return content

    def _repl(m: re.Match) -> str:
        return m.group(0) if m.group(1) in alive else ""

    out = _MD_IMG_URL_RE.sub(_repl, content)

    # 迭代清理悬空标题 / 冒号引导句（删掉一个可能让上一个也悬空，跑几轮到稳定）。
    for _ in range(4):
        lines = out.split("\n")
        kept: list[str] = []
        changed = False
        for i, ln in enumerate(lines):
            s = ln.strip()
            if not s:
                kept.append(ln)
                continue
            nxt = next((x.strip() for x in lines[i + 1:] if x.strip()), "")
            if s.endswith(("：", ":")):
                # 后面什么都没有、或者后面又是一句「…：」/一个标题 ⇒ 这句引导语已经悬空
                # （真机：图片删光后连着四行「羌族…：」「嘉绒…：」，页面像内容被吞）。
                if not nxt or nxt.endswith(("：", ":")) or re.match(r"^#{1,6}\s", nxt):
                    changed = True
                    continue
            if re.match(r"^#{1,6}\s", s) and (not nxt or re.match(r"^#{1,6}\s", nxt)):
                changed = True
                continue
            kept.append(ln)
        out = "\n".join(kept)
        if not changed:
            break

    out = re.sub(r"[ \t]+\n", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


async def _alive_image_urls(urls: list[str] | None, limit: int = 4,
                            timeout: float = 1.5) -> list[str]:
    """并发探活图片地址，只留下真能打开的（HEAD 不行就退回 Range GET）。

    ★ 2026-12-09 真机（run_20261209234505_175833）：连接器返回的 4 个 image_url
    全部 404 `NoSuchKey`（上游 OSS 对象已不存在，不是防盗链，也不是前缀写错）。
    直接贴进正文 = 用户看到 4 张破图，比不贴更糟。故收口前探一次：
    能打开的照常贴，全部打不开就如实说明，绝不把死链当成交付。
    """
    picks = [u for u in (urls or []) if isinstance(u, str) and u.startswith(("http://", "https://"))][:limit]
    if not picks:
        return []

    async def probe(url: str) -> str | None:
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False,
                                         follow_redirects=True) as client:
                r = await client.head(url)
                if r.status_code >= 400:
                    r = await client.get(url, headers={"Range": "bytes=0-0"})
                ctype = (r.headers.get("content-type") or "").lower()
                if r.status_code < 400 and (not ctype or ctype.startswith("image/")):
                    return url
                return None
        except Exception:       # noqa: BLE001 —— 探活失败只影响这一张图
            return None

    got = await asyncio.gather(*[probe(u) for u in picks], return_exceptions=True)
    return [u for u in got if isinstance(u, str) and u]


def _compose_area_lead(body: str, user_text: str, names: list[str] | None,
                       limit: int = 12) -> str:
    """正文被时限截空时，用工具返回的真实名录补一句「有哪些」（纯函数，便于断言）。

    触发条件（全部满足才补，避免覆盖正常回答）：
      · 用户明确要图；
      · 工具确实返回了名称；
      · 正文为空、只剩引导语、或极短（不超过 12 字）。
    只罗列工具给的名称，不写数量、不补工具未返回的条目 —— 不编事实。
    """
    names = [n for n in (names or []) if n]
    if not names or not _IMAGE_INTENT_RE.search(user_text or ""):
        return body
    text = (body or "").strip()
    if text and text != "已取到以下相关图片：" and len(text) > 12:
        return body
    return ("以下为工具检索到的文化生态保护区：" + "、".join(names[:limit]) + "。\n\n"
            "相关图片如下：")


def _append_tool_images(content: str, user_text: str, urls: list[str] | None,
                        emit=None, items: list[dict] | None = None) -> str:
    """明确要图的问句：若正文还没有 Markdown 图，把工具返回的图片补进去。

    `items` 有名称时用名称做 alt（`![锅庄舞](url)`），否则退回 `![配图 N](url)`：
    真机上「配图 1/2/3」看不出每张是什么，名称能让用户知道图对应哪个项目。
    """
    if not urls or not _IMAGE_INTENT_RE.search(user_text or ""):
        return content
    have = set(_MD_IMG_URL_RE.findall(content or ""))
    picks: list[tuple[str, str]] = []      # (url, alt)
    name_of = {it.get("url"): (it.get("name") or "") for it in (items or [])}
    for url in urls:
        if url in have or any(u == url for u, _ in picks):
            continue
        picks.append((url, name_of.get(url) or ""))
        if len(picks) >= 4:
            break
    if not picks:
        return content
    block = "\n\n" + "\n\n".join(
        (f"![{alt}]({url})" if alt else f"![配图 {i}]({url})")
        for i, (url, alt) in enumerate(picks, 1))
    new_content = (content or "").rstrip() + block
    if emit is not None:
        emit(block)
    logger.info("run 图片兜底：补入 %d 张工具返回的图片（用户明确要图且正文无图）", len(picks))
    return new_content

# 「有动作意图」的轮次下必须对模型隐藏的写操作工具。名称与 Java 侧
# `PermissionGrantToolHandler.TOOL_APPLY` 保持一致（该工具是 V36 需求①「用户通过 AI 提交申请」的入口）。
#
# 为什么是**这一件事**而不是某几个动作：`detect_action` 只可能返回 `_ACTION_RULES` 里的码
# （UPLOAD_FILE / REPORT_EXPENSE / CREATE_WORKER / APPLY_LEAVE），而这四个动作的**确认入口都在界面**
# （由 H5 打开窗口/卡片，用户点了才算数）。所以「本轮有动作意图」≡「界面拥有确认权」⇒ 模型不得写。
#
# 只拦 `apply_permission` 一个：这条链上外部工具只有两个 Bean —— `apply_permission`（**写**）
# 与 `list_my_permission_grants`（**读**）。读工具**必须保留**（模型要能回答「我申请到哪一步了」），
# 所以这里是白名单式地剔一个，不是按前缀扫。
_BLOCKED_WRITE_TOOL_ON_ACTION_INTENT = "apply_permission"

# 工具清单拉取失败时追加到 system 的降级声明（2026-10-18）。
# 为什么不直接让 run 失败：网关一次抖动不该把整轮问答打死；但**绝不能静默**——
# 旧行为是返回 [] 后照常推理，用户得到一段「看起来查过资料」的回答。
KB_DEGRADED_NOTE = (
    "\n\n【本轮知识库不可用】工具网关本轮拉取失败，你**没有**任何检索工具可用。"
    "若回答需要内部资料（制度、流程、数据、文件），必须明确说明「本轮未能检索到内部资料」，"
    "禁止虚构制度条款、数字或来源。"
)

# MCP 连接器（邮箱 / 企业微信等）拉取失败时追加到 system 的降级声明（契约 docs/59 §10.4 判据 4）。
# 与 KB_DEGRADED_NOTE 同口径：hub 抖动不该打死整轮，但**绝不能静默**——
# 旧行为是返回 [] 后照常推理，模型会假装查过邮件/企微消息，用户得到一段编造的连接器结果。
MCP_DEGRADED_NOTE = (
    "\n\n【本轮连接器不可用】MCP 连接器服务（邮箱 / 企业微信等）本轮拉取失败，你**没有**任何连接器工具可用。"
    "若用户询问邮件、企业微信等连接器相关事宜，必须如实说明「连接器服务暂时不可用，我无法查询」，"
    "禁止假装已查询、禁止编造邮件内容或消息记录。"
)

# 计入「联网搜索轮次」的工具（web_fetch 读已拿到的链接，不算新的一轮搜索）。
_SEARCH_ROUND_TOOLS = frozenset({"web_search", "web_image_search"})

# 搜索轮次用尽后追加到 system 的声明（2026-12-05）。
# 工具已从清单里摘掉，但模型不知道「为什么不能搜了」时会反复说「我再查一次」然后卡住，
# 所以必须显式告知，并给出**唯一允许的收尾方式**。
SEARCH_LIMIT_NOTE = (
    f"\n\n【联网检索已达上限】本轮联网搜索次数已用尽（最多 {MAX_SEARCH_ROUNDS} 轮）。"
    "本轮**不再提供**搜索工具，请不要再声称「我再查一次 / 换个词再搜」。"
    "必须基于已检索到的证据作答：把已有高相关性结果组织成结构化回答并标注来源主体；"
    "若已有证据不足以支撑结论，如实说明「公开检索到的权威资料有限」并指出缺什么，"
    "不得编造官方文件、数据或来源。"
)


def _tool_name(t: dict) -> str | None:
    """工具名提取（兼容两种 schema 形态，与 knowledge.retrieval 同口径）。"""
    return t.get("function", {}).get("name") or t.get("name")


# --------------------------------------------------------------------------- 内置控制工具（HITL 三条链）
#
# ask_user / request_form / request_confirm 三条链共用 interrupt/resume/checkpoint 底座。
# 它们的共同点是**不由业务工具网关执行**、命中即暂停 —— 于是「判断某个调用是不是控制调用」
# 这个命题会在 prepare（注入）/ tools（防御性过滤）/ clarify（识别）/ 路由（分支）四处重复出现。
# 先前每加一条链就要改四个地方各加一个 `or`（2026-10-31 加 request_confirm 时已经是第三次），
# 漏一处就会出现「新工具被当成业务工具打进网关」这类静默错。故收敛成下面三个单点判定函数。

def _is_control_call(name: str | None) -> bool:
    """该工具名是否为内置控制工具（三条 HITL 链之一）。"""
    return (ask_user_tool.is_ask_user(name)
            or request_form_tool.is_request_form(name)
            or request_confirm_tool.is_request_confirm(name))


def _control_chain(name: str | None) -> str:
    """控制链代号：``"form"`` / ``"confirm"`` / ``"clarify"``；非控制调用返回 ``""``。"""
    if request_form_tool.is_request_form(name):
        return "form"
    if request_confirm_tool.is_request_confirm(name):
        return "confirm"
    if ask_user_tool.is_ask_user(name):
        return "clarify"
    return ""


def _drop_control_calls(calls: list[dict] | None) -> list[dict]:
    """剔除内置控制调用后的余量。

    两处语义相同、但**原因不同**，别写成两个函数导致将来只改一处：
      - tools 节点：防御性过滤（路由本不该送到这里，但状态里混进来也不能误打网关）；
      - clarify 节点：本轮控制调用已被本节点消费，余下的普通调用交回 tools 执行。
    """
    return [c for c in (calls or []) if not _is_control_call(c.get("name"))]


def _connector_of_tool_name(name: str | None) -> str:
    """从 MCP 工具名解析连接器 code。

    工具名形如 ``mcp__<serverCode>__<toolName>``；非 MCP 工具返回空串。
    """
    parts = str(name or "").split("__")
    return parts[1] if len(parts) >= 3 and parts[0] == "mcp" else ""


def _blocked_connector_calls(calls: list[dict] | None,
                              disabled: list[str] | None) -> list[dict]:
    """挑出「本次对话已屏蔽连接器」的工具调用（**纯函数**，便于单测）。

    对话级连接器开关（2026-10-31，用户口径「关闭只是本次对话不调用对应应用」）
    的第二道闸：prepare 已把这些连接器的工具从清单里摘掉，
    但模型可能凭记忆硬编出工具名 ⇒ 执行前再拦一次。

    ⚠️ 返回的是「被拦下的调用」而不是「保留的调用」：调用方要把它们从执行队列里
    排除，但**仍要回注一条 ok=False 的 tool 结果**（丢弃会让 tool_call_id 找不到
    对应的 tool 消息，上游会判为协议错误）。
    """
    blocked_codes = {str(c).strip() for c in (disabled or []) if str(c).strip()}
    if not blocked_codes:
        return []
    return [c for c in (calls or [])
            if _connector_of_tool_name(c.get("name")) in blocked_codes]


# --------------------------------------------------------------------------- MCP 工具熔断（docs/89 §8.2）
#
# 背景（2026-11-20 现场）：非遗数据库断连时，模型一轮内并发调了 15 个 scfy 工具，
# 每个 20s 超时、全部 ok:false，页面出现「部分接口失败…继续尝试其他接口」这类
# 无法兑现的承诺 —— 模型并没有真的继续尝试，只是把 15 条失败结果写成了计划。
# 两层保护：
#   ① 单轮内同一 server 最多放行 MCP_MAX_CALLS_PER_SERVER 个真实调用，其余直接短路；
#   ② 同一 server 连续失败 MCP_FAILURES_TO_TRIP 次即熔断本 run 后续所有调用（跨轮有效）。
# 关键纪律（铁律 7/12）：短路的调用**仍要回注 ok=False 的 tool 消息**，否则
# tool_call_id 找不到结果，上游判协议错误；且文案只说「数据源不可用」，不带上游原文。
MCP_MAX_CALLS_PER_SERVER = 4
MCP_FAILURES_TO_TRIP = 3

MCP_BREAKER_ERROR = (
    "该数据源连续调用失败，本轮已停止调用它的工具（熔断）。"
    "请直接告诉用户「该数据源当前不可用，暂时无法查询」，"
    "不要继续尝试同数据源的其他接口，也不要用无关资料编造结果。"
)

# 单轮调用上限触发的短路**不是**数据源故障：前几个调用很可能已经成功返回数据。
# 2026-11-20 真机：模型一轮并发 11 个 scfy 工具，前 4 个 OK、后 7 个被限流，
# 但限流文案说「连续调用失败/数据源不可用」，模型据此把已拿到的数据说成查不到。
MCP_RATE_LIMIT_ERROR = (
    "本轮该数据源的查询数量已达上限，剩余接口本次未执行（这不是数据源故障）。"
    "请**仅**基于本轮已返回的工具结果直接回答用户；已拿到的数据要如实给出，"
    "不要说成数据源故障、接口连续失败或查不到。"
    "**严禁引用本轮工具未返回的任何数字、名录或所谓公开基准值，"
    "也不得用你自己的记忆或常识补数**；"
    "没有返回的数据就明说「本轮未取得该数据」，不要用估算值或历史印象替代。"
    "如仍缺关键数据，等下一轮再查。"
)


def _breaker_of_call(name: str | None, breakers: dict) -> str | None:
    """该调用是否命中熔断：命中返回给模型看的明确原因，否则 None。纯函数。"""
    server = _connector_of_tool_name(name)
    if not server:
        return None
    entry = (breakers or {}).get(server) or {}
    if entry.get("tripped"):
        return MCP_BREAKER_ERROR
    return None


def _plan_mcp_calls(calls: list[dict] | None, breakers: dict | None) -> tuple[list[dict], list[dict]]:
    """把本轮调用分成「真实执行」与「熔断短路」两组（**纯函数**，便于单测）。

    单轮内同一 server 最多放行 MCP_MAX_CALLS_PER_SERVER 个：超出部分**不真实执行**，
    但仍回注 ok=False，让模型看到「已停止调用」而不是拿到一堆各自超时的失败结果。
    非 MCP 工具（含内置工具）不受影响；已熔断 server 的全部调用都短路。
    """
    breakers = breakers or {}
    executed: list[dict] = []
    shorted: list[dict] = []
    per_server: dict[str, int] = {}
    for call in calls or []:
        reason = _breaker_of_call(call.get("name"), breakers)
        server = _connector_of_tool_name(call.get("name"))
        if reason is None and server:
            used = per_server.get(server, 0)
            if used >= MCP_MAX_CALLS_PER_SERVER:
                reason = MCP_RATE_LIMIT_ERROR
        if reason is None:
            if server:
                per_server[server] = per_server.get(server, 0) + 1
            executed.append(call)
        else:
            shorted.append({**call, "_breaker_reason": reason})
    return executed, shorted


def _update_breakers(breakers: dict | None, outcomes: list[dict]) -> dict:
    """按本轮执行结果更新每个 server 的连续失败计数（**纯函数**）。

    ``outcomes`` 形状 ``[{"name": 工具名, "ok": bool}]``；只要该 server 本轮有任一
    成功调用就清零（真恢复），否则累加失败数、达到阈值即置 ``tripped``。
    只由已经真实执行过的调用触发更新，短路调用不重复计数。
    """
    out = {k: dict(v) for k, v in (breakers or {}).items()}
    failures: dict[str, int] = {}
    succeeded: set[str] = set()
    for o in outcomes:
        server = _connector_of_tool_name(o.get("name"))
        if not server:
            continue
        if o.get("ok"):
            succeeded.add(server)
        else:
            failures[server] = failures.get(server, 0) + 1
    for server, n in failures.items():
        if server in succeeded:
            continue
        entry = dict(out.get(server) or {"consecutive_failures": 0, "tripped": False})
        entry["consecutive_failures"] = int(entry.get("consecutive_failures") or 0) + n
        if entry["consecutive_failures"] >= MCP_FAILURES_TO_TRIP:
            entry["tripped"] = True
        out[server] = entry
    for server in succeeded:
        out[server] = {"consecutive_failures": 0, "tripped": False}
    return out


def filter_intent_write_tools(tools: list[dict], action: str | None) -> list[dict]:
    """按动作意图收敛写工具（**纯函数**，便于单测与被测面直接引用）。

    本轮有动作意图（``action`` 非 None）⇒ 界面是唯一确认入口 ⇒ 剔除写工具。
    ``action is None``（普通对话）时**原样返回**，保证零回归。
    """
    if action is None:
        return tools
    return [t for t in tools if _tool_name(t) != _BLOCKED_WRITE_TOOL_ON_ACTION_INTENT]


def filter_expert_tools(tools: list[dict], expert: dict | None, scope: dict | None) -> list[dict]:
    """专家会话（有 expert、无 scope）不向模型暴露 request_form。

    专家 AI 是「顾问」不是「办事员」：它该用文字澄清与给意见，业务表单是**数字员工**的能力。
    实测缺陷（2026-10-18）：法律专家被问「试用期最长多久」，模型调 request_form 弹出了
    「合同起草」表（别的数字人的表），正文为空 —— 用户既没拿到法律意见，还看到一张莫名其妙的表。
    与 filter_intent_write_tools 同口径：这是**确定性**闸（不给工具），不是提示词软约束；
    绑了数字员工（scope 非空）的会话**原样返回**，保证办理类会话零回归。
    """
    if not expert or scope:
        return tools
    return [t for t in tools if _tool_name(t) != request_form_tool.REQUEST_FORM_TOOL_NAME]


def strip_form_for_aggregate(tools: list[dict]) -> list[dict]:
    """跨源汇总轮次不向模型暴露 request_form。

    实测（2026-11-03）：用户说「总结一下我这周的工作，写个周报」，`intake` 判成公文起草意图，
    模型于是调 request_form 弹了一张「工作报告」表单 —— 用户要的是**已经发生的事的汇总**，
    不是要填一张空表。表现是：跑了 5 个源的数据一条没用上，界面只出现一张表。

    与 filter_expert_tools 同口径：不确定的行为就用**不给工具**来保证，
    而不是在提示词里写「不要弹表单」（那是软约束，实测挡不住）。
    仅当本轮**确实完成了聚合**时才剥离（由调用方判断），普通办理类会话零影响。
    """
    return [t for t in tools if _tool_name(t) != request_form_tool.REQUEST_FORM_TOOL_NAME]


def _req(state: dict) -> RunRequest:
    """从状态还原 RunRequest。

    状态里存的是 dict（可序列化，见 state.py）；这里还原成模型对象，供各节点沿用
    原有的属性式访问（``req.text`` 等），避免把「dict 化」扩散到全部消费点。
    """
    raw = state["req"]
    return raw if isinstance(raw, RunRequest) else RunRequest.model_validate(raw)


def _hitl_enabled() -> bool:
    """HITL 开关的**唯一**判定点。

    用 ``getattr`` 兜底：本项目既有哨兵会把 ``aios_ai.graph.nodes.settings`` 换成一个精简
    shim（只带它自己关心的字段），缺 ``agent_hitl`` 时按「关」处理 —— 与安全默认一致，
    也让「新增配置读取」不会把既有哨兵以 AttributeError 逼红。
    """
    return bool(getattr(settings, "agent_hitl", False))


def _clamp_float(value, *, default: float, low: float, high: float) -> float:
    """把配置值转成浮点并夹在 [low, high]（M2，2026-11-28）。

    <p>三个都要过：``None``/空串 → 默认值；非数字（"hot"）→ 默认值 + WARN；
    越界（topK=100000、temperature=99）→ 夹到边界 + WARN。
    原来直接 ``float()``/``int()``，非数字会让整轮 500，越界则把检索拖死。</p>
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        logger.warning("配置值不是数字，按默认值处理：%r -> %s", value, default)
        return default
    if v != v:  # NaN
        return default
    if v < low or v > high:
        clamped = min(max(v, low), high)
        logger.warning("配置值越界，已夹逼到 [%s, %s]：%r -> %s", low, high, value, clamped)
        return clamped
    return v


def _emit(type_: str, data: dict) -> None:
    """把事件写进 custom 流（facade 负责编号 seq）。非流式上下文下静默降级。"""
    try:
        writer = get_stream_writer()
    except Exception:  # 不在流式上下文（如单测直接 ainvoke）：不产出事件，逻辑照跑
        return
    writer({"type": type_, "data": data})


def _clock(state: dict) -> WallClock:
    """从状态里的墙钟起点重建护栏对象（状态里只存 float，保证可序列化）。"""
    clock = WallClock()
    clock.started = float(state.get("started_at") or time.monotonic())
    return clock


def _parse_tool_calls(message: dict) -> list[dict]:
    """从 assistant message 提取 tool_calls：[{id,name,arguments(dict)}]。"""
    out: list[dict] = []
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        out.append({"id": call.get("id") or "", "name": fn.get("name") or "", "arguments": args})
    return out


# 单条工具结果的摘要长度上限。历史回灌时每条都带，太长会把 prompt 撑爆
# （10 条历史 × 每个结果几十 KB 是真实发生过的），240~600 字符足够装下
# `chat_id` / `mail_id` / 文件名这类「下一轮还要用」的标识。
_TOOL_DIGEST_CHARS = 600


def _host_of(url: str) -> str:
    """取 URL 的 host（评估日志用；解析不了就空串，不猜）。"""
    try:
        return (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def _emit_search_eval(outcome: ToolOutcome) -> None:
    """把一次联网检索的评估信息按「检索词 / 每条打分 / 判定理由」三类分开下发。

    为什么单独一个事件而不是塞进 think.delta：用户此前明确要求不得把检索词、
    接口信息等调试内容展示给用户（见提示词「严禁输出…检索词等调试信息」），
    而这次要的「评估日志」是**排障用**。故走独立事件 ``search.eval`` + 服务端日志，
    前端默认不渲染，需要排查时再打开 —— 两项要求互不冲突。
    """
    data = outcome.data or {}
    if not isinstance(data, dict):
        return
    relevance = data.get("relevance") or {}
    results = data.get("results") or []
    query = str(data.get("query") or outcome.arguments.get("query") or "")
    _emit("search.eval", {
        "stage": "query",
        "query": query,
        "siteFilter": data.get("siteFilter") or "",
        "terms": data.get("terms") or [],
    })
    for i, r in enumerate(results, 1):
        if not isinstance(r, dict):
            continue
        _emit("search.eval", {
            "stage": "score",
            "index": i,
            "score": r.get("score"),
            "authority": r.get("authority"),
            "siteMatch": r.get("siteMatch"),
            "matchedTerms": r.get("matchedTerms") or [],
            "title": str(r.get("title") or "")[:120],
            "host": _host_of(str(r.get("url") or "")),
        })
    _emit("search.eval", {
        "stage": "verdict",
        "verdict": relevance.get("verdict"),
        "max": relevance.get("max"),
        "avg": relevance.get("avg"),
        "goodCount": relevance.get("goodCount"),
        "authorityCount": relevance.get("authorityCount"),
        "reason": relevance.get("advice") or "",
    })
    logger.info("[search-eval] run 侧汇总：query=%s 条数=%d verdict=%s 理由=%s",
                query, len(results), relevance.get("verdict"), relevance.get("advice"))


# docs/126 §3：heritage_query 在「非遗库全部未命中」时内部调一次 web_search。
# 这条检索原先对 run 完全隐形（无 search.eval / 不进 tool_calls_log / 不占
# search_rounds），监控上看起来像「没搜过」，模型却还能再发 3 轮联网调用。
_HERITAGE_FALLBACK_MODES = {"web_fallback", "web_no_data", "web_failed"}


def _emit_internal_web_eval(data: dict) -> None:
    """把非遗工具内部的联网检索补进同一套评估事件，字段与 _emit_search_eval 对齐。"""
    relevance = data.get("relevance") or {}
    results = data.get("results") or []
    query = str(data.get("webQuery") or "")
    _emit("search.eval", {
        "stage": "query", "query": query, "siteFilter": "", "terms": [],
        "via": "heritage_query",
    })
    for i, r in enumerate(results, 1):
        if not isinstance(r, dict):
            continue
        _emit("search.eval", {
            "stage": "score", "index": i, "score": r.get("score"),
            "authority": r.get("authority"), "siteMatch": r.get("siteMatch"),
            "matchedTerms": r.get("matchedTerms") or [],
            "title": str(r.get("title") or "")[:120],
            "host": _host_of(str(r.get("url") or (r.get("source") or {}).get("url") or "")),
        })
    _emit("search.eval", {
        "stage": "verdict", "verdict": relevance.get("verdict"),
        "max": relevance.get("max"), "avg": relevance.get("avg"),
        "goodCount": relevance.get("goodCount"), "authorityCount": relevance.get("authorityCount"),
        "reason": relevance.get("advice") or "", "mode": data.get("mode"),
    })
    logger.info("[search-eval] 非遗内部联网已计轮：query=%s hits=%d mode=%s verdict=%s",
                query, len(results), data.get("mode"), relevance.get("verdict"))


def _tool_digest(data) -> str:
    """把工具返回压成一句**能续用标识**的短摘要，随 tool_calls 一起回传并落库。

    为什么需要：`tool_calls_log` 原先只有 `{name, arguments, ok}`，**结果是丢的**。
    而 `RunService.loadHistory` 回灌历史时只带 role+content ⇒ 模型上一轮明明查到过
    `chat_id`，这一轮却拿不到，只能把**群名**当 chat_id 硬传 ⇒ 企微回
    `40073 非法的 'chat_id'`，模型随即对用户说「我无法获取具体消息」。
    （2026-10-31 会话 1436 第 3→5 轮实测；docs/64 §9.10）

    只保留标识类信息，不做语义加工：摘要原样截断，避免把工具结果「改写」出事实错误。
    """
    if data is None:
        return ""
    try:
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return ""
    text = " ".join(str(text).split())
    return text[:_TOOL_DIGEST_CHARS]


# 代码块里的「调用表达式」：```typescript\nfunctions.mcp__x__y({"k": 1})\n```
# 语言标记可有可无，`functions.` 前缀可能有也可能没（MiniMax 两种都写过）。
_FENCE_BLOCK_RE = re.compile(r"```[^\n`]*\n(.*?)```", re.S)
_CALL_EXPR_RE = re.compile(r"^\s*(?:functions\.)?([A-Za-z_][\w.]*)\s*\((.*)\)\s*;?\s*$", re.S)
# 「正在查询」类承诺句：只用于 finalize 的可观测性告警（零工具调用却这么说话 = 界面会停住）
_PROMISE_RE = re.compile(r"请稍等|稍候|正在(为你|为您)?(查询|检索|查看|整理|读取)|马上为你")

# 「把工具调用写成正文」的**特征串**：一旦在正文里出现，这一轮的正文就不再外发给用户。
# 2026-10-30 实测两种形态：
#   <function_call>```typescript\nmcp__wecom_cli__whoami({})\n```</function_call>
#   ```typescript\nfunctions.mcp__wecom_cli__recent_group_sessions({"days": 7})\n```
# 救援逻辑（_rescue_textual_calls）只负责「让调用真的执行」，**不会**把这段原文收回去 ——
# 于是用户既收到了原始调用文本、又真的查了一遍。判据放这里，两者才闭环。
# 只认「调用形态」而不认裸 ``` ：正常回答里的代码块必须照常显示。
# DSML 工具调用（豆包 Seed / DeepSeek）：模型把整段调用块写进正文，语法变体见
# aios_ai/graph/dsml_sieve.py（紧凑 / 空格 / 全角双竖线）。命中后整轮正文一律不外发，
# 否则光删标记也会残留参数值（10、URL、查询词），用户看到的仍是「格式有问题」。
_DSML_SIG_RE = re.compile(r"<\s*/?\s*[|｜][^<>]{0,40}\bDSML\b|[|｜]\s*DSML", re.I | re.S)
_CALL_TEXT_SIG_RE = re.compile(
    r"<function_call|<tool_call|\bfunctions\.[A-Za-z_]\w*\s*\(|\bmcp__\w+\s*\(|\b[A-Za-z_]\w*__\w[\w.]*\s*\("
    r"|<\s*/?\s*[|｜][^<>]{0,40}\bDSML\b|[|｜]\s*DSML",
    re.I | re.S)
_TAG_CALL_RE = re.compile(r"<function_call>.*?</function_call>", re.S | re.I)

# 「过程独白」特征（2026-12-05 真机）：模型在**还要继续调工具**的中间轮，会把
# 「我需要联网搜索…让我重新搜索」这类计划写进 content。它不是调用文本（_CALL_TEXT_SIG_RE
# 抓不到），也不是 DSML，于是原样进了 message.delta 与 content_parts —— 用户看到的
# 回答开头是一屏「我要去搜索了」，真正的答案被挤到后面，且落库口径同样被污染。
#
# 判据要求「第一人称意图 + 检索动作」同时出现，缺一不判：
#   · 只看动作词会误杀「下面介绍几个搜索工具的使用场景」这类正常正文；
#   · 只看第一人称会误杀「我们需要更多数据支撑」这类正常结论。
# 且只在**本轮开头**（前 _PLANNING_WINDOW 字）判定 —— 答案正文里出现「下面我介绍一下」
# 不算独白，答案后面引用检索过程也不该被整轮压掉。
_PLANNING_WINDOW = 60
# 开头扣住多少字再做独白判定：够覆盖「我需要联网搜索一下」这类最短独白，
# 又不拖慢正常回答的首字（14 字约 2~3 个上游分片）。
_PLANNING_HOLD = 14
# 但**不能无条件扣**：真机上游分片很碎，无条件攒够 14 字会把「你好」「世界」两片
# 合成一片下发，破坏 message.delta 与上游分片的一对一契约（前端打字机效果跟着变，
# 2026-11-28 已踩过一次）。只有开头**可能是**独白（第一人称意图）时才暂扣。
_PLANNING_START_RE = re.compile(r"^\s*(?:我|让|现|接|let\b|i\b|i')", re.I)
_PLANNING_SIG_RE = re.compile(
    r"(?:我|让我|我来|我先|我需要|我要|现在我|接下来我|我将)[^。\n！？]{0,14}?"
    r"(?:联网搜索|搜索一下|检索一下|重新搜索|再搜索|换个词|搜索|检索|查询|抓取|调用工具|查一下"
    r"|找到|获取|查证|核实|查阅|访问|翻一下)"
    r"|(?:let me|i need to|i'll|i will)\s+(?:search|look up|fetch|query|google|find)",
    re.I | re.S)


def _looks_like_planning(text: str) -> bool:
    """本轮正文开头是否是「宣告即将去检索」的过程独白。"""
    head = (text or "")[:_PLANNING_WINDOW]
    if not head.strip():
        return False
    return bool(_PLANNING_SIG_RE.search(head))


# 回退被剔除的中间轮正文时，多短算「碎片」：一句完整的中文结论一般 ≥ 20 字，
# 而「我需要获取更全面的数据」（12 字）、「特别是按十大类别的详细统计。」（14 字）
# 都落在这条线以下。取 20 是为了尽量少丢真答案，同时挡住这两类碎片。
_RESCUE_MIN_CHARS = 20
# 悬空连词开头：说明前面那句（多半是过程独白）被剥掉了，剩下的半句不能独立成答。
_RESCUE_DANGLING_RE = re.compile(
    r"^\s*(?:特别是|尤其是|另外|此外|同时|并且|而且|但是|不过|因此|所以|其中|综上|"
    r"总之|也就是说|换句话说|这样|然后|接着|其次|最后|以及|还有)")


def _rescuable(text: str) -> bool:
    """被剔除的中间轮正文能否当作「答案」回退。

    三条同时成立才算：够长、开头不是过程独白、不以悬空连词起头。
    全不满足时宁可走「未完成」兜底，也不要给用户一句看起来像答案的碎片。
    """
    s = str(text or "").strip()
    if len(s) < _RESCUE_MIN_CHARS:
        return False
    if _looks_like_planning(s):
        return False
    return not _RESCUE_DANGLING_RE.match(s)


# 流式期间先攒够这么多字符再决定发不发（够看出是不是调用文本，又不至于让用户等太久）
_STREAM_HOLD = 40
# 正文开头**可能是**调用表达式的前缀：只有这种开头才暂扣，普通中文/英文照常逐片下发。
# 不这么做的话所有回答都会被攒成一大段再吐（实测会把「你好」「世界」两片合成一片，
# 破坏 message.delta 与上游分片的一对一契约，前端打字机效果也跟着变）。
_CALL_START_RE = re.compile(r"^(?:`|<|functions\.|mcp__|[A-Za-z_][\w]*__?)")


def _looks_like_call_start(text: str) -> bool:
    t = (text or "").lstrip()
    if not t:
        return True                      # 只有空白，再等等
    return bool(_CALL_START_RE.match(t))


def _drop_dsml_blocks(text: str) -> str:
    """把正文里**成对的 DSML 工具调用块**整段删除（含标记之间的参数值）。

   为什么不能只删标记：真机原文里 `<｜｜DSML｜｜ parameter ...>10</｜｜DSML｜｜ parameter>`
    逐标记删会留下 `10`、URL、查询词，用户看到的仍是一屏「格式有问题」的碎片。
    做法：收集全部 `<...>` 片段，用与 dsml_sieve 同源的判据认出 DSML 标记；
    若同时存在「开标记」与「闭合标记」，把从第一个开标记起点到最后一个闭合标记
    终点整段拿掉。块前/块后的正常叙述原样保留。
    """
    if "DSML" not in text.upper():
        return text
    tags = list(re.finditer(r"<[^<>]{0,400}>", text, re.S))
    opens, closes = [], []
    for m in tags:
        inner = m.group(0)[1:-1]
        if not re.match(r"^\s*/?\s*[|｜]", inner, re.S):
            continue
        if not re.search(r"DSML|calls|invoke|parameter", inner, re.I):
            continue
        (closes if re.match(r"^\s*/", inner) else opens).append(m)
    if not opens or not closes:
        return text
    start = opens[0].start()
    end = max(m.end() for m in closes)
    if end <= start:
        return text
    return text[:start] + text[end:]


def _strip_call_text(text: str) -> str:
    """把正文里的工具调用文本删干净（保留调用之外的叙述）。"""
    if not text:
        return text
    out = _TAG_CALL_RE.sub("", text)
    # 模型有时只写开标签、忘了闭合（实测 <function_call> 后面直接跟正文），
    # 成对正则匹配不到，得单独把游离标签扫掉，否则用户会看到「<function_call>我这边没有…」。
    out = re.sub(r"</?(?:function_call|tool_calls?|invoke)\s*>", "", out, flags=re.I)

    def _drop(m: re.Match) -> str:
        inner = (m.group(1) or "").strip()
        expr = _CALL_EXPR_RE.match(inner)
        if not expr:
            return m.group(0)
        # 只删「工具形状」的调用：带 `functions.` 前缀，或 MCP 的双下划线命名。
        # 否则 `print(1)` 这种普通代码也会命中 _CALL_EXPR_RE 被整块删掉 ——
        # 用户要的示例代码就这么没了（本文件的回归测试专门守着这条）。
        name = (expr.group(1) or "").strip()
        is_tool_call = inner.startswith("functions.") or "__" in name
        return "" if is_tool_call else m.group(0)

    out = _FENCE_BLOCK_RE.sub(_drop, out)
    # 裸写一行的调用表达式（没有代码块包裹）：整行删掉，别留在答案里
    out = re.sub(r"(?m)^[ \t]*(?:functions\.)?[A-Za-z_][\w]*(?:__|\.)[\w.]*\s*\(.*\)[ \t]*;?[ \t]*$",
                 "", out)
    # DSML 工具调用块（2026-11-28 用户截图「数据返回格式问题」）：
    # 模型把整段调用写进正文，语法变体见 dsml_sieve.py。逐标记删会残留参数值
    # （10、URL、查询词），仍是一屏乱码。这里把「从第一个 DSML 标记到最后一个
    # 闭合标记」整段拿掉；若正文里另有正常叙述（在块前/块后），原样保留。
    out = _drop_dsml_blocks(out)
    # 兜底：孤立的 DSML 标记（块不成对时）也清掉，避免半截标记留在答案里。
    out = strip_dsml(out)
    # 内部术语清洗（2026-12-03）：模型会主动复述工具名/参数/过程话术
    # （mcp__scfy__x / level="country" / 「接口直接返回」），提示词挡不住，出口确定性删除。
    out = strip_internal_jargon(out)
    return out.strip()


def _rescue_textual_calls(content: str, allowed_names: set[str], limit: int = 4) -> list[dict]:
    """把模型**写成正文**的工具调用还原成真正的 tool_calls。

    现场（2026-10-30，用户截图「一起停留在查询界面」）：MiniMax-Text-01 偶尔不把调用放进
    `tool_calls` 字段，而是当正文写出来：

        ```typescript
        functions.mcp__wecom_cli__recent_group_sessions({"days": 7})
        ```

    于是 `_parse_tool_calls` 返回空 ⇒ 这一轮被当成「最终回答」⇒ 模型那句
    「请稍等，我正在为您查询这些信息。」变成答案直接收尾，工具**一次都没执行**，
    界面就永远停在「正在查询」。同一形态在 2026-10-21 的 QQ 邮箱链路上也出现过
    （`chat_message.id=2513` 的 `functions.mcp__qq_mail__send_draft(...)` 同样没被执行）。

    安全边界（**错救比不救更糟**，所以收得很紧）：
      ① 只认**代码块**里、整块**只有一个调用表达式**的情形；正文里顺口提到的 `foo()` 不动；
      ② 名字必须**精确命中**本轮真的下发给模型的工具名，否则丢弃（防模型"发明"工具）；
      ③ 参数必须是合法 JSON **对象**，解析不了就丢弃 —— 不猜、不补默认值。
    """
    out: list[dict] = []
    for block in _FENCE_BLOCK_RE.findall(content or ""):
        m = _CALL_EXPR_RE.match(block.strip())
        if not m:
            continue
        name = (m.group(1) or "").strip()
        if name not in allowed_names:
            continue
        raw_args = (m.group(2) or "").strip()
        if raw_args:
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                continue
            if not isinstance(args, dict):
                continue
        else:
            args = {}
        out.append({"id": "call_rescue_%d" % (len(out) + 1),
                    "name": name, "arguments": args})
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- prepare

async def prepare(state: dict) -> dict:
    """准备阶段：护栏 → provider → 专家配置 → messages → 工具 → 知识库预检索。"""
    req = _req(state)
    check_text_len(req.text)
    # ★ docs/126 §2：墙钟起点**不在这里**开始。
    #   旧实现把 started_at 放在 prepare 第一行，fast_deadline=7s 从这一刻算；
    #   而 provider 解析、list_tools（10s×2）、MCP manifest（8s）、KB 预检索（最多 3 路）
    #   全在 prepare 里串行执行。实测 prepare 慢一次，进入 agent() 时预算已被吃光，
    #   用户看到「没查数据就收口」。现在起点挪到 prepare 返回前（见下方 started_at），
    #   prepare 自身耗时只记日志、不占模型/工具的快速模式预算。
    _prepare_started = time.monotonic()

    provider = gateway.resolve(req.model_ref, credential=req.model_credential)
    # 关思考 = 不推理：换同厂非推理模型 + 显式下发 thinking=disabled（见 llm.fast_provider
    # 与 upstream._thinking_off_params 的注释）。必须在 `run.started` 之前换，
    # 否则前端展示的模型名与实际调用的不一致。
    if getattr(req, "thinking", None) is False:
        if not req.model_credential:
            provider = gateway.fast_provider(provider)
        provider = _dc_replace(provider, thinking_off=True)
    api_key = provider.api_key()
    if not api_key:
        _emit("error", {
            "code": "MODEL_PROVIDER_NOT_CONFIGURED",
            "message": f"provider '{provider.key}' 未配置 api_key（请设置环境变量 {provider.api_key_env}）",
            "retryable": False,
        })
        _emit("run.failed", {"reason": "provider not configured",
                             "error_code": "MODEL_PROVIDER_NOT_CONFIGURED"})
        return {"fatal": {"code": "MODEL_PROVIDER_NOT_CONFIGURED"},
                "started_at": time.monotonic()}

    _emit("run.started", {"run_id": req.run_id, "conversation_id": req.conversation_id,
                          "model": provider.model, "gateway_key": provider.key})

    # 专家生效配置（方案 P4 / B5）：后端 resolve 后经 expert_settings 下发，
    # 温度/topK/threshold/检索模式/知识库范围/工具开关全部从这里取，不再硬编码。
    es = req.expert_settings or {}
    # 温度优先级：专家配置（会话级）> 模型配置（管理端）> 默认值 0.3
    # ★ M2（2026-11-28）：必须夹逼 + 容错。原来 `float(es.get("temperature") or ...)`
    #   遇到 "hot" 直接 ValueError ⇒ 整轮 500（用户看到「服务内部错误」，不是参数错误）；
    #   `int(es.get("topK") or 5)` 遇到 100000 会把向量检索拖死（正是「检索慢」的一个来源）。
    temperature = _clamp_float(
        es.get("temperature") if es.get("temperature") is not None
        else getattr(provider, "temperature", None),
        default=0.3, low=0.0, high=2.0)
    top_k = int(_clamp_float(es.get("topK"), default=5, low=1, high=50))
    # 阈值：显式配置优先（含显式 0——运营在管理端配了就尊重），未配置时用保守默认
    # （docs/60 P0-3a）。旧实现 `or 0.0` 把「没配」和「配了 0」混为一谈，问候语都能
    # 拖出 0 分命中。
    _raw_threshold = es.get("threshold")
    threshold = (_clamp_float(_raw_threshold, default=retrieval.DEFAULT_KB_THRESHOLD, low=0.0, high=1.0)
                 if _raw_threshold is not None and str(_raw_threshold).strip() != ""
                 else retrieval.DEFAULT_KB_THRESHOLD)
    retrieval_mode = str(es.get("retrievalMode") or "hybrid")
    kb_scope = es.get("kbScope") or "ALL"
    enabled_tools = es.get("tools") or {}
    effective = {
        "model": provider.model,
        "temperature": temperature,
        "topK": top_k,
        "threshold": threshold,
        "retrievalMode": retrieval_mode,
        "kbScope": kb_scope,
        "tools": enabled_tools,
        "enabled": es.get("enabled", True),
    }

    # S1（docs/113）：确定性非遗事实/统计问句只注入相关规则段；其余场景逐字等价旧行为。
    # profile 名字进 effective_params，便于从运行日志解释本次输入词元为何变小。
    profile = choose_profile(req)
    effective["promptProfile"] = profile.name
    tool_client = ToolClient.from_request(req.user_token)

    # MCP 连接器独立通道（契约 docs/59 §10）：manifest 不可达时内部已吞异常，
    # 失败通过 tool_client.mcp_error 反映，工具表与改造前逐字节一致（关闭开关时整段不进入）。
    # 关闭 mcp_hub_enabled 时不连 hub、不发 manifest 请求 ⇒ tools 与既有实现完全相同。
    #
    # ★ 2026-12-09 提速：两者互不依赖（分别写 list_error / mcp_error，不共享中间状态），
    #   串行执行等于白等一次「工具清单 + manifest + MCP 握手」（真机 prepare 1.0~1.5s 里
    #   约一半是这两段）。并发后 prepare 明显缩短，且时序与失败语义都不变。
    tools, mcp_tools = await asyncio.gather(
        tool_client.list_tools(), tool_client.list_mcp_tools())

    # —— 对话级「本次不调用某连接器」开关（2026-10-31）——
    # 语义：**只屏蔽本次对话的工具**，不改任何持久状态（授权 / trusted / manifest 可见性都不动）
    # ⇒ 用户把开关关掉再打开，不需要重新扫码（与旧的「关闭=disconnect」最本质的区别）。
    # 过滤按工具的 source（= 连接器 code）匹配；MCP 工具名形如 mcp__<serverCode>__<tool>，
    # source 与 serverCode 同源，两者都判一次，避免 manifest 未带 source 时漏筛。
    disabled_connectors = {
        str(c).strip() for c in (req.disabled_connectors or []) if str(c).strip()
    }
    if disabled_connectors and mcp_tools:
        def _connector_of(t: dict) -> str:
            src = str(t.get("source") or "").strip()
            if src:
                return src
            return _connector_of_tool_name(((t.get("function") or {}).get("name")))

        kept = [t for t in mcp_tools if _connector_of(t) not in disabled_connectors]
        if len(kept) != len(mcp_tools):
            logger.info("run %s: 本次对话屏蔽连接器 %s ⇒ MCP 工具 %d → %d",
                        req.run_id, sorted(disabled_connectors),
                        len(mcp_tools), len(kept))
        mcp_tools = kept
    # 观测：让 Run 日志能解释「为什么模型没看到某个连接器的工具」
    if disabled_connectors:
        effective["disabledConnectors"] = sorted(disabled_connectors)

    # 非遗连接器是否在本次工具表里可用（未授权 / 未启用 / 本次对话已关闭都为 False）。
    # 下游据此撤掉联网工具，防止 RESTRICTED 连接器被 web_search 绕过（2026-12-02）。
    scfy_available = any(
        str(((t.get("function") or {}).get("name") or "")).startswith("mcp__scfy__")
        for t in mcp_tools if isinstance(t, dict)
    )

    # 系统提示按需注入：必须在工具清单/连接器开关都确定之后才能判档，
    # 否则「本次对话关了 scfy」仍会按有连接器的口径注入长段。默认 FULL，判不准不裁。
    system_profile = choose_system_profile(req)
    effective["systemPromptProfile"] = system_profile.name
    # 对话级「思考」模式同样回传：真机验收要能一眼看出「这轮到底走的是深度还是快速」，
    # 否则只能靠「答案短不短」猜，而短答案也可能只是问题简单。
    _think = getattr(req, "thinking", None)
    effective["thinkingMode"] = ("deep" if _think is True
                                 else "fast" if _think is False else "auto")
    messages = build_messages(req, getattr(provider, "max_context", 0) or 0,
                              profile=profile, system_profile=system_profile)

    mcp_degraded = bool(settings.mcp_hub_enabled and tool_client.enabled and tool_client.mcp_error)
    if mcp_degraded:
        effective["mcpDegraded"] = True
        if messages:
            messages[0]["content"] = (messages[0].get("content") or "") + MCP_DEGRADED_NOTE
        logger.error("run %s: MCP 连接器清单不可用（%s）⇒ 本轮连接器工具不可用，已在提示中显式降级",
                     req.run_id, tool_client.mcp_error)

    # ★ 2026-12-10 用户截图：同时关思考 + 关连接器问「四川非遗工坊的市州分布」，
    #   得到「公开渠道未检索到…无法给出可靠的市州数量排名与类别占比」+ 一堆口径科普，
    #   **一张表都没有**。实测 4 类问句 × 4 组合：连接器开 8 组全成功（21/10/4 行），
    #   失败**全部集中在连接器关** —— web_search 4~6 次后模型空手拒绝。
    #   而同组合有时又能给 2~3 行部分数据 ⇒ 这是「不确定时选择放弃」，不是查不到。
    #   用户主动关连接器是他的选择，我们不能替他打开；但**必须**做到两件事：
    #     ① 有零散可核实数据就整理成表（哪怕 1~2 行），不能空手；
    #     ② 确实没有数据时，说清「本轮连接器已关闭」并给出可操作出路，
    #        而不是丢一句「公开渠道未检索到」再堆无关的口径科普。
    if disabled_connectors and messages:
        messages[0]["content"] = (messages[0].get("content") or "") + (
            "\n\n【本轮连接器已被用户关闭：" + "、".join(sorted(disabled_connectors)) + "】"
            "这些连接器本轮不可用，你只能靠公开渠道检索。若检索不到用户要的数据："
            "\n· 优先把**已确认的零散数据**整理成表格（哪怕只有 1~2 行），"
            "逐行标注口径与来源，并说明这只是部分数据；"
            "\n· 若确实没有任何可核实数据，在开头**明确写出**"
            "「本轮已关闭 XX 连接器，公开渠道没有该数据的完整统计」，"
            "并给出一条可操作建议（打开该连接器重试 / 去哪查），"
            "**不要只说「未检索到」就结束，也不要堆砌与本问无关的口径科普**。"
        )
        logger.info("run %s: 连接器已关闭 %s ⇒ 已在提示中注入「不得空手拒绝」指引",
                    req.run_id, sorted(disabled_connectors))

    # —— 内置 / 外部能力一律经**能力注册表**（aios_ai.capabilities）装配 ——
    # 改造前这里有三段手工前置拼接（MCP / 联网 / HITL 三工具），每加一类能力就要再添一段，
    # 且没有任何一处能回答「现在注册了哪些能力、各自健不健康」。现在收敛成一处：
    # 注入顺序 = 注册表注册顺序 = HITL 三工具 → 联网两工具 → MCP → 技能，
    # 之后才是业务网关工具（``tools``），与旧实现**逐项同序**（零回归由哨兵与单测盯着）。
    head, cap_states = await capabilities.get_registry().load(
        {"mcp_tools": mcp_tools, "run_id": req.run_id})
    tools = list(head) + list(tools)
    # 观测（docs/60 P2-12 口径：Run 日志要能解释「模型为什么没看到某类工具」）
    effective["capabilities"] = [s.as_dict() for s in cap_states]
    degraded = [s.as_dict() for s in cap_states if s.state.value in ("ERROR", "UNRESOLVED")]
    if degraded:
        logger.info("run %s: capabilities degraded=%s", req.run_id,
                    [(d["code"], d["state"]) for d in degraded])

    # 对话级知识库开关（KB）：由 Java 后端从 CreateRunRequest 透传，缺省视为 True。
    # False = 本次 run 完全不使用知识库（剔除检索工具，模型无法发起检索）；
    # True（或缺省）= 知识库可用且优先（进入工具循环前先做预检索并注入参考上下文）。
    kb_on = req.kb_on if req.kb_on is not None else True
    effective["kbOn"] = kb_on

    # ★ 知识库静默消失的防线（2026-10-18）：工具清单拉取失败时，`list_tools()` 返回 [] 与
    #   「用户确实没有工具」在旧实现里不可区分 ⇒ `has_kb_tool([])` 为假 ⇒ 预检索整段不跑、
    #   run 照样 SUCCESS —— 用户看到「AI 没查资料就答了」，且日志里只有一行 warning。
    #   现在 list_tools 记录失败原因，这里据此**显式告知模型**，让它如实说明本轮未检索到内部资料，
    #   而不是用参数记忆编制度条款。同时把 kbDegraded 带进 effective_params 便于追查。
    kb_degraded = bool(kb_on and tool_client.enabled and tool_client.list_error)
    if kb_degraded:
        effective["kbDegraded"] = True
        if messages:
            messages[0]["content"] = (messages[0].get("content") or "") + KB_DEGRADED_NOTE
        logger.error("run %s: 工具清单拉取失败（%s）⇒ 本轮知识库不可用，已在提示中显式降级",
                     req.run_id, tool_client.list_error)

    citations: list[dict] = []
    # 知识库是否参与本轮、命中几条：跨源聚合要把**内部知识库**也计入「来源覆盖面」，
    # 否则周报的来源清单里只有聊天记录与邮件，用户会以为 AI 没看公司文档。
    kb_state: dict | None = None
    if not kb_on:
        tools = retrieval.strip_kb_tool(tools)
    elif retrieval.is_chitchat(req.text):
        # 闲聊分流（docs/60 P0-3b）：问候/感谢/告别类短句没有检索价值，跳过预检索——
        # 旧行为下「你好」也会拖出「来源：策划书.docx」，观感差且污染上下文。
        logger.info("run %s: kb pre-retrieval skipped (chit-chat, %d chars)",
                    req.run_id, len(req.text or ""))
    elif tool_client.enabled and retrieval.has_kb_tool(tools):
        kb_block, kb_citations = await retrieval.pre_retrieve(
            tool_client, req.text, top_k, threshold, retrieval_mode, kb_scope)
        if kb_block and messages:
            messages[0]["content"] = (messages[0].get("content") or "") + "\n\n" + kb_block
        citations.extend(kb_citations)
        kb_state = {"ok": bool(kb_citations), "count": len(kb_citations)}

    # —— 跨源数据聚合（2026-11-03）——
    # 「总结本周工作」不是语义检索能解决的事：它要的是**多个结构化源都查过**。
    # 交给模型自觉的后果是「只查了企微就开始写」，用户拿到半份周报却看不出来。
    # 这里由代码扇出（企微会话/待办/日历 + 邮箱 + 审批），并把「哪些源没查成」也写进提示，
    # 逼模型如实交代缺口。非汇总诉求时 collect 直接返回空串，下列分支全部不执行。
    if settings.aggregate_enabled and tool_client.enabled:
        agg_block, agg_citations, agg_sources = await aggregate_tool.collect(
            tool_client, tools, req.text, kb=kb_state)
        if agg_block and messages:
            messages[0]["content"] = (messages[0].get("content") or "") + agg_block
        if agg_citations:
            seen_doc = {c.get("docId") for c in citations}
            citations.extend(c for c in agg_citations if c.get("docId") not in seen_doc)
        if agg_sources:
            effective["aggregate"] = agg_sources
            # 真聚合到了数据 ⇒ 本轮是「汇总并回答」，不是「填表」：
            # 收起 request_form，逼模型用素材组织答案（实测它会去弹「工作报告」空表）。
            tools = strip_form_for_aggregate(tools)
            logger.info("run %s: 跨源聚合 %d 个源（成功 %d），已收起表单工具",
                        req.run_id, len(agg_sources),
                        sum(1 for s in agg_sources if s.get("ok")))

    # 铁律 1（docs/51 §1.4 / §1.7）：有动作意图的轮次，确认入口在**界面** —— 用户点了才算数。
    # 提示词只是**软**约束（模型可以不遵守），而同一类缺陷已实测复现两次
    # （CREATE_WORKER 记为 D3、APPLY_LEAVE 本轮复现），故这里补一道**确定性**闸门：
    # 本轮干脆不把申请权限工具暴露给模型，模型即使「想」抢先落库也**无工具可调**。
    # 判别力（为什么不会误伤 V36）：显式申请诉求「请帮我提交 approval:leave 权限申请」**不**判为
    # 任何动作（见 intake 的窄口径规则）⇒ action=None ⇒ 本闸门不触发，工具照常暴露、照常可调。
    tools = filter_intent_write_tools(tools, worker_intake.detect_action(req.text))

    # V88 专家会话（有 expert、无 scope）不暴露 request_form：业务表单是数字员工的能力，
    # 专家 AI 该用文字澄清与给意见，弹表单会把咨询当成办理（实测法律专家弹「合同起草」表、正文为空）。
    # 这是确定性闸（不给工具），绑了数字员工（scope 非空）的办理类会话原样返回，零回归。
    tools = filter_expert_tools(tools, req.expert, req.scope)

    # —— 「模糊的人」确定性预取（2026-11-02，**连接器无关**）——
    # 提示词早已写了「先查候选人再 ask_user」，但工具存在 ≠ 模型会用：用户实测「帮我给同事
    # 发条消息」时，模型看到没给姓名就直接认定「没法查」，只回一句「请提供姓名/部门/职位」。
    # 这里改成代码先查一次人源（`entity_clarify.find_people_source` 按**工具短名**发现，
    # 通讯录类优先、没有就退到邮件发件人聚合 —— 所以企微和 QQ 邮箱走的是同一条路）：
    #   · 查到候选 ⇒ 往系统提示里写「已为你查好」，并把候选存进 state；
    #   · agent 节点若这一轮**零工具调用**，再用这批候选合成 ask_user（下面那段确定性闸）。
    # 预取失败/超时/无权限一律吞掉（prefetch 内部已兜），不能因为查候选把整条 run 打挂。
    entity_candidates: list[dict] = []
    entity_source = ""
    if _hitl_enabled() and entity_clarify_tool.needs_entity_clarify(req.text):
        entity_candidates, entity_source = await entity_clarify_tool.prefetch(tool_client, tools)
        entity_block = entity_clarify_tool.build_block(
            entity_candidates, entity_source or "contact", req.text)
        if entity_block and messages:
            messages[0]["content"] = (messages[0].get("content") or "") + entity_block
        if entity_candidates:
            effective["entityCandidates"] = len(entity_candidates)
            effective["entitySource"] = entity_source
        logger.info("run %s: 模糊实体预取 %d 个候选（source=%s）",
                    req.run_id, len(entity_candidates), entity_source or "-")

    # —— 请假发起：直接请后端定义的业务表单（2026-11-06 改）——
    # 原先在这里合成一张 ask_user 字段卡（假种/起止/事由/处理人）。实测两个问题：
    #   ① 字段与 form_template 漂移（漏 days / proof）；② 未命中本闸时模型自造卡，
    #      把「负责人」造成自由文本框 —— 用户要的是选人，不是敲名字。
    # 现在只挑表单码、产出 request_form：字段由 Java 从 DB 补全（单一事实源），
    # 负责人留到提交时由 H5 的选择器问（见 H5 askHandlers）。
    # 未命中时 leave_form 为 None，此段对既有链路零影响。
    leave_form = None
    if _hitl_enabled() and leave_apply_tool.needs_leave_form(req.text):
        leave_form = leave_apply_tool.build_request(req.available_forms, req.text)
        if leave_form:
            _blk = leave_apply_tool.build_block(req.available_forms,
                                                leave_form["arguments"]["form_code"])
            if _blk and messages:
                messages[0]["content"] = (messages[0].get("content") or "") + _blk
            effective["leaveFormCode"] = leave_form["arguments"]["form_code"]
            logger.info("run %s: 请假发起 ⇒ 开后端表单 %s（字段由 Java 补全）",
                        req.run_id, leave_form["arguments"]["form_code"])
        else:
            logger.info("run %s: 请假发起但可用表单清单里没有请假表单 ⇒ 交回模型", req.run_id)

    # 工具按需注入（2026-11-27）：预取/聚都已经完成，这里才收窄交给模型的清单。
    # 非遗问答不再把企微 25 个 + 邮箱 6 个工具定义塞进每轮请求（实测基线 38k 输入词元的主因）。
    _tools_before = len(tools)
    tools, mcp_filter = filter_mcp_tools_by_intent(tools, req.text,
                                                   scfy_available=scfy_available)
    if "scfy" in detect_mcp_intent(req.text) and not scfy_available:
        # 开关没开 ≠ 连接器没授权：两者给用户的文案一样（「未开通」），但排查方向完全不同。
        # 2026-12-06 真机事故就是 agent 裸起漏了 AIOS_MCP_HUB，这里必须把它单独喊出来。
        if not settings.mcp_hub_enabled:
            effective["mcpHubDisabled"] = True
            logger.warning(
                "run %s: 检测到非遗意图但 MCP 网关开关未打开（AIOS_MCP_HUB）"
                "⇒ 本轮没有任何连接器工具（不是授权问题）", req.run_id)
        # 2026-12-08：用户明确要求「连接器不可用时自动改用网络搜索检索与当前问题相关的
        # 最新公开信息，基于结果明确答复；说明已用网络搜索及主要来源，不足处指出无法确认」。
        # 旧的「不得联网补答」闸门撤销：防编造靠来源标注与不确定声明，不靠不给工具。
        if messages:
            messages[0]["content"] = (
                (messages[0].get("content") or "")
                + "\n\n【非遗连接器不可用 · 联网兜底】本租户/本次对话没有非遗连接器工具。"
                "必须改用 web_search 检索与当前问题相关的最新公开信息，"
                "必要时用 web_fetch 打开权威页面核实，并基于检索结果给出明确答复，不得直接拒答。"
                "不要写「已使用网络搜索 / 公开检索来源 / 未核验」这类来源过程说明，"
                "也不要提连接器 / 租户 / 数据库是否可用；来源用文末来源行表达；"
                "然后列出主要信息来源（来源名称 + 链接）；"
                "只写检索结果里真实出现的项目名称、门类和数量，逐条对应来源；"
                "记住 web_search 返回的是搜索摘要（标题/片段/链接），不是完整名录文件；"
                "除非摘要原文明确写出总数或分项数字，否则禁止给出「共 N 项」「某门类 N 项」，"
                "改为说明「公开资料未给出确切统计，无法确认」，只列摘要里真实出现的项目名；"
                "不得宣称「数据已核实」「全部来自官方发布」这类检索结果支撑不了的结论；"
                "链接必须逐字取自 web_search / web_fetch 的返回结果，禁止改写、补全或凭印象拼接；"
                "项目名称、门类数字、批次只能写检索结果原文里真实出现的内容，"
                "摘要里没有完整清单时不要把零散信息凑成完整数字；"
                "检索不到、口径不一致或无法核实的部分，明确指出「无法确认」，不得推测或编造；"
                "不得把联网公开资料说成非遗数据库官方数据，也不得给出没有来源支撑的链接或数字。"
            )
        effective["scfyAvailable"] = False
        effective["webFallbackHint"] = True
    if _tools_before != len(tools):
        effective["mcpToolFilter"] = {"before": _tools_before, "after": len(tools), "keep": mcp_filter}
        logger.info("run %s: MCP 工具按意图收窄 %d→%d（keep=%s）",
                    req.run_id, _tools_before, len(tools), mcp_filter)

    # 观测（docs/60 P2-12）：附件注入量与检索参数进同一条 run 日志，线上排查
    # 「模型为什么看不见附件」不再靠猜。
    _att_count = len(req.attachment_docs or [])
    _att_chars = sum(len(d.text or "") for d in (req.attachment_docs or []))
    logger.info("run %s: history=%d turns, tools=%d, kbOn=%s, temperature=%s, topK=%s, "
                "mode=%s, threshold=%s, atts=%d docs/%d chars",
                req.run_id, len(req.history or []), len(tools), kb_on, temperature, top_k,
                retrieval_mode, threshold, _att_count, _att_chars)
    # docs/126 §2：快速模式墙钟从这里开始。prepare 耗时单独观测，不占模型/工具预算。
    started_at = time.monotonic()
    logger.info("run %s: prepare took %.2fs (fast budget starts now)",
                req.run_id, started_at - _prepare_started)

    return {
        "messages": messages,
        "tools": tools,
        "provider_key": provider.key,
        "provider_model": provider.model,
        "temperature": temperature,
        "search_params": (top_k, threshold, retrieval_mode, kb_scope),
        "effective": effective,
        "citations": citations,
        "started_at": started_at,
        "agent_rounds": 0,
        "search_rounds": 0,
        "content_parts": [],
        "tool_calls_log": [],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0,
                  "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 0},
        "fatal": None,
        "entity_candidates": entity_candidates,
        "entity_source": entity_source,
        "leave_form": leave_form,
    }


# --------------------------------------------------------------------------- agent

async def agent(state: dict) -> dict:
    """决策轮：调模型（可流式），逐字产出 message.delta，解析 tool_calls。"""
    req = _req(state)
    # ★ docs/126 §1：取消检查点（节点入口）—— 防止停止后**发起新一轮**模型调用。
    cancellation.check(req.run_id)
    clock = _clock(state)
    rounds = int(state.get("agent_rounds") or 0)
    # 补齐轮（agent→agent 自环）的唯一任务是「把话说完」，不是「再做事」。
    # 真机实测（2026-11-06 MiniMax）：给补齐轮继续挂工具清单，模型会惯性再吐 tool_calls，
    # 于是 delivery_pending 的 `not calls` 变假 ⇒ 补齐中断 ⇒ finalize 把工具清单当交付。
    # 故补齐轮强制不挂工具，且下拨的模型幻觉调用一律丢弃（见下方 calls 解析处）。
    continuation = bool(state.get("delivery_pending"))
    # 快速模式的工具轮上限更严（默认 1 轮）：工具轮会把 8 秒预算吃光，剩下的时间
    # 只够写一个标题就被截断。需要多轮分析的复杂问题本来就该开思考。
    _fast_rounds_cap = int(getattr(settings, "agent_fast_max_tool_rounds", MAX_TOOL_ROUNDS) or 0)
    # ★ 2026-12-09 真机：用户问「四川有哪些文化生态保护区？给出图片」，数据源的图片接口
    # 需要先从列表拿 ecologicalarea_id 再查 image_url，天然是两步；快速模式默认 1 轮
    # ⇒ 模型只能拿到名录、永远拿不到图片。仅在明确要图片时放宽到 2 轮，
    # 普通事实问句仍保持 1 轮，不做全局放宽（避免把快速模式拖慢一倍）。
    if (_fast_rounds_cap < 2
            and _IMAGE_INTENT_RE.search(req.text or "")):
        _fast_rounds_cap = 2
    _rounds_cap = (_fast_rounds_cap if getattr(_req(state), "thinking", None) is False
                   and _fast_rounds_cap > 0 else MAX_TOOL_ROUNDS)
    # 深度模式的工具轮上限（2026-12-10 提速旋钮）：0 = 沿用 MAX_TOOL_ROUNDS(4)。
    # 深度模式原先无上限时，模型可能连查 3~4 轮才动笔 —— 每轮都是「模型 + 工具」两段耗时。
    if (getattr(_req(state), "thinking", None) is True
            and int(getattr(settings, "agent_deep_max_tool_rounds", 0) or 0) > 0):
        _rounds_cap = min(_rounds_cap, int(getattr(settings, "agent_deep_max_tool_rounds", 0)))
    allow_tools = rounds < _rounds_cap and not continuation
    provider = gateway.resolve(req.model_ref, credential=req.model_credential)
    # 与 prepare 同口径：关思考时换非推理模型并下发 thinking=disabled
    # （agent 节点会重新 resolve 一次，这里不换就等于绕过了 prepare 的切换）。
    if getattr(req, "thinking", None) is False:
        if not req.model_credential:
            provider = gateway.fast_provider(provider)
        provider = _dc_replace(provider, thinking_off=True)
    # —— P4：深度模式两段式（2026-12-10）——
    # 决策轮（rounds == 0）照常用推理模型：决定「查什么、怎么查」才是思考的价值所在。
    # 工具结果已齐的轮次（rounds >= 1 且已有工具调用记录）改用**同厂非推理模型**写答案：
    # 实测工坊分布一题 77.5s 里 69.8s 是最终轮思考（7338 字），内容是把工具结果逐行
    # 重抄一遍再重新加总 —— 机械劳动，不是推理；且手算会出错（同一份数据快速模式算 34、
    # 深度模式算 33）。hub 侧已对合计/代表项目做确定性纠偏，模型只需照抄。
    # 开关 AIOS_DEEP_FINAL_FAST=0 回滚到「全程推理模型」。
    # `not req.model_credential`：用户自带凭据时**不换模型**（换厂商/换 Key 都不是我们能定的）。
    _final_fast_on = False
    if (getattr(req, "thinking", None) is True
            and rounds >= 1
            and (state.get("tool_calls_log") or [])
            and not req.model_credential
            and bool(getattr(settings, "agent_deep_final_fast", True))):
        _final_fast = gateway.fast_provider(provider)
        if _final_fast.key != provider.key:
            logger.info("run %s: 深度模式第 %d 轮（工具结果已齐）⇒ 换 %s 写答案，"
                        "本轮不思考（决策轮已思考过）", req.run_id, rounds + 1, _final_fast.model)
            provider = _dc_replace(_final_fast, thinking_off=True)
            _final_fast_on = True
    api_key = provider.api_key()
    temperature = float(state.get("temperature") or 0.3)
    messages = list(state.get("messages") or [])
    use_tools = (state.get("tools") or None) if allow_tools else None

    # —— 对话级「思考」开关（2026-12-08 用户口径）——
    # 三态：True 深度思考 / False 快速响应 / None 未指定（旧前端）⇒ 一切与改造前一致。
    # 快速模式的四件事必须**同时**做，缺一条就会「提示词说快、实际还是慢」：
    #   ① 不外发 think 通道（不生成可折叠思考 = thinking_return=false 的展示侧等价）；
    #   ② 收紧 max_tokens（长尾生成是慢的主因，提示词管不住）；
    #   ③ 墙钟时限到点强制收口（不再开新工具轮，已生成正文截断并标注「回答已简化」）；
    #   ④ 不触发补齐轮（补齐是「把话说完」，与快速模式的总时长承诺冲突）。
    think_mode = getattr(req, "thinking", None)
    fast_mode = think_mode is False
    deep_mode = think_mode is True
    fast_deadline = 0.0
    deep_deadline = 0.0
    if deep_mode:
        # 2026-12-10：deep 也必须有时限，否则长尾会等满 120s 硬护栏后报错。
        limit = float(getattr(settings, "agent_deep_deadline_seconds", 0) or 0)
        deep_deadline = limit if limit > 0 else 0.0
        # 推理档位（提速旋钮）：**显式配了就下发**，不再要求模型配置里先声明该字段。
        # ★ 2026-12-10 修正：旧条件 `and getattr(provider, "reasoning_effort", "")`
        #   让这个旋钮**恒为空转** —— Java 下发的 providers 里没有 reasoning_effort 字段，
        #   设了 env 也不生效。实测工坊分布一题 77.5s 里 69.8s 是最终轮思考（7338 字）。
        #   DeepSeek 官方文档明确支持 `reasoning_effort: low/high/max`，**默认 high**
        #   （https://api-docs.deepseek.com/guides/thinking_mode）⇒ 压到 low 是官方手段。
        #   其它厂商不认这个字段会 400，故由 `upstream._supports_reasoning_effort`
        #   按 base_url 收窄（与 `_thinking_off_params` 同一策略），不在这里判。
        #   P4 两段式已换成非推理模型时**不下发**：它靠 thinking=disabled 关思考，
        #   再叠一个 effort 档位没有意义，且非推理模型不一定认。
        _deep_eff = str(getattr(settings, "agent_deep_reasoning_effort", "") or "").strip()
        if _deep_eff and not _final_fast_on:
            provider = _dc_replace(provider, reasoning_effort=_deep_eff)
    if fast_mode:
        limit = float(getattr(settings, "agent_fast_deadline_seconds", 0) or 0)
        fast_deadline = (clock.started + limit) if limit > 0 else 0.0
        # 不支持「关掉思考」的推理模型：把推理档位压到最低（仅模型配置显式声明了
        # reasoning_effort 时才下发，避免不认识的网关因未知字段 400）。
        if getattr(provider, "reasoning_effort", ""):
            provider = _dc_replace(provider, reasoning_effort="low")
    fast_max_tokens = (int(getattr(settings, "agent_fast_max_tokens", 0) or 0) or None) if fast_mode else None
    # 深度模式也允许给 max_tokens（提速旋钮，0 = 不限 = 现状）。
    # ★ 只有真的配了值才多传这个参数：既有哨兵用 6 参桩替换 _post_stream，
    #   无条件多传会直接 TypeError（与 fast_max_tokens 同源约束）。
    deep_max_tokens = (int(getattr(settings, "agent_deep_max_tokens", 0) or 0) or None) if deep_mode else None
    _max_tokens_kw = {"max_tokens": fast_max_tokens or deep_max_tokens} if (fast_max_tokens or deep_max_tokens) else {}

    # —— 联网搜索轮次上限（2026-12-05 用户要求：最多 3 轮，防无限循环搜索）——
    # 达到上限后**从工具表里摘掉联网搜索工具**（确定性闸，不靠提示词自觉），
    # 并在 system 里明确告知模型：不得再说「我再查一次」，必须基于已有证据作答或如实说明不足。
    # web_fetch 不计入搜索轮次（读已拿到的链接不是新的一轮搜索），仍可用。
    search_rounds = int(state.get("search_rounds") or 0)
    search_exhausted = search_rounds >= MAX_SEARCH_ROUNDS
    if search_exhausted and use_tools:
        kept = [t for t in use_tools if _tool_name(t) not in _SEARCH_ROUND_TOOLS]
        if len(kept) != len(use_tools):
            logger.info("run %s: 联网搜索已达上限 %d 轮 ⇒ 本轮撤掉搜索工具（剩 %d 个工具）",
                        req.run_id, MAX_SEARCH_ROUNDS, len(kept))
            use_tools = kept
            if messages:
                # 只追加一次：agent 节点在搜索用尽后还会被自环回来（补齐轮 / 追问轮），
                # 无条件 append 会让同一段声明在 system 里堆 N 份（实测连堆 5 份），
                # 既吃 token 又让模型以为「上限」被反复强调。2026-12-05 审查发现。
                head = messages[0].get("content") or ""
                if "【联网检索已达上限】" not in head:
                    messages[0]["content"] = head + SEARCH_LIMIT_NOTE

    # 流式开关：全局设置打开，且**该模型配置允许流式**（管理端/用户端可关，兼容不支持 SSE 的网关）
    stream = bool(settings.agent_stream) and bool(getattr(provider, "stream_enabled", True))
    content_parts = list(state.get("content_parts") or [])
    dropped_mid_text = list(state.get("dropped_mid_text") or [])
    usage = dict(state.get("usage") or {"prompt_tokens": 0, "completion_tokens": 0,
                                        "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 0})

    # —— 确定性短路①：请假发起（2026-11-03，2026-11-06 改为开后端表单）——
    # 已在 prepare 阶段挑好表单码（`request_form{form_code}`），这里直接作为本轮
    # tool_call 抛出 ⇒ clarify 节点 interrupt ⇒ Java 补全字段 ⇒ 前端渲染。
    # 抢在模型前面的理由与下面「模糊实体」一致：真机实测模型会自己拼一张残缺的卡
    # （负责人成文本框、days 字段丢失），而字段定义本来就在 DB 里。
    if (rounds == 0 and _hitl_enabled() and not (state.get("clarifications") or [])
            and state.get("leave_form")):
        early = state.get("leave_form")
        args = early["arguments"]
        logger.info("run %s: 请假发起 ⇒ 跳过模型，直接开后端表单 %s",
                    req.run_id, args.get("form_code"))
        return {
            "agent_rounds": rounds,
            "allow_tools": allow_tools,
            "pending_calls": [early],
            "content_parts": content_parts,
            "usage": usage,
            "messages": messages + [{
                "role": "assistant", "content": None,
                "tool_calls": [{
                    "id": early["id"], "type": "function",
                    "function": {"name": early["name"],
                                 "arguments": json.dumps(early["arguments"], ensure_ascii=False)},
                }],
            }],
            "_assistant_message": {"role": "assistant", "content": None},
        }

    # —— 确定性短路：这一轮本来就不该让模型开口（2026-11-02，模糊实体澄清）——
    # 前置条件：prepare 已经查到候选（`entity_candidates`）、HITL 开着、还没澄清过、
    # 用户**没有点名**其中任何人、也不是群发语义。
    # 为什么要抢在调模型之前：真机实测模型拿到候选后不肯调 ask_user，而是把名单写进正文
    # （`[阿修bot.](wobVcoRg…)`，userid 成了链接），代码再补一张卡 ⇒ 用户同时看到一段
    # 带机器值的废话和一张按钮卡。这种写法提示词挡不住，只能不给它写的机会。
    # 代价：这一轮不消耗 `agent_rounds`、不产生任何正文 delta —— 界面直接出按钮，更快更干净。
    # 只抢**第一轮**（`rounds == 0`）：一旦模型已经动过工具（比如它自己先查了通讯录），
    # 后续的「它又改成正文列名单」由下面那段兜底合成来接，而不是在这里截胡。
    if (rounds == 0 and _hitl_enabled() and not (state.get("clarifications") or [])
            and entity_clarify_tool.can_short_circuit(state.get("entity_candidates"),
                                                      req.text)):
        early = entity_clarify_tool.build_call(state.get("entity_candidates"), req.text)
        if early:
            _args = early["arguments"]
            _what = (f"{len(_args['fields'])} 个字段" if _args.get("fields")
                     else f"{len(_args.get('options') or [])} 个候选")
            logger.info("run %s: 候选已就绪且用户未点名 ⇒ 跳过模型，直接弹澄清卡（%s）",
                        req.run_id, _what)
            return {
                "agent_rounds": rounds,
                "allow_tools": allow_tools,
                "pending_calls": [early],
                "content_parts": content_parts,
                "usage": usage,
                "messages": messages + [{
                    "role": "assistant", "content": None,
                    "tool_calls": [{
                        "id": early["id"], "type": "function",
                        "function": {"name": early["name"],
                                     "arguments": json.dumps(early["arguments"], ensure_ascii=False)},
                    }],
                }],
                "_assistant_message": {"role": "assistant", "content": None},
            }

    # —— 快速模式：墙钟时限已到 ⇒ 本轮不再开工具，逼它直接给结论 ——
    # 必须改 system 而不是追加 user 轮：追加 user 会与上一轮 user 相邻，
    # 部分兼容网关直接 400（与联网搜索上限那段同款处理）。
    if fast_mode and fast_deadline and clock.elapsed() >= settings.agent_fast_deadline_seconds:
        if use_tools:
            logger.info("run %s: 快速模式已达 %.0fs 时限 ⇒ 本轮撤掉全部工具，直接收口",
                        req.run_id, clock.elapsed())
        use_tools = None
        _note = ("\n\n【快速模式已到时限】本轮不得再调用任何工具，"
                 "请立刻用最简洁的语句给出当前已能确定的结论；"
                 "无法确认的部分一句话说明「无法确认」，不要解释原因。")
        if messages and messages[0].get("role") == "system" and _note not in str(messages[0].get("content")):
            messages[0] = {**messages[0], "content": str(messages[0].get("content") or "") + _note}

    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as http:
        message: dict = {}
        u: dict = {}
        round_text = ""
        suppressed_body = False   # 本轮正文因「模型把调用写成正文」被抑制，不能直接算交付
        planning_suppressed = False  # 本轮正文开头是「我需要联网搜索…」过程独白，已压住
        fast_truncated = False    # 快速模式被时限截断（收口处据此不触发补齐轮）
        deep_truncated = False    # 深度模式被软截止截断（收口处据此不触发补齐轮）
        if stream:
            round_parts: list[str] = []
            round_reason: list[str] = []   # 本轮思维链全文（仅供日志/排障，不外发聚合版）
            buf = ""            # 已收但尚未决定可见性的正文
            emitted = 0         # buf 里已经发出去的长度
            suppress = False    # 命中「调用文本」特征后，本轮正文不再外发
            planning_checked = False  # 开头独白判定只做一次（窗口内没命中就不再判）
            think_sieve = DsmlThinkSieve()  # 流式筛掉 DSML 工具调用标记，只留真推理文字
            # 思考通道同样不许出现「接口/数据源/只返回了N条」这类内部口径
            # （2026-12-06 用户截图：「思考过程」里也在讲接口）。DSML 筛之后再过一道
            # 句读级清洗：上游分片太碎，逐片清洗会把「接口」拆到两片里漏掉。
            think_clean = ThinkJargonSieve()
            # 正文流式清洗：`message.delta` 是边生成边推的，收口处再洗已经来不及
            # —— 用户盯屏时看到的「我需要查询…接口没返回数据」就是这条通道漏的。
            live_clean = LiveTextSieve()
            # 出口质量筛：按完整分句删掉没有分母的百分比，流式与落库口径同源。
            quality_clean = LiveQualitySieve(enabled=is_data_question(req.text))
            think_chunks = 0     # 上游给了多少片思维链（排障用：区分「上游没给」与「链路丢了」）
            think_visible = 0    # 过筛后真正外发多少字
            _last_delta_at = 0.0  # 最后一片正文到达的时刻（到点判「还在不在写」，见 _fast_still_writing）
            # 只有「配了 max_tokens」才多传这个参数：未配时调用签名与改造前**逐字一致**
            # （既有哨兵用 6 参桩替换 _post_stream，多传一个参数会直接 TypeError）。
            # 快速模式默认有值（1536）；深度模式默认 0 = 不传（现状）。
            _fast_kw = _max_tokens_kw
            async for item in _post_stream(http, provider, api_key, messages, use_tools,
                                            temperature, **_fast_kw):
                # ★ docs/126 §1：取消检查点（模型流分片）—— 用户点停止后不再消费后续分片，
                #   也不再产生 think.delta / message.delta（实测「停止后还在思考」的根因）。
                cancellation.check(req.run_id)
                # 快速模式墙钟护栏：每片之前判一次，到点就停（已有正文则截断收口）。
                # 放在循环顶部而不是 delta 分支末尾：分支里有多处 continue，
                # 放末尾会被跳过 —— 那正是「时限形同虚设」的经典写法。
                #
                # ★ 2026-12-09 真机修复（用户「这几轮的对话修复情况」验收时暴露）：
                #   原来「到点且 round_parts 非空」就立刻截断。可是数据类问句在快速模式下
                #   是「第 1 轮 web_search（约 5-6s）→ 第 2 轮才开始写答案」，8s 到点时
                #   正文往往只有两三个字，截断后 `_kept` 不足 10 字 ⇒ 兜底成
                #   「本次生成被时限中断，没有产出可用内容」。实测 3/3 个数据问句全中，
                #   而这句话对用户毫无用处（他要的是数字）。
                #   所以到点后加一道「最小作答窗口」：正文还没成形就再给它写的时间，
                #   但总时长有硬上限（2× 时限），避免把「快速」变成「无上限」。
                # 深度模式软截止：到点停流、保留已生成正文；没有正文则最多再等 grace 秒。
                # 放在分片循环顶部，reasoning_content 与 delta 都受约束。
                if deep_mode and deep_deadline and clock.elapsed() >= deep_deadline:
                    _len_now = sum(len(x) for x in round_parts)
                    _hard_cap = deep_deadline + _DEEP_GRACE_SECONDS
                    if (_len_now < _DEEP_MIN_ANSWER_CHARS
                            and clock.elapsed() < _hard_cap):
                        pass   # 还没成形：再给一个最小作答窗口
                    else:
                        deep_truncated = True
                        logger.warning(
                            "run %s: 深度模式已到 %.1fs 软时限 ⇒ 截断并收口"
                            "（本轮已写 %d 字）", req.run_id, clock.elapsed(), _len_now)
                        break
                if (fast_mode and fast_deadline and round_parts
                        and clock.elapsed() >= settings.agent_fast_deadline_seconds):
                    _now_text = "".join(round_parts)
                    _len_now = len(_now_text)
                    _hard_cap = settings.agent_fast_deadline_seconds * 2
                    # ★ 2026-12-11：判「成形」不够，还要判「还在不在写」。
                    #   用户截图：表格只写了 1 行就被收口（末尾 `|` + 含数字 ⇒ 静态判据放行）。
                    #   模型正在高速出片时截断 = 必然不完整，此时继续写到硬上限。
                    _writing = _fast_still_writing(_last_delta_at, time.monotonic())
                    if ((not _answer_looks_formed(_now_text) or _writing)
                            and clock.elapsed() < _hard_cap):
                        pass   # 到点但答案还没成形 / 还在写 ⇒ 继续，直到够长或撞硬上限
                    else:
                        fast_truncated = True
                        logger.warning("run %s: 快速模式已到 %.1fs 时限 ⇒ 截断已生成正文并收口"
                                       "（本轮已写 %d 字）", req.run_id, clock.elapsed(), _len_now)
                        break
                if item[0] == "think":
                    # 上游思维链供 H5「思考模式」展示。豆包/DeepSeek 把 DSML 工具调用块
                    # 塞进 reasoning_content，原样透传会在「思考过程」里显示 <|DSM|> 乱码
                    # （2026-11-28 用户截图）——过流式筛后再发，块内文字不外泄。
                    # 不并入正文、不落 assistant 内容 —— 正文口径/引用抽取/计费都不受影响。
                    clock.check()
                    visible = think_sieve.feed(item[1])
                    think_chunks += 1
                    if visible:
                        visible = think_clean.feed(visible)
                    if visible and not fast_mode:
                        think_visible += len(visible)
                        _emit("think.delta", {"text": visible})
                    round_reason.append(item[1])
                elif item[0] == "delta":
                    clock.check()
                    t = item[1]
                    round_parts.append(t)
                    # 最后一片正文到达的时刻：到点时据此判「还在不在写」（见 _fast_still_writing）。
                    # 放在 append 之后、任何 continue 之前 —— 被抑制的正文同样说明上游在产出。
                    _last_delta_at = time.monotonic()
                    if suppress:
                        continue
                    buf += t
                    if _CALL_TEXT_SIG_RE.search(buf):
                        # 模型把工具调用写成了正文：这段文字不该出现在回答里。
                        # 已经发出去的前缀（promise 句之类）收不回来，但后续一律压住。
                        suppress = True
                        suppressed_body = True
                        logger.warning("正文里出现工具调用文本，本轮正文停止外发（等救援）")
                        continue
                    # 开头先扣一小段，专门用来判「过程独白」：特征要求「人称 + 检索动作」
                    # 同时出现，而「我需要联网搜索」这类开头只有 7~8 个字 —— 不先扣住，
                    # 第一片就以 message.delta 发给用户了，再判定已经收不回来。
                    # 只在开头疑似独白时扣，普通回答照常逐片下发（见 _PLANNING_START_RE）。
                    if emitted == 0 and len(buf) < _PLANNING_HOLD and _PLANNING_START_RE.match(buf):
                        continue
                    if not planning_checked:
                        planning_checked = True
                        if _looks_like_planning(buf):
                            # 本轮正文是「我先去联网搜索…」的计划独白（2026-12-05 真机）。
                            # 不外发、不进 content_parts；收口处按本轮是否有 tool_calls
                            # 决定转进「思考过程」还是走补齐（见下方 stream 收口段）。
                            planning_suppressed = True
                            suppress = True
                            logger.warning("正文开头是过程独白（宣告即将检索），本轮正文停止外发：%s",
                                           buf[:_PLANNING_WINDOW].replace("\n", " "))
                            continue
                    # 开头可能是调用表达式时先扣住，攒够 _STREAM_HOLD 再判；否则照常下发
                    if emitted == 0 and len(buf) < _STREAM_HOLD and _looks_like_call_start(buf):
                        continue
                    # 兜底：即便调用文本抑制没命中，也不让任何 DSML 标记直发前端。
                    # 上游分片很碎（真机 117 片 / 479 字），一个 <｜｜DSML｜｜ calls>
                    # 常被切成好几片；无状态 strip_dsml 对「没有 > 的半截」无能为力。
                    # 因此末尾未闭合的 `<...` 先扣住不发，等下一片拼完整再判定：
                    # 拼出完整标记时 _CALL_TEXT_SIG_RE 会命中 suppress，或直接被
                    # strip_dsml 删掉。正常 HTML / 比较符只是延迟一片，不会丢字。
                    pending = buf[emitted:]
                    cut = pending.rfind("<")
                    if cut >= 0 and ">" not in pending[cut:]:
                        pending = pending[:cut]
                    if pending:
                        chunk = strip_dsml(live_clean.feed(pending))
                        chunk = quality_clean.feed(chunk)
                        if chunk:
                            _emit("message.delta", {"text": chunk})
                        emitted += len(pending)
                else:  # ("done", message, usage)
                    message, u = item[1], item[2]
                    # max_tokens 用尽同样属于「正文被硬切开」：不标记的话用户看到
                    # 「直辖市：北京、天津、上海、」这种半句，会以为卡住了（2026-12-09 真机）。
                    if (fast_mode and round_parts
                            and (message or {}).get("_finish_reason") == "length"):
                        fast_truncated = True
                        logger.warning("run %s: 快速模式 max_tokens 用尽 ⇒ 按截断收口", req.run_id)
            # 流结束：把筛里残余（未闭合 DSML 块会被丢弃）放出，避免末尾丢字
            _live_tail = live_clean.finish()
            _live_tail = quality_clean.finish() or _live_tail
            if _live_tail and not suppress:
                _emit("message.delta", {"text": strip_dsml(_live_tail)})
            _tail = think_sieve.finish()
            if _tail:
                _tail = think_clean.feed(_tail)
            if not _tail:
                _tail = think_clean.finish()
            if _tail and not fast_mode:
                think_visible += len(_tail)
                _emit("think.delta", {"text": _tail})
            # 「深度思考」界面空着时，这条日志能直接区分两种原因：
            #   chunks=0 ⇒ 上游这轮没给 reasoning_content（换模型/重试即可，不是 bug）；
            #   chunks>0 且 visible=0 ⇒ 被 DSML 筛整段吞掉了（那才是链路 bug）。
            logger.info("run %s: 思维链 model=%s key=%s ref=%s cred=%s chunks=%d visible=%d chars",
                        req.run_id, getattr(provider, "model", "?"),
                        getattr(provider, "key", "?"), req.model_ref,
                        "有" if req.model_credential else "无",
                        think_chunks, think_visible)
            if fast_truncated or deep_truncated:
                # 截断必须**明说**：否则用户会把半截答案当成完整结论。
                # 快速模式是「超时降级」，深度模式是「到软截止收口」；两者都保留已生成正文。
                # 先把末尾写了一半的片段剪掉再标注：真机截断在表格中间，
                # 只留「表头 + 分隔线」的空表比不给答案更误导（用户会以为该类没有数据）。
                _mode_label = "快速模式" if fast_truncated else "深度模式"
                _trimmed = trim_truncated_tail("".join(round_parts))
                if _trimmed != "".join(round_parts):
                    logger.info("run %s: %s截断，剪掉末尾未写完片段 %d 字符",
                                req.run_id, _mode_label,
                                len("".join(round_parts)) - len(_trimmed))
                    round_parts = [_trimmed]
                # 极端兜底：剪完什么都不剩（整段只有一句悬空引导语）时，
                # 不能只留一个标注——那等于给了个空答案。
                _kept = "".join(round_parts).strip()
                _rescued = False   # 是否由「快模型兜底」产出了完整答案（决定要不要贴「已简化」标注）
                # ★ 2026-12-10：判定从「没有正文」扩到「只剩表头」——见 _has_header_only_table。
                if (deep_truncated or fast_truncated) and (not _kept
                                                           or _has_header_only_table(_kept)):
                    # 到时限仍没有正文：用快模型基于已有工具结果补一段可用答案，
                    # 避免用户只看到「没有产出可用内容」。
                    #
                    # ★ 2026-12-10 扩到快速模式（原先是 deep 专用）。真机现象：
                    #   H5 快捷问「请用一张表汇总…」在快速模式下 2 个工具轮把 12s 吃光，
                    #   24s 硬上限到点时正文还没成形 ⇒ 剪掉半截表头后什么都不剩 ⇒
                    #   兜底成「本次生成被时限中断」。可数据其实已经取到了，
                    #   用户要的是那张表，不是一句道歉。
                    #   快速模式的救援提示词更严：不列表、限行数、禁止再调工具。
                    _fast_provider = (provider if req.model_credential
                                      else gateway.fast_provider(provider))
                    _fast_provider = _dc_replace(_fast_provider, thinking_off=True)
                    if fast_truncated:
                        _rescue_hint = ("请直接基于以上工具结果给出最终答案："
                                        "一张表，最多 10 行，每类最多 1 个例子，表格后一句总结；"
                                        "不要开场白，不要解释过程，不要再调用任何工具。")
                        _rescue_tokens = min(int(fast_max_tokens or 1200), 1200)
                    else:
                        _rescue_hint = ("请直接基于以上工具结果给出简洁、可读的最终答案；"
                                        "不要继续思考，不要列全量，每类最多 3 个例子。")
                        _rescue_tokens = fast_max_tokens or 1200
                    try:
                        _fm, _ = await _post_non_stream(
                            http, _fast_provider, _fast_provider.api_key(),
                            list(messages) + [{"role": "user", "content": _rescue_hint}],
                            None, temperature, _rescue_tokens)
                        _fast_body = str(_fm.get("content") or "").strip()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("run %s: %s时限后的快速兜底失败：%s",
                                       req.run_id, "深度" if deep_truncated else "快速",
                                       str(exc)[:300])
                        _fast_body = ""
                    if _fast_body and not _has_header_only_table(_fast_body):
                        logger.info("run %s: %s时限无正文 ⇒ 快模型兜底产出 %d 字",
                                    req.run_id, "深度" if deep_truncated else "快速",
                                    len(_fast_body))
                        round_parts = [_fast_body]
                        _kept = _fast_body
                        _rescued = True
                        _emit("message.delta", {"text": _fast_body})
                    elif _fast_body:
                        # 兜底模型自己也只写了表头：不能把它当成「有产出」交给前端
                        # （前端会渲染成「本轮只列出了表头」），按失败处理。
                        logger.warning("run %s: 快模型兜底只产出了表头（无数据行）⇒ 按无产出处理",
                                       req.run_id)
                # 兜底没成功、而 _kept 只是表头 ⇒ 前端会渲染成「本轮只列出了表头」，
                # 那句话对用户毫无用处；按无产出处理，走下面的兜底文案。
                if not _rescued and _kept and _has_header_only_table(_kept):
                    _kept = ""
                if not _kept or (len(_kept) < 10 and _kept[-1] not in "。！？!?."):
                    _has_imgs = bool(state.get("tool_image_urls")) and bool(
                        _IMAGE_INTENT_RE.search(req.text or ""))
                    # ★ 2026-12-11 用户要求：别让用户等一分多钟只拿到一句道歉。
                    #   生产真机 run_20261211001529_269157 等了 74s 拿到
                    #   「本次思考已达到时限，没有产出可用内容」—— 可工具数据**已经取到了**。
                    #   这里在道歉之前先把已取到的工具结果整理出来（不编造、不外泄内部口径、
                    #   解析不了就只报条数）；拿不到可用数据才退回原来的道歉文案。
                    _digest = ""
                    if not _has_imgs:
                        try:
                            _digest = _tool_digest_markdown(
                                messages, "快速模式" if fast_truncated else "深度模式")
                        except Exception as exc:      # noqa: BLE001
                            logger.warning("run %s: 工具结果兜底摘要失败：%s",
                                           req.run_id, str(exc)[:200])
                            _digest = ""
                    if _digest:
                        logger.info("run %s: 时限无正文 ⇒ 用已取到的工具结果兜底（%d 字）",
                                    req.run_id, len(_digest))
                        _fallback = _digest
                    elif _has_imgs:
                        _fallback = "已取到以下相关图片："
                    elif fast_truncated:
                        _fallback = ("本次生成被时限中断，没有产出可用内容。"
                                     "请重试，或打开「思考」以获取完整回答。")
                    else:
                        _fallback = ("本次思考已达到时限，没有产出可用内容。"
                                     "请重试，或改用快速模式。")
                    round_parts = [_fallback]
                    _emit("message.delta", {"text": _fallback})
                else:
                    # 独立成段：直接粘在表格单元/句尾会破坏 Markdown（真机截断在表格中间，
                    # 结果最后一行变成 `| 曲艺 | 6 | 四川省非遗数据库（回答已简化）`）。
                    # ★ 兜底救援产出的是一段**完整**答案，不是被截断的半截，别再贴标注。
                    if _rescued:
                        _note = ""
                    else:
                        _note = ("\n\n（回答已简化）" if fast_truncated
                                 else "\n\n（已到思考时限，以下为已生成内容）")
                    if _note:
                        round_parts.append(_note)
                        _emit("message.delta", {"text": _note})
                # 截断轮没有 tool_calls 语义：合成一条 assistant 消息，让后续
                # _parse_tool_calls 拿到空表（否则 message 还是 {}，行为不确定）。
                message = {"role": "assistant", "content": "".join(round_parts)}
            round_text = "".join(round_parts)
        else:
            _fast_kw2 = _max_tokens_kw
            message, u = await _post_non_stream(http, provider, api_key, messages, use_tools,
                                                temperature, **_fast_kw2)
            # 非流式路径同样把思维链透出（否则「关掉流式就没有思考过程」，两形态不一致）
            _reason = message.get("reasoning_content") or message.get("reasoning")
            if _reason:
                # 非流式整段到手，直接过 DSML 筛 + 接口话术清洗（与流式同口径）
                _raw_reason = strip_dsml(_reason)
                _clean_reason = scrub_think_text(_raw_reason)
                if not _clean_reason and is_english_only(_raw_reason):
                    # 与流式同口径：整段英文思考被丢弃时补一句中文说明，
                    # 否则「关掉流式」这一形态下思考块直接是空的。
                    _clean_reason = EN_THINK_OMITTED_NOTE
                if _clean_reason and not fast_mode:
                    _emit("think.delta", {"text": _clean_reason})

    usage["prompt_tokens"] += int(u.get("prompt_tokens") or 0)
    usage["completion_tokens"] += int(u.get("completion_tokens") or 0)
    # 缓存命中/未命中同样跨工具轮累加；上游没给就留 0，Java 侧按「全部未命中」保守计价。
    usage["prompt_cache_hit_tokens"] = int(usage.get("prompt_cache_hit_tokens") or 0) + int(
        u.get("prompt_cache_hit_tokens") or u.get("cache_hit_tokens") or 0)
    usage["prompt_cache_miss_tokens"] = int(usage.get("prompt_cache_miss_tokens") or 0) + int(
        u.get("prompt_cache_miss_tokens") or u.get("cache_miss_tokens") or 0)

    calls = _parse_tool_calls(message)
    assistant_calls = message.get("tool_calls")
    assistant_in_messages = False

    # 补齐轮只许写正文：真机实测模型在这一轮仍会惯性吐 tool_calls（MiniMax 连吐数轮），
    # 若保留它们，delivery_pending 的 `not calls` 就变假 ⇒ 补齐被跳过 ⇒ finalize 把
    # 「工具查询结果汇总」这种中间态当成最终交付还记 SUCCEEDED。这里一律丢弃。
    # 丢弃后必须补一条纯文本 assistant 消息：否则 messages 里会留下没有 tool 消息回应的
    # 孤儿 tool_calls（上游直接 400），或出现连续两条 user 消息。
    #
    # 同一处理必须覆盖「工具轮用尽」（2026-12-08 真机）：`rounds >= MAX_TOOL_ROUNDS` 时
    # 本轮**没有下发工具表**，模型却仍编出 tool_calls（日志 4 个真实调用之外的第五轮），
    # 于是本轮正文被判为「中间轮内容」丢进 dropped_mid_text ⇒ content_parts 空 ⇒
    # 用户拿到「已完成的工具查询结果：· xxx 成功」的工具清单，一句答案都没有。
    # 判据是「本轮有没有给工具」而不是「是不是补齐轮」：没给工具就一定是幻觉调用。
    if calls and (continuation or not allow_tools):
        logger.warning("run %s: %s 模型仍返回 %d 个 tool_calls，已丢弃（本轮只写正文）：%s",
                       req.run_id, "补齐轮" if continuation else "工具轮已用尽",
                       len(calls), [c.get("name") for c in calls])
        calls = []
        assistant_calls = None
        messages.append({"role": "assistant",
                         "content": str(message.get("content") or "")})
        assistant_in_messages = True

    # 兜底：模型把工具调用写成正文时必须**在判定「这是不是最终回答」之前**救回来，
    # 否则这一轮会带着「请稍等，我正在为您查询」直接收尾（工具一次都没执行）。
    if not calls and use_tools:
        allowed = {n for n in (_tool_name(t) for t in use_tools) if n}
        rescued = _rescue_textual_calls(str(message.get("content") or ""), allowed)
        if rescued:
            logger.warning("模型把工具调用写成了正文，已还原为真实调用：%s",
                           [c["name"] for c in rescued])
            calls = rescued
            assistant_calls = [{
                "id": c["id"],
                "type": "function",
                "function": {"name": c["name"],
                             "arguments": json.dumps(c["arguments"], ensure_ascii=False)},
            } for c in rescued]

    quality_report: dict[str, Any] = {}
    if stream:
        # 流式分支的正文统一在这里收口：清理掉调用文本，再把「还没发出去的部分」补发。
        # 这样界面看到的、落库的、以及后续上下文里的正文三者同源。
        # DSML 整块删除**无条件执行**：真机实证模型会把整段调用写进正文且可能不带
        # 真正的 tool_calls（calls 为空），只在 `if calls` 分支里清就会漏（用户二次截图）。
        cleaned = _drop_dsml_blocks(round_text)
        cleaned = _strip_call_text(cleaned) if calls else cleaned
        cleaned = strip_dsml(cleaned)          # 兜底：孤立/半截标记
        # 内部术语清洗**无条件执行**：最终回答轮 calls 为空，不能只在 _strip_call_text
        # 里做——否则用户看到的正是最终回答里的 mcp__ 工具名与「接口直接返回」。
        cleaned = strip_internal_jargon(cleaned)
        # 系统提示词规则名（【联网检索已达上限】/分支 C…）与开头的检索过程复述段落：
        # 用户要的是答案，不是内部机制名与检索日志（2026-12-05 真机，提示词压不住）。
        # **只在最终交付轮做**（calls 为空）：中间轮正文本来就不进正文通道，
        # 而在中间轮剥离开头段落会破坏「上一轮说了什么」的上下文一致性。
        if not calls:
            cleaned = strip_internal_rules(cleaned)
            cleaned = strip_process_recap(cleaned)
            # 开头「让我去查一下…」的自述句（2026-12-09 真机）：用户要答案，不是
            # 模型的自言自语。只删开头、只删不含数字的句子，见函数注释。
            cleaned = strip_leading_narration(cleaned)
            # 验收模板行（`完成状态：部分完成` / `完成依据：…`）：
            # **只在非成稿文档类**删。成稿文档（周报/报告/方案）反过来要求写这三要素
            # （delivery.DELIVERY_REQUIRED），删了会让 assess_delivery 判「缺三要素」
            # ⇒ 无限补齐（2026-12-09 实测 3 轮）。两头必须同口径：
            # 这里与 `assess_delivery(..., doc=...)` 用**同一个判据** `is_document_request`。
            # 不能再用 is_delivery_request —— 「做个汇总表」含「汇总」命中 DELIVERY_RE，
            # 会连带把三要素留在表格后面（真机 A4 缺陷）。
            if not delivery.is_document_request(req.text):
                cleaned = strip_delivery_meta(cleaned)
            # 出口质量硬校验：数据类问句若出现无分母百分比/缺口径来源，做保守修正。
            # 不额外调模型（避免延迟翻倍）；只删无依据的百分比并追加诚实说明。
            cleaned, quality_report = enforce(cleaned, data_question=is_data_question(req.text))
            if quality_report["violations"]:
                logger.info("run %s: answer quality %s", req.run_id,
                            {k: quality_report[k] for k in ("violations", "applied", "changed")})
        if cleaned != round_text:
            round_text = cleaned
        if planning_suppressed:
            # 本轮正文开头是「我需要联网搜索…」的过程独白（流式里已压住，未外发）。
            # 按本轮**是否真的还要调工具**分两种收口，绝不能一律丢掉：
            #   · 有 calls ⇒ 确认是中间轮：独白不是交付，转进「思考过程」让用户在
            #     思考模式下看到模型在做什么（上游没给 reasoning_content 时这里就是
            #     唯一的思考来源），**不进 content_parts** —— 落库/引用/计费口径保持干净。
            #   · 无 calls ⇒ 判定误杀（真正的答案开头恰好长得像独白）：正文已被压住，
            #     界面会空着，所以置 suppressed_body 走既有补齐轮把它接着写完。
            if calls:
                if round_text.strip():
                    # 快速模式不外发思考：连「转进思考过程」也不做，直接丢弃。
                    if not fast_mode:
                        # ★ 2026-12-09：这条路径原来**裸发原文**，绕过了思考通道的
                        #   出口清洗 —— 真机 chunks=0 时思考块里那几行全是从这里来的，
                        #   英文/接口话术一律原样透传。现在与 think.delta 同口径。
                        _vis = scrub_think_text(round_text)
                        if _vis:
                            _emit("think.delta", {"text": _vis})
                    dropped_mid_text.append(round_text)
                # docs/126 §4：正文不进交付，但图片是工具结果证据，单独留进完成帧。
                _imgs = extract_md_images(round_text)
                if _imgs:
                    content_parts.extend(_imgs)
                    logger.info("run %s: 中间轮保留 %d 张图片进完成帧", req.run_id, len(_imgs))
                logger.info("run %s: 中间轮过程独白已转进思考过程（%d 字），不进正文",
                            req.run_id, len(round_text))
                round_text = ""
            else:
                # **误杀**（最终回答的开头恰好长得像独白，如「好的，我来帮你查一下这个政策」）。
                # 这里不能置 suppressed_body 走补齐：补齐 2 轮仍不达标时 finalize 会追加
                # 「【本轮回答不完整】上面的文字不得当作结果使用」，用户从头到尾看不到那句
                # 真实答案 —— 误杀代价远大于漏放一句独白。所以解除抑制、把正文补发出去。
                logger.warning("run %s: 最终轮正文开头疑似过程独白，但本轮无工具调用 ⇒ 判为误杀，"
                               "解除抑制并补发正文（%d 字）", req.run_id, len(round_text))
                planning_suppressed = False
        elif calls and round_text.strip():
            # 兜底（2026-12-05 真机）：开头判据只覆盖本轮**前 60 字**，而模型常常是
            # 「先说 web_fetch 抓取失败」→ 40 字之后才冒出「我将立即执行新一轮联网搜索」。
            # 这类后续独白开头判据抓不到，流式里也已经发给用户收不回来了 —— 但**落库、
            # 引用抽取、计费、上下文里的最终交付**不能带着它。所以只要本轮确实还要调工具
            # （calls 非空），本轮正文一律不算交付：转进思考过程、不进 content_parts。
            # 界面那部分残留靠提示词约束（禁止在调用轮写过程说明）从源头压掉。
            if not fast_mode:
                # 同 1417 行：与 think.delta 同口径清洗后再发（2026-12-09）
                _vis = scrub_think_text(round_text)
                if _vis:
                    _emit("think.delta", {"text": _vis})
            dropped_mid_text.append(round_text)
            # 同上：正文转思考，图片不跟着丢。
            _imgs = extract_md_images(round_text)
            if _imgs:
                content_parts.extend(_imgs)
                logger.info("run %s: 中间轮保留 %d 张图片进完成帧", req.run_id, len(_imgs))
            logger.info("run %s: 中间轮正文（%d 字）非交付内容，已转进思考过程、不进正文",
                        req.run_id, len(round_text))
            round_text = ""
        if len(round_text) > emitted and not planning_suppressed:
            # 补发段与收口同口径：先整块删、再逐标记删，避免把 suppress 扣住后
            # 残留的半截标记或参数值碎片补回前端（用户二次截图「数据返回格式问题」）。
            tail = strip_dsml(_drop_dsml_blocks(round_text[emitted:]))
            if tail:
                _emit("message.delta", {"text": tail})
        if round_text:
            content_parts.append(round_text)
    elif not calls:
        # 非流式：该 message 即最终回答，本地切片为 delta（保持事件契约）。
        # 与流式收口同口径先清 DSML 整块/调用文本再下发：模型把整段 DSML 调用
        # 写进正文时，非流式路径裸透传同样会让用户看到一屏乱码。
        content = str(message.get("content") or "")
        content = strip_dsml(_drop_dsml_blocks(_strip_call_text(content)))
        content, quality_report = enforce(content, data_question=is_data_question(req.text))
        if quality_report["violations"]:
            logger.info("run %s: answer quality %s", req.run_id,
                        {k: quality_report[k] for k in ("violations", "applied", "changed")})
        for ch in content:
            clock.check()
            _emit("message.delta", {"text": ch})
        content_parts.append(content)

    if calls:
        # 本轮是「要调工具 / 要追问」的轮次：assistant 消息在这里并入上下文。
        # tools 与 clarify 两个节点因此都**只追加工具结果**、不自行追加 assistant 消息，
        # 保证 assistant 消息只出现一次（否则会出现「同一 tool_calls 重复」的非法消息序列）。
        # 用 assistant_calls 而不是 message["tool_calls"]：救回来的调用只在 assistant_calls 里，
        # 且它们的 id 必须与下游 tool 消息的 tool_call_id 一致，否则上游直接 400。
        messages.append({"role": "assistant", "content": message.get("content"),
                         "tool_calls": assistant_calls})
        assistant_in_messages = True

    # —— 确定性开表（Java 判定，agent 只执行）——
    # 触发条件：模型这一轮**没有**任何工具调用、本轮也还没有过澄清/表单回执
    # （`clarifications` 为空 ⇒ 不是续跑后的第二轮），而后端下发了 `form_hint`
    # （该数字人只绑一张表 + 用户原话点名了这项任务）。
    # 为什么必须在**图里**开表：`request_form` 的语义是走到 `clarify` 节点 `interrupt()`，
    # 只有 `interrupt()` 才会把挂起态写进 checkpointer；若改由后端在流末补发一帧，
    # 图里没有断点，用户提交表单后 /resume 无从恢复（实测表现为续跑零帧、模型不再确认）。
    if (not calls and not continuation and _hitl_enabled()
            and not (state.get("clarifications") or [])):
        hint = (state.get("req") or {}).get("form_hint") or {}
        hint_code = hint.get("form_code") if isinstance(hint, dict) else None
        if hint_code:
            hint_args: dict[str, Any] = {"form_code": hint_code}
            if hint.get("reason"):
                hint_args["reason"] = hint["reason"]
            # 两种表示不能混：状态里的 pending_calls 是**归一化**形状 {id,name,arguments(dict)}
            # （见 _parse_tool_calls / tools 节点），而回注上下文的消息必须是 OpenAI 的
            # tool_calls 形状（function.name / function.arguments 字符串）。
            calls = [{"id": "call_form_hint_1", "name": "request_form",
                      "arguments": hint_args}]
            messages.append({"role": "assistant", "content": message.get("content"),
                             "tool_calls": [{
                                 "id": "call_form_hint_1",
                                 "type": "function",
                                 "function": {
                                     "name": "request_form",
                                     "arguments": json.dumps(hint_args, ensure_ascii=False),
                                 },
                             }]})

    # —— 确定性澄清卡（2026-11-02，**连接器无关**）——
    # 与上面 form_hint 同一套思路：模型这一轮**一个工具都没调**（典型表现就是把「请提供姓名」
    # 当成了答案直接收尾），而 prepare 已经查到真实候选 ⇒ 代码替它把按钮弹出来。
    # 条件比 form_hint 更严，三层缺一不可：
    #   ① 真查到候选（查不到就退回模型的文字追问 —— 宁可不弹，也不弹空卡）；
    #   ② 本轮零工具调用、且还没澄清过（`clarifications` 为空 ⇒ 不是续跑后的第二轮）；
    #   ③ 模型这句回复**确实是在反问人名**、或者干脆是空的 ——
    #      若它已经给出了答案（哪怕答错），再插一张「要发给哪一位」的卡只会更乱。
    # 合成后走 clarify 节点 interrupt()，前端渲染真按钮。
    _model_text = str(message.get("content") or "").strip()
    if (not calls and not continuation and _hitl_enabled()
            and not (state.get("clarifications") or [])
            and (state.get("entity_candidates") or [])
            and not entity_clarify_tool.names_in_text(state.get("entity_candidates"), req.text)
            and (not _model_text
                 or entity_clarify_tool.looks_like_person_question(_model_text))):
        synth = entity_clarify_tool.build_call(state.get("entity_candidates"), req.text)
        if synth:
            calls = [synth]
            messages.append({"role": "assistant", "content": message.get("content"),
                             "tool_calls": [{
                                 "id": synth["id"],
                                 "type": "function",
                                 "function": {
                                     "name": synth["name"],
                                     "arguments": json.dumps(synth["arguments"], ensure_ascii=False),
                                 },
                             }]})
            logger.info("run %s: 模型零工具调用 ⇒ 用预取的 %d 个候选合成 ask_user（%s）",
                        req.run_id, len(state.get("entity_candidates") or []),
                        "字段卡" if synth["arguments"].get("fields") else "单选卡")

    # —— 完成判定闸（2026-11-06，docs/86）——
    # 无 tool_calls 就意味着 loop 要收尾了，但「模型没再调工具」≠「目标已达成」。
    # 现场实测：说「帮我写一份周报」，代码已把多源素材注入 system，模型无需调工具，
    # 于是它只回「我先把本周的原始素材拉齐，再整理成周报。」就停下 —— 零工具调用，
    # 旧 loop 直接 finalize，run 记 SUCCEEDED，界面只剩一句导语 + 数据来源卡。
    # 这里不撤回已流出的导语（前端没有撤回通道），而是追加一轮把成稿**接着写完**：
    # content_parts 累积拼接 ⇒ 用户看到「导语 + 正文」，落库/界面/上下文仍同源。
    full_text = "".join(content_parts).strip()
    aggregated = bool((state.get("effective") or {}).get("aggregate"))
    is_delivery = delivery.is_delivery_request(req.text, aggregated)
    is_doc = delivery.is_document_request(req.text)
    complete, reason = delivery.assess_delivery(full_text, is_delivery, doc=is_doc)
    if suppressed_body:
        # 本轮剩下的只是「我先联网检索一下。」这类导语 —— 真正的正文是 DSML /
        # function_call 调用块，已被抑制。若按普通短回答判定为「达标」，界面就会
        # 停在导语上（2026-11-28 真机实测）。只在这种情形下强制回 agent 补齐，
        # 不改 assess_delivery 的全局口径；有 MAX_DELIVERY_RETRIES 兜住不会自环。
        complete, reason = False, "本轮正文为工具调用文本（DSML/function_call），已抑制"
    retries = int(state.get("delivery_retries") or 0)
    delivery_pending = (
        not calls and not complete and retries < delivery.MAX_DELIVERY_RETRIES
    )
    # ★ 2026-12-09 第二轮真机（run_20261209221056_590723）：上一次只修了
    # `suppressed_body=True`，但两轮工具跑完后模型**一个字都没吐**（reason=「本轮没有正文」），
    # 快速模式仍按「保留简短答案」跳过补齐 ⇒ finalize 只能把「已完成的工具查询结果：…」
    # 塞给用户，图片 URL 就在上文也写不出来。空白回答和「正文被抑制」是同一个产品故障的
    # 两种形态：**都没有可见正文**。故这里以 `full_text` 是否为空为唯一补闸条件：
    # 有正文但不完整才保留快速模式的短答案；本轮零正文（含 suppressed）必须补一轮。
    # 另外保留 `suppressed_body` 的显式判断，避免日后有人把 full_text 误算进中间态文本。
    if delivery_pending and not suppressed_body and (
            (fast_mode and full_text) or deep_truncated):
        logger.info("run %s: %s不触发补齐轮（原因：%s）",
                    req.run_id,
                    "快速模式" if fast_mode else "深度模式时限",
                    reason or "未达标")
        delivery_pending = False
    if delivery_pending:
        # 先把本轮 assistant 的导语并入上下文：模型要「接着写」就得看见自己上一句说了什么，
        # 否则只能看到「用户原话 + 继续完成」两条连续 user 消息（部分兼容网关会直接 400，
        # 模型也容易把导语重复输出一遍）。原来只有 ``if calls`` 分支才 append assistant 消息，
        # 而完成判定恰恰发生在**零 tool_calls** 的路径上，所以这里必须单独补。
        # 补齐轮丢弃幻觉 tool_calls 时已经 append 过一条，用标志避免两条连续 assistant。
        if not assistant_in_messages:
            messages.append({"role": "assistant",
                             "content": str(message.get("content") or round_text or "")})
        messages.append({"role": "user",
                         "content": delivery.continuation_prompt(
                             reason, req.text, is_delivery, doc=is_doc)})
        logger.warning("run %s: %s未达标（%s）⇒ 第 %d 次回到 agent 补齐",
                       req.run_id, "交付" if is_delivery else "回答", reason, retries + 1)

    return {
        "agent_rounds": rounds + 1,
        "allow_tools": allow_tools,
        "pending_calls": calls,
        "content_parts": content_parts,
        "dropped_mid_text": dropped_mid_text,
        "usage": usage,
        "messages": messages,
        # 完成判定：每次都写回，避免上一轮的 pending=True 残留导致自环停不下来
        "delivery_pending": delivery_pending,
        "delivery_retries": retries + 1 if delivery_pending else retries,
        "delivery_reason": "" if complete else reason,
        # 记下本轮 assistant 原始消息（调试用；上下文注入已在上面的 messages 里完成）
        "_assistant_message": message,
        # 出口质量校验结果（ violations/applied/changed），供运行日志与真机验收复查
        "answerQuality": quality_report,
    }


# --------------------------------------------------------------------------- tools

async def tools(state: dict) -> dict:
    """执行轮：同层并发执行本轮工具调用，产出 tool.call / tool.result，结果回注消息。"""
    # ★ docs/126 §1：取消检查点（工具入口）—— 停止后不再发起任何工具调用（含副作用）。
    cancellation.check(_req(state).run_id)
    # 防御性过滤：ask_user / request_form / request_confirm 都是内置控制工具、不由业务网关执行
    # （正常路由不会送到这里，但从 clarify 交回的「本轮其余调用」若混入也一律剔除，避免误打网关）。
    calls = _drop_control_calls(state.get("pending_calls"))
    # 防御性过滤（对话级连接器开关）：本次对话被屏蔽的连接器，其工具**即使被模型硬编出来**
    # 也不许执行 —— prepare 已从工具清单里摘掉，这里是第二道闸（模型可能凭记忆编工具名）。
    # ⚠️ 这里**不能直接丢弃**调用：每个 tool_call_id 都必须有对应的 tool 消息，
    # 丢掉会让下一轮请求被上游判为「tool 消息缺失」。正确做法是执行队列里排除、
    # 但仍回注一条 ok=False 的结果 —— 模型据此如实说「该应用在本次对话中未启用」。
    blocked_calls = _blocked_connector_calls(calls, _req(state).disabled_connectors)
    if blocked_calls:
        blocked_ids = {c.get("id") for c in blocked_calls}
        calls = [c for c in calls if c.get("id") not in blocked_ids]

    # —— 联网搜索轮次上限的第二道闸（2026-12-05）——
    # agent 节点已从工具表里摘掉搜索工具，但模型仍可能凭记忆硬编 web_search 调用。
    # 这里按本 run 已用轮次再拦一次：拦下的调用**不回注空结果**（模型会当成「网上没有」），
    # 而是回注一条明确文案，让它基于已有证据收尾。web_fetch 不受此闸影响。
    search_rounds_before = int(state.get("search_rounds") or 0)
    over_limit_calls: list[dict] = []
    if search_rounds_before >= MAX_SEARCH_ROUNDS:
        over_limit_calls = [c for c in calls if c.get("name") in _SEARCH_ROUND_TOOLS]
        if over_limit_calls:
            over_ids = {c.get("id") for c in over_limit_calls}
            calls = [c for c in calls if c.get("id") not in over_ids]
            logger.warning("run %s: 搜索轮次已用尽（%d/%d），拦下 %d 个搜索调用",
                           _req(state).run_id, search_rounds_before, MAX_SEARCH_ROUNDS,
                           len(over_limit_calls))
    # 本轮是否发起了新的一轮搜索（一轮内多个并行搜索算 1 轮）
    searched_this_round = any(c.get("name") in _SEARCH_ROUND_TOOLS for c in calls)

    # MCP 熔断（docs/89 §8.2）：先按本 run 的熔断状态 + 单轮同 server 上限分流。
    # 短路的调用不真实执行，但回注 ok=False，模型据此直接告知用户数据源不可用，
    # 不再「继续尝试」一堆注定失败的接口。非 MCP 工具零影响。
    breakers_before = dict(state.get("mcp_breakers") or {})
    calls, shorted_calls = _plan_mcp_calls(calls, breakers_before)
    clock = _clock(state)
    # 运行期对象不进状态（checkpointer 要求纯数据）：按入参重建工具客户端
    tool_client = ToolClient.from_request(_req(state).user_token)
    top_k, threshold, retrieval_mode, kb_scope = state["search_params"]
    parallel = bool(settings.agent_parallel_tools)
    max_concurrency = max(1, int(settings.agent_max_concurrency or 1))

    # assistant 消息已由 agent 节点并入上下文（见 nodes.agent）；此处只追加工具结果。
    messages = list(state.get("messages") or [])

    search_params = (top_k, threshold, retrieval_mode, kb_scope)
    tool_calls_log = list(state.get("tool_calls_log") or [])
    citations = list(state.get("citations") or [])
    # 文档/图片富文本兜底：把工具结果里的 image_url 单独留一份，收口时按用户诉求决定是否贴出。
    tool_image_urls = list(state.get("tool_image_urls") or [])
    tool_image_items = list(state.get("tool_image_items") or [])
    tool_area_names = list(state.get("tool_area_names") or [])
    internal_web_used = 0   # docs/126 §3：heritage_query 内部联网，按 1 轮计入预算

    outcomes: list[ToolOutcome] = []
    async for item in _run_tool_calls(calls, tool_client, search_params, parallel, max_concurrency):
        if item[0] == "event":
            clock.check()
            _emit(item[1], item[2])
        else:  # ("done", outcomes)
            outcomes = item[1]

    for call, outcome in zip(calls, outcomes):
        tool_calls_log.append({"name": outcome.name, "arguments": outcome.arguments, "ok": outcome.ok,
                               "digest": _tool_digest(outcome.data)})
        if outcome.ok:
            for it in _collect_image_items(outcome.data):
                if it["url"] not in tool_image_urls:
                    tool_image_urls.append(it["url"])
                    tool_image_items.append(it)
            for name in _collect_field(outcome.data, "area_name"):
                if name not in tool_area_names:
                    tool_area_names.append(name)
        # —— 联网检索评估日志（2026-12-05 用户要求「分开打印」）——
        # 检索词 / 每条结果相关性打分 / 判定理由三类信息各自独立成条，既进运行日志
        # （排障「为什么判定无结果」），也作为独立事件 search.eval 下发（前端可选用展示，
        # 不进正文、不与 message.delta 混流）。工具侧已有同内容 logger，这里是节点侧汇总。
        if outcome.name in _SEARCH_ROUND_TOOLS and outcome.ok and isinstance(outcome.data, dict):
            _emit_search_eval(outcome)
        # 内部兜底补记：不发这条，监控里就只见 heritage_query 一次调用，
        # 看不到「其实搜过网」，且搜索轮次闸形同虚设。
        if outcome.name == "heritage_query" and isinstance(outcome.data, dict):
            _fb = outcome.data.get("mode")
            if _fb in _HERITAGE_FALLBACK_MODES:
                _emit_internal_web_eval(outcome.data)
                tool_calls_log.append({
                    "name": "web_search", "arguments": {"query": outcome.data.get("webQuery") or ""},
                    "ok": _fb == "web_fallback", "digest": "",
                    "internal": True, "via": "heritage_query",
                })
                internal_web_used += 1
        seen = {x["docId"] for x in citations}
        citations.extend(c for c in _citations_from_tool(outcome.name, outcome)
                         if c["docId"] not in seen)
        messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": json.dumps({"ok": outcome.ok,
                                   "data": None if outcome.data is None else outcome.data,
                                   "error": outcome.error}, ensure_ascii=False),
        })

    # 更新熔断状态：只有真实执行过的调用才计数（成功清零 / 失败累加到阈值置 tripped）。
    # 下一轮 tools() 会读到它，把该 server 的全部调用直接短路。
    executed_summary = [{"name": o.name, "ok": o.ok} for o in outcomes]
    mcp_breakers = _update_breakers(breakers_before, executed_summary)

    # 熔断短路的调用：回注 ok=False + 明确文案。绝不丢弃 —— 每个 tool_call_id
    # 都必须有对应 tool 消息，否则上游判「tool message missing」协议错误。
    for call in shorted_calls:
        reason = call.get("_breaker_reason") or MCP_BREAKER_ERROR
        tool_calls_log.append({"name": call.get("name"), "arguments": call.get("arguments") or {},
                                "ok": False, "digest": ""})
        _emit("tool.result", {"name": call.get("name"), "ok": False, "summary": reason})
        messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": json.dumps({"ok": False, "data": None, "error": reason}, ensure_ascii=False),
        })
        logger.warning("MCP 工具熔断短路：%s（server=%s）", call.get("name"),
                       _connector_of_tool_name(call.get("name")))

    # 被对话级开关拦下的连接器调用：回注一条 ok=False 的结果。
    # 必须回注而不是丢弃 —— 每个 tool_call_id 都要有对应的 tool 消息，
    # 丢掉会让下一轮请求被上游判为协议错误（"tool message missing"）。
    for call in blocked_calls:
        tool_calls_log.append({"name": call.get("name"), "arguments": call.get("arguments") or {},
                                "ok": False, "digest": ""})
        messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": json.dumps({
                "ok": False, "data": None,
                "error": "该连接器在本次对话中已被关闭，未执行该调用（连接器本身未被解绑，"
                         "重新开启后即可使用）"}, ensure_ascii=False),
        })

    # 搜索轮次用尽后被拦下的调用：回注明确文案（不是空结果）。
    # 「空结果」会被模型当成「网上查不到」并据此拒答 —— 那正是本次要消灭的行为。
    for call in over_limit_calls:
        tool_calls_log.append({"name": call.get("name"), "arguments": call.get("arguments") or {},
                               "ok": False, "digest": ""})
        _emit("tool.result", {"name": call.get("name"), "ok": False,
                              "summary": f"联网搜索已达上限（{MAX_SEARCH_ROUNDS} 轮），本次未执行"})
        messages.append({
            "role": "tool",
            "tool_call_id": call["id"],
            "content": json.dumps({
                "ok": False, "data": None,
                "error": f"本轮联网搜索已达上限（{MAX_SEARCH_ROUNDS} 轮），本次调用未执行。"
                         "请基于已检索到的证据作答并标注来源；证据不足时如实说明局限，"
                         "不得再声称继续检索，也不得编造来源。"}, ensure_ascii=False),
        })

    return {"messages": messages, "tool_calls_log": tool_calls_log,
            "citations": citations, "pending_calls": [], "mcp_breakers": mcp_breakers,
            "tool_image_urls": tool_image_urls,
            "tool_image_items": tool_image_items,
            "tool_area_names": tool_area_names,
            "search_rounds": search_rounds_before
                             + (1 if searched_this_round or internal_web_used else 0)}


async def _run_tool_calls(calls: list[dict], tool_client: ToolClient, search_params: tuple,
                          parallel: bool, max_concurrency: int):
    """执行一轮内的全部工具调用：产出 ("event", type, data)×N，末项 ("done", outcomes)。

    走编排器：彼此独立时并发执行（省等待），并发度有上限（不把业务网关打满）。
    parallel=False 时 max_concurrency=1，等价于原串行语义。
    """
    top_k, threshold, retrieval_mode, kb_scope = search_params
    subtasks = [
        # 检索类工具透传专家配置参数（真实生效），其他工具原样透传
        SubTask(id=call["id"] or f"call_{i}", tool=call["name"],
                arguments=retrieval.inject_search_params(call["name"], dict(call["arguments"]),
                                                         top_k, threshold, retrieval_mode, kb_scope))
        for i, call in enumerate(calls)
    ]

    async def invoke_tool(name: str, arguments: dict):
        outcome = await tool_client.invoke(name, arguments)
        return outcome.ok, outcome.data, outcome.error

    outcomes: list[ToolOutcome] = []
    async for item in stream_run(invoke_tool, subtasks,
                                 max_concurrency=1 if not parallel else max_concurrency,
                                 rename={"task.started": "tool.call",
                                         "task.completed": "tool.result",
                                         "task.skipped": "tool.result"}):
        if isinstance(item, list):  # 末项：编排结果（与 calls 同序）
            for sub, r in zip(subtasks, item):
                outcomes.append(ToolOutcome(name=sub.tool or sub.id, arguments=sub.arguments,
                                            ok=r.ok, data=r.data, error=r.error))
            break
        if item.type == "tool.call":
            yield ("event", "tool.call",
                   {"name": item.data.get("tool"), "arguments": item.data.get("arguments")})
        elif item.type == "tool.result":
            ok = item.data.get("ok")
            yield ("event", "tool.result",
                   {"name": item.data.get("tool"), "ok": bool(ok),
                    "summary": item.data.get("summary") if ok
                    else (item.data.get("reason") or item.data.get("summary"))})
    yield ("done", outcomes)


# --------------------------------------------------------------------------- clarify

def _clarify_answer(answer: Any) -> dict[str, Any]:
    """把回填的答案归一成 ``{value, label, text, values?}``（**标量也要能进**）。

    四种历史形状都要认，否则老客户端/老脚本会静默丢答案：
      · 标量（最老路径，用户选了一个值）      ⇒ ``{"value": 标量, "text": ""}``
      · ``{value,label,text}``（2026-11-02）  ⇒ 原样保留（`text` 是同一张卡里填的补充内容）
      · ``{value,label,text,values}``（字段卡）⇒ 额外带上 ``values``（多字段一次交齐）
      · 其它对象（例如只给了 ``{text: …}``）  ⇒ 尽量凑出 value/text，凑不出就当空答案

    为什么必须归一：这条 tool 消息是**模型唯一的输入**。2026-11-02 现场，用户选完人之后
    模型拿不到「选的是谁 / 要发什么」，只能再问一遍 —— 一次任务被拆成三轮往返。
    """
    if answer is None:
        return {"value": None, "text": ""}
    if isinstance(answer, dict):
        value = answer.get("value")
        text = answer.get("text")
        label = answer.get("label")
        values = answer.get("values")
        out: dict[str, Any] = {
            "value": value if value is not None else text,
            "label": label if label is not None else value,
            "text": str(text).strip() if text is not None else "",
        }
        if isinstance(values, dict) and values:
            # 字段卡：把每个字段原样交给模型（键就是 schema 里的 id），
            # 它才能一次拿到「动作=会议 / 时间=… / 参与人=…」这样的完整一组答案。
            out["values"] = {str(k): v for k, v in values.items()}
            if out["value"] is None:
                first = next((v for v in out["values"].values() if v not in (None, "", [])), None)
                out["value"] = first
        return out
    return {"value": answer, "text": ""}

async def clarify(state: dict) -> dict:
    """澄清轮：模型调用了内置控制工具 ⇒ 暂停等待用户决策，再带着答案继续。

    为什么必须是**独立节点**（不能塞进 tools 节点）
    -----------------------------------------------
    LangGraph ``interrupt()`` 的语义是：暂停时保存状态；**恢复时整个节点函数从头重跑**，
    并在当初 ``interrupt()`` 的位置返回用户的选择。若把中断塞进 tools 节点，恢复时同一轮里
    **已经执行过的其它工具会被再执行一遍**（有副作用的工具直接翻倍）—— 这正是
    `docs/50 §7` 的 **Q3 精确恢复**判据要防的事。
    所以这里只把内置控制调用交给本节点，且本节点**在做任何有副作用的动作之前就中断**，
    重跑成本恒为零。暂停态由 checkpointer 按 thread_id(=run_id) 落盘，恢复时取回。

    三条控制链（ask_user / request_form / request_confirm）共用 interrupt/resume/checkpoint
    底座，不新建状态机：仅按工具类型选择归一化函数与 spec 形状。request_form 的 spec 带
    ``kind="form"``、request_confirm 带 ``kind="confirm"``，供 facade 的 ``_frame_type``
    区分发哪一帧；ask_user 的 spec 维持历史形状（仅 ``question`` / ``suggested_options``），
    前端零改动。
    """
    calls = state.get("pending_calls") or []
    # 找出内置控制调用（三条链都是「命中即暂停」）。互斥取首个。
    ctrl_call = next((c for c in calls if _is_control_call(c.get("name"))), None)
    if ctrl_call is None:                     # 正常不会发生（路由保证），兜底直接放行
        return {"pending_calls": calls}

    name = ctrl_call.get("name")
    chain = _control_chain(name)
    args = ctrl_call.get("arguments")
    if chain == "form":
        spec = request_form_tool.build_form_request(args)
    elif chain == "confirm":
        spec = request_confirm_tool.build_confirm_request(args)
    else:
        spec = ask_user_tool.build_clarification(args)
    if spec is None:
        # 归一化失败（request_form 缺 form_code、request_confirm 标题与描述全空等）：
        # 不当作有效内置调用，剔除后放行、不暂停。避免把「无效控制调用」再喂回模型造成空转。
        return {"pending_calls": _drop_control_calls(calls)}

    # —— 中断点之前：不做任何副作用（不调模型、不调工具、不发事件）。——
    # 暂停事件由 facade 在「观察到暂停」后统一发出，避免恢复重跑时重复发事件。
    answer = interrupt(spec)                 # 首次执行：暂停于此；resume 后：返回用户的答案/回执/决策

    # —— 以下代码只在 resume 之后执行一次。——
    # answer 的回填形状与调用契约逐字对齐（tools.py#build_* 产出什么形状，这里就回填什么形状）：
    #   clarify → 标量或 {value,label,text}；form → 回执对象；confirm → {"decision": true|false}
    #
    # ⚠️ 归一化**只对 clarify 链**做。三条链共用 interrupted 的位置，但形状各不相同：
    # 早先无差别套 `_clarify_answer`，把 confirm 的 `{"decision": true}` 压成了
    # `{"value": null}` —— 决策被吃掉，模型看不见「用户点了确认」，写工具永不执行
    # （test_request_confirm 两条用例当场红）。这层必须按链别分工。
    if chain == "clarify":
        payload: Any = _clarify_answer(answer)
        hint = "信息已齐备，请**直接执行**用户最初的请求，不要再向用户重复确认同一件事。"
    elif chain == "confirm":
        payload = answer
        hint = "用户已做出决策（decision 为 true 表示确认执行）。请据此继续，不要重复发起同一个确认。"
    else:
        payload = answer
        hint = "表单已提交。请据此继续，不要重复发起同一张表单。"
    messages = list(state.get("messages") or [])   # assistant 消息已由 agent 节点并入
    messages.append({
        "role": "tool",
        "tool_call_id": ctrl_call.get("id") or "",
        "content": json.dumps({"ok": True, "data": {"answer": payload}, "next": hint},
                              ensure_ascii=False),
    })
    clarifications = list(state.get("clarifications") or [])
    if chain == "form":
        # 表单回执是对象（{form_code, submission_id, status, data, receipt}），同样可 JSON 序列化。
        clarifications.append({"form_code": spec.get("form_code"), "answer": answer})
    elif chain == "confirm":
        # 确认是二值决策：answer 形如 {"decision": true} / {"decision": false}（取消也可为 null，
        # 一律按「未确认」处理）。记下 title 便于事后追溯用户到底确认了什么。
        clarifications.append({"confirm": spec.get("title"), "answer": answer})
    else:
        clarifications.append({"question": spec.get("question"), "answer": payload})

    # —— 澄清轮「只澄清」的确定性闸（2026-11-02，模糊实体澄清口径）——
    # 模型有时会在同一轮里**既**问「是哪位同事」、**又**先把业务查询用猜的人跑掉。
    # 用户选完之后，那份错误结果已经躺在上下文里，答案就会「错得看起来很像对的」。
    # 提示词只是软约束，这里按链别区分：
    #   · ask_user（澄清）：本轮其余业务调用**整轮丢弃**，等用户选定后再重新调用；
    #   · request_form / request_confirm：保持原行为（这些轮的余下调用是有意的，例如
    #     表单提交后紧跟一条通知），不做改动以免回归。
    # ⚠️ 丢弃必须**补 tool 消息**：assistant 消息里的 tool_calls 若无对应 tool 回包，
    # 下一次请求会被严格实现直接判 400（"tool_call_id not found"）。
    leftovers = _drop_control_calls(calls)
    if chain == "clarify" and leftovers:
        tool_calls_log = list(state.get("tool_calls_log") or [])
        for c in leftovers:
            messages.append({
                "role": "tool",
                "tool_call_id": c.get("id") or "",
                "content": json.dumps({
                    "ok": False, "error": "SKIPPED_PENDING_CLARIFICATION",
                    "message": "本轮只向用户澄清，该调用未执行；请等用户选定后用确认后的标识重新调用",
                }, ensure_ascii=False),
            })
            tool_calls_log.append({
                "name": c.get("name"), "arguments": c.get("arguments"),
                "status": "SKIPPED", "reason": "本轮只澄清（ask_user 未答复）",
            })
        logger.info("run %s clarify: 本轮只澄清，丢弃 %d 个业务调用（%s）",
                    (state.get("req") or {}).get("run_id"),
                    len(leftovers), [c.get("name") for c in leftovers])
        return {"messages": messages, "pending_calls": [],
                "clarifications": clarifications,
                "tool_calls_log": tool_calls_log}

    # 其它控制链（表单/确认）：本轮若还夹带了其它（非内置控制）调用，交回 tools 执行 ——
    # 它们此前从未执行过，不会重复；反之直接回到 agent，让模型带着答案继续。
    return {"messages": messages, "pending_calls": leftovers,
            "clarifications": clarifications}


# --------------------------------------------------------------------------- finalize

async def finalize(state: dict) -> dict:
    """收尾：产出 message.completed + run.completed。"""
    content = "".join(state.get("content_parts") or [])
    tool_calls_log = list(state.get("tool_calls_log") or [])
    usage = dict(state.get("usage") or {})

    # —— 出口最后一道形态检查（2026-12-09 用户两次反馈「格式又乱了」）——
    # ① 正文是工具返回的原始 JSON 报文（真机 3785：整条回答以
    #    `"latitude": "30.634606", "longitude": …` 开头）⇒ 这既不是答案，也把
    #    内部字段直接摊给了用户。当成「没有正文」交给下面的兜底链路，
    #    让它要么补齐一轮、要么给一句可行动的说明。
    bad_payload = False
    if content and delivery.looks_like_json_dump(content):
        logger.warning("run 收口时正文是原始 JSON 报文（%d 字）⇒ 不当交付，转兜底",
                       len(content))
        content = ""
        # 记下来：这种情况**不要**退回「已完成的工具查询结果：· xxx 成功」清单
        # （那是另一个「把内部状态当答案」的老毛病），直接给一句可行动的说明。
        bad_payload = True
    # ② 整篇 0 换行却带着 `###` / `|---|` / `- ` 等结构标记（真机 3787：2298 字
    #    全挤成一行）⇒ 按标记把换行补回去。根因已在 strip_internal_jargon 修掉，
    #    这里兜住其它可能的压平路径。
    if content:
        _restored = restore_markdown_structure(content)
        if _restored != content:
            logger.warning("run 收口时正文 0 换行但有 Markdown 结构 ⇒ 已补回 %d 个换行",
                           _restored.count("\n") - content.count("\n"))
            content = _restored
        # ③ 表格缺表头（真机 3/3 次）：模型只写 `|---|` 分隔线就上数据行，
        #    GFM 不认 ⇒ 整块渲染成带竖线的纯文本。列名补不出来，降级成列表。
        _fixed = fix_headerless_tables(content)
        if _fixed != content:
            logger.warning("run 收口时表格缺表头 ⇒ 已降级为列表（%d 行）",
                           len(content.split("\n")) - len(_fixed.split("\n")) + 1)
            content = _fixed
        # ④ 跨轮重复块（2026-12-10 用户截图：同一段总结 + 10 条清单重复出现 3 次）。
        #    根因是补齐轮把整篇答案重写一遍、content_parts 逐轮累加。前端 onCompleted
        #    会用完成帧的 content 覆盖流式累积值，所以这里去重能真正修好界面。
        _dedup = drop_repeated_blocks(content)
        if _dedup != content:
            logger.warning("run 收口时正文有重复块 ⇒ 已去重（%d → %d 字）",
                           len(content), len(_dedup))
            content = _dedup
        # ⑤ 2026-12-10 用户三张线上截图暴露的三类确定性缺陷（提示词挡不住，只能出口清）：
        #    · 截断残句「…其余七类合计仅占。」（快速模式到点，散文残句从来没被处理过）；
        #    · 整张表都是「知识库暂未收录」⇒ 渲染成一张看起来有数据的表；
        #    · 「代表项目」列全列同值 ⇒ 同一示例被复制到所有行，是**假数据**。
        #    顺序：先修末尾残句，再删占位表，最后处理列（列处理要读完整表格）。
        for _fn, _what in (
                (trim_dangling_sentence, "截断残句"),
                # ⑩ 2026-12-11（上轮遗留）：截断点落在词中间（「…文旅局的分」）——
                #    悬空词表只认整词，单字一律放过。判据窄：必须带截断标注 + 「的/之」+ 单字。
                (trim_dangling_word, "截断半个词"),
                (drop_placeholder_table, "全占位表格"),
                (drop_constant_example_column, "举例列全列同值"),
                # ⑥ 2026-12-10 用户截图：多轮里答成上一轮的问题，开头写「两个问题的数据
                #    都已拿到，分别作答。」。源头已加【只回答本轮问题】硬规则，这里兜底删掉
                #    这类跨问题措辞，至少不让用户看到「两个问题」这种明显错误。
                (drop_multi_question_preamble, "跨问题措辞"),
                # ⑦ 2026-12-10 用户口径：「口径提示」统一改「提示」，并删掉内容为空的提示节
                #    （字段口径清洗会把整句删掉，留个空标题更难看）。
                (normalize_caliber_heading, "口径提示标题"),
                # ⑧ 2026-12-10 用户截图：正文表格换行丢失（`||---|---||`）⇒ 前端按行解析
                #    失败，整段当纯文本显示成一屏竖线。出口确定性还原成多行。
                #    ★ 放在最后：前面的清洗可能删行/改行，先还原再删会漏掉表格片段。
                (repair_flattened_tables, "压扁表格"),
                # ⑨ 2026-12-10 八组合矩阵实测：占比列出现 `7.8%→5.1%`（模型先写错值再改，
                #    两个值都留在单元格里）⇒ 只保留后者。放在压扁表格之后，
                #    保证拿到的是已还原成多行的表格。
                (drop_self_correction_arrows, "自我纠正箭头")):
            _out = _fn(content)
            if _out != content:
                logger.warning("run 收口时发现%s ⇒ 已清理（%d → %d 字）",
                               _what, len(content), len(_out))
                content = _out

    # ⑪ 2026-12-10 用户截图：连接器被关 + 联网检索不到 ⇒ 模型空手拒绝
    #    （「公开渠道未检索到…无法给出」+ 一堆口径科普 + 门户首页当来源），
    #    用户既拿不到数据，也不知道「原来关掉连接器就查不到」。
    #    提示词指引只能降低概率（实测仍有残留），这里做**确定性**补一句：
    #    只在「确实关了连接器 + 正文没有任何表格 + 含拒绝措辞 + 还没提连接器」时追加，
    #    不改写模型说的话，只补上它没说清的那句可操作建议。
    _disabled = set()
    if state.get("req"):
        _rq = _req(state)
        _disabled = {str(c).strip() for c in (getattr(_rq, "disabled_connectors", None) or [])
                     if str(c).strip()}
    if _disabled and content and not _has_data_table(content) \
            and _REFUSAL_RE.search(content) and "连接器" not in content:
        # 用 manifest 的**展示名**（「四川非遗（scfy）」），不写内部 key ——
        # 括号里的代号按前端同样口径去掉（user-client: dispName.replace(/[（(]scfy[)）]/ig,'')），
        # 用户看到的只有业务名。
        from aios_ai.tools.client import ToolClient as _TC
        _disp = []
        for _c in sorted(_disabled):
            _nm = _TC._MCP_SERVER_NAMES.get(_c, "").strip()
            _nm = re.sub(r"[（(]\s*" + re.escape(_c) + r"\s*[)）]", "", _nm,
                         flags=re.IGNORECASE).strip()
            _disp.append(_nm or _c)
        _names = "、".join(_disp)
        _hint = (f"\n\n> 本轮已关闭「{_names}」连接器，这类数据要靠它查询，"
                 f"公开渠道没有完整统计。打开连接器后重试即可查到。")
        content = content + _hint
        logger.warning("run 收口时连接器已关闭 %s 且正文无表格 ⇒ 已补充「打开连接器重试」提示",
                       sorted(_disabled))

    # 可观测性：一次工具都没调、却给出「正在查询」的承诺 —— 用户那边表现就是界面停住。
    # 兜底已在 agent 节点（_rescue_textual_calls），这里只负责在漏网时留下可查的日志，
    # 不去改写答案（改写会把模型真说的话换掉，比留个可疑句子更难排查）。
    if not tool_calls_log and _PROMISE_RE.search(content or ""):
        logger.warning("本轮零工具调用但回答像是「正在查询」的承诺（%r…）："
                       "用户会看到停在查询中，检查模型是否把工具调用写成了正文", content[:40])

    # 这两个兜底产出的是**状态说明**，不是交付正文。真机实测（2026-11-06）：模型把
    # 工具轮跑满后零正文，finalize 把「已完成的工具查询结果：· xxx」当成交付落库，
    # 且因补齐轮数没用尽，连「未完成」都不标注 —— 用户拿到一份工具清单却看到 SUCCEEDED。
    # 故用 fallback_only 记下来，收口判定时一律视为不达标并如实标注。
    fallback_only = False
    if not content and state.get("dropped_mid_text"):
        # 最后一轮模型仍带 tool_calls，本轮正文被判为「中间轮内容」剔掉了 ⇒ content_parts 空。
        # 宁可回退到被剔除的正文（已清过内部术语），也不要落「工具查询结果清单」——
        # 那是 2026-12-05 真机实测的退化：用户拿到一份 web_search 成功/失败清单 + 未完成标注，
        # 一个字的答案都没有。取最后一段（最接近收尾的那轮）。
        #
        # 但**不是每段都值得回退**（2026-12-08 真机）：模型连查 5 轮，每轮正文都是
        # 「我需要获取更全面的非遗项目类别分布」这类宣告，回退出来就是一句独白碎片
        # （真机落库正文 = 「特别是按十大类别的详细统计。」14 字），比不给更误导。
        # 故只回退「像答案」的段：够长、不是过程独白、不以悬空连词开头。
        rescued = [t for t in (state.get("dropped_mid_text") or []) if _rescuable(t)]
        if rescued:
            content = str(rescued[-1]).strip()
            logger.warning("零正文但有 %d 段可回退的中间轮正文 ⇒ 回退到最后一段（%d 字）",
                           len(rescued), len(content))
            for ch in content:
                _emit("message.delta", {"text": ch})
        elif state.get("dropped_mid_text"):
            logger.warning("零正文且被剔除的 %d 段全是过程独白/碎片 ⇒ 不回退，按未完成如实标注",
                           len(state.get("dropped_mid_text") or []))
    if not content and tool_calls_log and not bad_payload:
        # 工具轮数用尽仍未产出正文：汇总已获取的数据（保留信息量，但不许冒充成稿）
        fallback_only = True
        content = "已完成的工具查询结果：\n" + "\n".join(
            f"· {c.get('name')}：{'成功' if c.get('ok') else '失败'}" for c in tool_calls_log)
        for ch in content:
            _emit("message.delta", {"text": ch})
    elif not content:
        fallback_only = True
        # 既没正文也没工具调用 —— 模型这一轮返回了空内容（MiniMax 偶发）。
        # 此前会直接落一条空消息，前端只能显示「（本次未返回内容）」：用户既不知道发生了什么，
        # 也不知道下一步能做什么（2026-10-30 用户现场截图）。这里补一句**可行动**的说明，
        # 同时留下 warn 便于统计频率 —— 但不能把它包装成「已回答」，那才是伪装成功。
        logger.warning("模型本轮返回空内容（无 delta、无 tool_calls）：run 收口用兜底文案")
        content = ("我这轮没有生成内容（模型返回为空）。可以再问一次，"
                   "或把问题说得更具体一些（例如对象、时间范围、想要的结果形式）。")
        for ch in content:
            _emit("message.delta", {"text": ch})

    # ★ docs/126 §4 确定性图片兜底：显式要图 + 工具已给 image_url + 正文没写图片 ⇒ 补上。
    # 快速模式被墙钟截断时模型常常只写完名录就收口，此时不能因为正文「看起来完整」就丢图，
    # 用户的问题有相当一部分正是「给出图片」。图片与正文同帧下发，H5 的补图收口还能去重。
    try:
        _final_user_text = _req(state).text or ""
    except Exception:                       # noqa: BLE001 —— 状态缺 req 时不影响收口
        _final_user_text = ""
    # ★ 2026-12-09 真机：reasoner 把墙钟吃光，正文只剩「已取到以下相关图片：」一句，
    #   用户问的「有哪些」没人回答。工具已返回真实名录（area_name），据此如实补一句，
    #   不编数字、不补工具没给的条目。只在正文确实为空/仅剩引导语时生效。
    _composed = _compose_area_lead(content, _final_user_text,
                                   state.get("tool_area_names") or [])
    if _composed != content:
        content = _composed
        _emit("message.delta", {"text": content})
    # 贴图前先探活：连接器给的地址可能已失效（上游 OSS 对象被删），死链一律不贴。
    _img_urls = list(state.get("tool_image_urls") or [])
    _alive_urls: list[str] = []
    if _img_urls and _IMAGE_INTENT_RE.search(_final_user_text or ""):
        _alive_urls = await _alive_image_urls(_img_urls, 4)
        if not _alive_urls:
            logger.warning("run %s: 工具返回的 %d 个图片地址全部打不开（上游文件不存在），"
                           "不贴死链，改为如实说明", _req(state).run_id, len(_img_urls))
            content = content.replace("相关图片如下：", "").rstrip()
            _dead_note = "\n\n数据源返回的图片链接已失效（文件不存在），本轮无法展示图片。"
            content += _dead_note
            _emit("message.delta", {"text": _dead_note})
    content = _append_tool_images(
        content, _final_user_text, _alive_urls,
        emit=lambda text: _emit("message.delta", {"text": text}),
        items=state.get("tool_image_items") or [])
    # ★ 2026-12-10：模型**自己写进正文**的图片也要探活。
    #   上游 OSS 对象可能已被删（真机 33 个地址全 404），正文里贴出去就是一屏破图。
    #   只删真打不开的，能打开的（含刚刚补进去的）原样保留。
    _body_img_urls = list(dict.fromkeys(_MD_IMG_URL_RE.findall(content or "")))
    if _body_img_urls:
        _alive_body = set(await _alive_image_urls(_body_img_urls, limit=len(_body_img_urls)))
        if len(_alive_body) < len(_body_img_urls):
            _before = len(content)
            content = _drop_dead_md_images(content, _alive_body)
            logger.warning("run %s: 正文里 %d 张图的地址打不开，已删除（正文 %d→%d 字）",
                           _req(state).run_id, len(_body_img_urls) - len(_alive_body),
                           _before, len(content))

    # —— 完成判定收口（2026-11-06，docs/86）——
    # 补齐次数用尽仍未达标：绝不把半成品包装成「已完成」。
    # 也不得以「有阻塞」为由只丢一句说明就结束 —— 上面能写的正文照常保留，
    # 这里再精确列出未决项 / 原因 / 当前状态 / 下一步，用户拿到的是**如实但可执行**的收尾。
    try:
        user_text = _req(state).text
    except Exception:                       # noqa: BLE001 —— 状态缺 req 时不影响收口
        user_text = ""
    aggregated = bool((state.get("effective") or {}).get("aggregate"))
    is_delivery = delivery.is_delivery_request(user_text, aggregated)
    complete, why = delivery.assess_delivery(
        content, is_delivery, doc=delivery.is_document_request(user_text))
    if fallback_only:
        # 兜底文案再长也不是成稿：不能有「凑够 140 字就判绿」的漏网。
        complete, why = False, "模型本轮没有产出正文，上面只是工具结果/状态说明，不是交付"
    retries = int(state.get("delivery_retries") or 0)
    if not complete:
        # ★ 2026-12-09 用户口径：「回答结果如『本轮未完成』这种回答可以去掉」。
        #   原来这里会把一段【本轮未完成 · 如实说明】/ 未决项 / 当前状态 / 下一步
        #   直接拼在正文末尾 —— 那是**给运维看的内部状态**，用户看到的是一份
        #   「系统在跟我解释它没干完」的报告，比答案本身更碍眼。
        #   现在：正文保持模型实际给出的内容，不追加任何状态说明；
        #   「流程成功 ≠ 交付达标」这件事改由两个**不面向用户**的通道表达：
        #     · 日志 `run 收口时交付仍不完整（原因，补齐 N 轮）`
        #     · run.completed.delivery_complete = false（Java 侧据此可观测/告警）
        logger.warning("run 收口时交付仍不完整（%s，补齐 %d 轮），正文不追加状态说明",
                       why or state.get("delivery_reason") or "正文不完整", retries)

    _emit("message.completed", {
        "content": content,
        "citations": state.get("citations") or [],
        "tool_calls": tool_calls_log,
        "usage": usage,
        "effective_params": state.get("effective") or {},
    })
    # run.completed 的 status 由 Java 侧据帧置 SUCCEEDED（表示链路正常收口），
    # 这里另挂一个 delivery_complete：让「流程成功但交付未达标」可观测、不伪装成功。
    _emit("run.completed", {"status": "SUCCEEDED", "usage": usage,
                            "delivery_complete": bool(complete)})
    return {}


# --------------------------------------------------------------------------- routing

def route_after_prepare(state: dict) -> str:
    """prepare 之后：致命错误直接结束，否则进入决策轮。"""
    return "end" if state.get("fatal") else "agent"


def route_after_agent(state: dict) -> str:
    """agent 之后：控制调用 ⇒ clarify；有工具调用 ⇒ tools；**交付未达标 ⇒ 回 agent 补齐**；否则 finalize。

    三条内置控制链（ask_user / request_form / request_confirm）都走 ``clarify`` 节点。
    分支必须同时看开关：关闭时模型本不该拿到这些工具，但若它（或因缓存/伪造）仍返回了同名调用，
    绝不能进 ``clarify`` —— 那里会 ``interrupt()``，而关闭态没有 checkpointer，会直接抛错。
    开关必须是唯一权威。

    2026-11-06 补的第三条是「完成判定」：旧版只看有没有 tool_calls，
    导致「我先…再…」这类只说计划的导语被当成最终答案收尾（详见 graph/delivery.py）。
    ``delivery_pending`` 由 agent 节点在**零工具调用且未达标**时置位，且自带重试上限。
    """
    calls = state.get("pending_calls") or []
    if _hitl_enabled() and any(_is_control_call(c.get("name")) for c in calls):
        return "clarify"
    if calls and state.get("allow_tools"):
        return "tools"
    if state.get("delivery_pending"):
        return "agent"
    return "finalize"


def route_after_clarify(state: dict) -> str:
    """澄清之后：本轮若还夹带其它工具调用 → 去执行；否则带着答案回到 agent 继续跑。"""
    return "tools" if state.get("pending_calls") else "agent"
