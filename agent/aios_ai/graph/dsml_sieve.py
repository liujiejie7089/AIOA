"""DSML 工具调用标记筛（2026-11-28，两轮用户截图实证后重写）。

现象：豆包 Seed / DeepSeek 等模型把工具调用写成 DSML 标记，可能塞进
**reasoning_content**（思维链）或**正文 content**，且语法变体极多：

  ① 规范紧凑（单半角竖线）：
     <|DSML|> <|calls|> <|invoke| name="web_search"> <|/invoke|> <|/DSML|>
  ② 注入空格（半角竖线两侧带空格，DSML 为命名空间前缀）：
     <| DSML | | calls>
     <| DSML | | parameter name="query" string="true">2026年 四川省 ...</| DSML | | parameter>
     </| DSML | | invoke>
  ③ 全角双竖线（2026-11-28 第二轮截图 + 真机 SSE 原文实证）：
     <｜｜DSML｜｜ calls>
     <｜｜DSML｜｜ invoke name="web_fetch">
     <｜｜DSML｜｜ parameter name="count" string="false">10</｜｜DSML｜｜ parameter>
     </｜｜DSML｜｜ invoke>
     </｜｜DSML｜｜ calls>

第 ③ 种整轮正文就是一段完整 DSML 块、没有任何自然语言，原样透传 ⇒ 用户
「回答」里全是 `<｜｜DSML｜｜ ...>` 乱码（用户反馈「数据返回格式问题」）。

为什么用**函数式判据**而不是继续堆正则拼接：
  竖线可能 1~2 个、半角/全角混用、两侧带空格；斜杠可能在 `<` 后或竖线后；
  `DSML` 后面才跟真正的标签名（calls/invoke/parameter）与任意属性。
  穷举组合会写出又长又漏的正则。改为：粗匹配 `<...>` 片段 → 回调判定
  「以竖线开头 + 含 DSML 词汇 + 含竖线」→ 命中才删。正常 HTML（`<div>`）、
  比较符 `a < b`、代码块一律保留。

安全边界：**只删 DSML 词汇表的标记**，不碰正常 Markdown / HTML / 比较符 / 全角竖线。
「只删标记、不吞标记间正文」是上一轮踩坑后的定论：旧「进块整段吞掉」状态机
实测会把 `<|DSML|>` 之后的正常推理文字一起吞掉（模型常吐游离 token、无闭合块）。
正文通道的「整段纯 DSML」由 nodes.py 的调用文本抑制（suppress）负责，不在本模块。
"""
from __future__ import annotations

import re

# 粗匹配：任意 `<` 到 `>` 的片段（不含嵌套尖括号），最多 400 字符。
# 用回调再判是不是 DSML 标记，避免为每种变体手写正则。
_CAND_RE = re.compile(r"<[^<>]{0,400}>", re.S)
# 内部必须以「可选斜杠 + 竖线」开头（半角 | 或全角 ｜，两侧可空白）。
# 这条把 `<div>` / `<b>` / `a < b > c` 等正常内容挡在外面。
_BAR_START_RE = re.compile(r"^\s*/?\s*[|｜]", re.S)
# 必须含 DSML 词汇表之一（DSML 命名空间 或 真正的标签名）。
_DSML_WORD_RE = re.compile(r"DSML|calls|invoke|parameter", re.I)
# 半截 token 判定（流式收尾用）：`<` 后紧跟可选斜杠再竖线。
_HALF_TOKEN_RE = re.compile(r"^<\s*/?\s*[|｜]", re.S)


def _drop_if_dsml(m: re.Match) -> str:
    """回调：确认是 DSML 标记才删，否则原样返回。"""
    tok = m.group(0)
    inner = tok[1:-1]
    if not _BAR_START_RE.match(inner):       # 不以竖线开头 → 正常 HTML / 比较符
        return tok
    if not re.search(r"[|｜]", inner):        # 内部无竖线 → 不是 DSML 标记
        return tok
    if not _DSML_WORD_RE.search(inner):       # 不含 DSML 词汇 → 不是工具调用标记
        return tok
    return ""


def _sub_dsml(text: str) -> str:
    if not text:
        return text
    return _CAND_RE.sub(_drop_if_dsml, text)


def strip_dsml(text: str) -> str:
    """整段删除所有 DSML 词汇表标记（三种形态同收），其余文字原样保留。

    与 DsmlThinkSieve 同口径：只删标记、不吞正文，避免误删用户要看的内容。
    额外清掉末尾「以竖线开头但没有 >」的半截 DSML 标记 —— 上游流被截断或
    模型只吐了半截调用时会留下这种残留；仅当这段里含 DSML 词汇才删，
    正常 `a < b` / 比较符 / 代码块原样保留。
    """
    out = _sub_dsml(text)
    tail = re.search(r"<\s*/?\s*[|｜][^<>]{0,400}$", out, re.S)
    if tail and _DSML_WORD_RE.search(tail.group(0)):
        out = out[:tail.start()]
    return out


# 保留旧名，兼容外部若直接 import 了 _TOKEN_RE（当前代码库未用，留作兼容）。
_TOKEN_RE = _CAND_RE


class DsmlThinkSieve:
    """流式 DSML 筛：逐片喂入文本，返回**可展示**的片段。

    逐 token 删除 DSML 标记，其余文字（含参数值、`a < b`、代码块）原样透传。
    结尾若是「以 `<` 开头、未出现 `>`」的半截片段就扣住等下一片，避免拆字输出；
    `finish()` 时半截 DSML 标记丢弃、普通文本（如 `a < b`）放行。
    """

    _PREFIX_MAX = 420          # 略大于 _CAND_RE 的 400 上限

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self._buf += piece
        cleaned = _sub_dsml(self._buf)
        # 末尾可能是被切断的 token（`<｜｜DS` 之类），扣住等下一片。
        last_lt = cleaned.rfind("<")
        if last_lt >= 0:
            tail = cleaned[last_lt:]
            if (tail.startswith("<") and ">" not in tail
                    and len(tail) <= self._PREFIX_MAX):
                self._buf = tail
                return cleaned[:last_lt]
        self._buf = ""
        return cleaned

    def finish(self) -> str:
        """流结束：半截 DSML 标记丢弃；普通文本按标记清理后放出。"""
        buf = self._buf
        self._buf = ""
        if not buf:
            return ""
        if _HALF_TOKEN_RE.match(buf):     # `</｜｜DS` 这类未闭合标记
            return ""
        return _sub_dsml(buf)
