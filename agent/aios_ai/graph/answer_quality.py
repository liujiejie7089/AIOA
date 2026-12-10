# -*- coding: utf-8 -*-
"""回答出口的确定性质量校验与保守修正（2026-12-08）。

为什么需要：提示词已经写明「占比必须与分母同句写明」「数据问题先定口径、标来源」，
但真机第 1 轮仍出现「占比45.9%」这类没有分母的百分比。提示词是软约束，
这里在交付前做一次**确定性**检查与修正，不额外调用模型（避免把延迟翻倍）。

纪律：
  1. 只做**保守修正**：删掉没有分母的百分比、追加诚实的「未披露口径/来源」说明；
     绝不编造分母、来源或数字。
  2. 只针对「分布 / 类别 / 数量结构」类问句；普通问答不做这些检查。
  3. 校验结果写进 effective_params，便于真机复查（不能只看代码改了）。
"""
from __future__ import annotations

import re
from typing import Any

# 百分数本身，以及「占比 X% / 合计占 X% / 占总数 X%」这类完整短语。
_PCT_RE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s*%")
_PCT_PHRASE_RE = re.compile(
    r"(?:占比|合计占|占总数(?:的)?|占)\s*(?:总数(?:的)?)?\s*\d+(?:\.\d+)?\s*%"
)
# 分母判据：必须本分句里出现这些明确措辞，标题/上一行的总数不算。
# ★ 2026-12-10 真机（flash 深度模式）：正文写「占全省 532 家的 68.0%（合并前分别为
#   67.3% 与 0.8%）」，分母就在同一分句里，但旧判据只认「共 N 家 / 总数 N / 已归类」，
#   认不出「占……532 家」这种最常见的写法 ⇒ 把**有分母的百分比**当无分母删掉，
#   用户看到的是「占全省 532 家的 」这种断句。分母写法必须按中文习惯放宽：
#     · 占全省 532 家的 68.0%      · 占 532 家的 68.0%
#     · 合计 492 家，占 …          · 以上 5 个市州合计 116 家
#   仍**不接受**「占比 45.9%」「占 6.0%」这种没有基数单位的写法（那才是要删的形态），
#   所以新增的「占…N 单位」必须真的带量词，且 N 后不能紧跟百分号。
# ★ 2026-12-10 二次真机：分母写成「合计 **362 家**（占比 68.0%）」—— 粗体星号夹在
#   数字与量词之间，`\s*\d+` 匹配不到 `**362`，于是又被当成无分母删掉，留下「家（）」。
#   数字两侧必须容忍 markdown 强调符（* / _），否则「加粗的总数」等于没写分母。
_EM = r"[\s*_]{0,4}"
_DENOM_RE = re.compile(
    r"分母|占比分母|已归类"
    r"|总数(?:为|共)?" + _EM + r"\d+"
    r"|(?:共|合计|共计|总计|计)" + _EM + r"\d+" + _EM + r"(?:项|条|个|人|家|件)"
    r"|占[^，,。；;！？!?\n|]{0,10}?" + _EM + r"\d+" + _EM + r"(?:项|条|个|人|家|件)"
)
# 分句粒度与 answer_sanitize 保持一致（表格竖线也算边界）。
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[，,。；;！？!?\n|])")

# 只认「分布 / 类别 / 结构 / 占比 / 统计」这类口径型问句。
# **不能**收「多少 / 几个」：那是通用疑问词，「我还有多少额度」会被误判成数据分析题，
# 出口会硬塞一条与本问题无关的口径说明（2026-12-08 test_graph_tool_round 实测）。
_DATA_Q_RE = re.compile(r"分布|类别|数量结构|占比|统计|排名|总量|品类|门类|构成|结构")
_PERSONAL_RE = re.compile(r"我的|我们|额度|余额|待办|审批|权限|工资|考勤|打卡|通讯录|联系人")
_PLACEHOLDER_RE = re.compile(r"TODO|TBD|待补充|（略）|\(略\)|暂略")
# 来源标注的宽松判据：除了「来源」二字，业务里常见的来源列/机构名也算已披露，
# 否则「四川省非遗数据库」这种真实来源会被误判成没写来源，硬塞一条无关说明。
_SOURCE_HINT_RE = re.compile(
    r"来源|数据库|官网|公报|白皮书|年鉴|统计表|数据表|名录库|L[1-4]\s*[（(]|https?://|]\(http"
)

_CALIBER_NOTE = "说明：本回答未完整披露统计口径，相关数字仅供局部参考，不能据此作整体判断。"
_SOURCE_NOTE = "说明：本回答的数字未标注来源，仅供参考。"

# 「已披露口径」的判据不能只认「口径」两个字。
# 2026-12-10 真机（快速模式，10 类分布）：正文写的是
#     「以上均按国家级项目数统计；同一项目有多个保护单位时，因数据库为多条记录，可能分别计数」
# —— 口径讲得比「口径」二字更清楚，却因为不含字面「口径」被判 missing_caliber，
# 收口硬追加一句「未完整披露统计口径」，等于告诉用户「你没说」而他明明说了。
# 故把「按…统计 / 以…为准 / 统计范围 / 分母 / 仅统计 / 不含」这类真实表述一并认。
_CALIBER_HINT_RE = re.compile(
    r"口径|按[^。！？\n]{0,14}统计|以[^。！？\n]{0,12}为准|统计范围|分母|仅统计|不含|未含|计入")


def is_data_question(text: str | None) -> bool:
    if not text or _PERSONAL_RE.search(str(text)):
        return False
    return bool(_DATA_Q_RE.search(str(text)))


def audit(content: str, *, data_question: bool) -> dict[str, Any]:
    """返回违规项；无违规时 violations 为空列表。"""
    violations: list[dict[str, str]] = []
    if not content:
        return {"violations": violations, "data_question": bool(data_question)}
    # 表格里分母常写在表头（「占比（分母=207项）」），数值在数据行；
    # 分句按竖线切开后数据行看不到表头，故表格行只要全篇有分母就不误判。
    table_has_denominator = bool(_DENOM_RE.search(content))
    for clause in _CLAUSE_SPLIT_RE.split(content):
        if not data_question:
            break
        if _PCT_RE.search(clause) and not _DENOM_RE.search(clause) \
                and not ("|" in clause and table_has_denominator):
            violations.append({"kind": "pct_without_denominator", "clause": clause.strip()[:120]})
    if data_question and re.search(r"\d", content):
        if not _CALIBER_HINT_RE.search(content):
            violations.append({"kind": "missing_caliber", "clause": ""})
        if not _SOURCE_HINT_RE.search(content):
            violations.append({"kind": "missing_source", "clause": ""})
    for m in _PLACEHOLDER_RE.finditer(content):
        violations.append({"kind": "placeholder", "clause": m.group(0)})
    return {"violations": violations, "data_question": bool(data_question)}


def repair_clause(clause: str) -> str:
    """分句级保守修正：删掉本分句里没有分母的百分比，其余原样返回。"""
    if not clause or not _PCT_RE.search(clause) or _DENOM_RE.search(clause):
        return clause
    # 括号整体只为装百分比服务的（里面含 %），删数就一起删括号 —— 否则会留下
    # 「（合计 ）」「（合并前分别为 与 ）」这类残骸。2026-12-10 真机连踩两次：
    # 先漏「（占比 ）」，补词表后又漏「（合计 ）」—— 猜残骸措辞永远补不全，
    # 改成「括号里含 % 就整块删」才是确定性判据。
    out = re.sub(r"[（(][^（()）]{0,40}?%[^（()）]{0,20}?[)）]", "", clause)
    out = _PCT_PHRASE_RE.sub("", out)
    out = _PCT_RE.sub("", out)
    # 兜底：删完百分比仍可能剩空壳括号（例如括号在分句边界被切开）。
    out = re.sub(r"[（(]\s*[)）]", "", out)
    out = re.sub(r"[（(]\s*[，,、；;]\s*[)）]", "", out)
    out = re.sub(r"[，,、；;]{2,}", "，", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


class LiveQualitySieve:
    """正文流式质量筛：按完整分句收口后再判断分母，避免逐片漏判。

    与 answer_sanitize.LiveTextSieve 串联使用（在其之后），只做百分比这一条确定性修正；
    口径/来源说明是整篇级判据，只在收口时由 :func:`enforce` 追加。
    """

    # 刻意不含竖线/换行：表格里分母写在表头、百分比写在数据行，
    # 按行切会把两者拆开误删。整张表留到句号收口再判定。
    _BOUNDARY = "，,、；;。！？!?"

    def __init__(self, enabled: bool = True) -> None:
        self._buf = ""
        self.enabled = bool(enabled)

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self._buf += piece
        cut = 0
        for i in range(len(self._buf) - 1, -1, -1):
            if self._buf[i] in self._BOUNDARY:
                cut = i + 1
                break
        if cut <= 0:
            return ""
        seg, self._buf = self._buf[:cut], self._buf[cut:]
        return repair_clause(seg) if self.enabled else seg

    def finish(self) -> str:
        seg, self._buf = self._buf, ""
        if not seg:
            return ""
        return repair_clause(seg) if self.enabled else seg


def repair(content: str, report: dict[str, Any]) -> tuple[str, list[str]]:
    """保守修正；返回（新正文, 已执行的修正列表）。不做任何数字/来源补写。"""
    if not content or not report.get("violations"):
        return content, []
    out = content
    applied: list[str] = []
    for v in report["violations"]:
        if v["kind"] != "pct_without_denominator":
            continue
        clause = v.get("clause") or ""
        if not clause or clause not in out:
            continue
        # 整句里有多个百分比时一起处理；只删百分比短语，保留项目名与数量。
        # ★ 2026-12-10：这里原来自己写了一遍删除逻辑，**没有**同步 repair_clause 的
        #   「删完清空壳括号」步骤，于是流式路径干净、收口路径留下「合计 362 家（）」。
        #   两条路径必须共用同一实现，否则修一处漏一处（真机已两次踩到）。
        repaired = repair_clause(clause)
        repaired = re.sub(r"[ \t]{2,}", " ", repaired)
        if repaired.strip():
            out = out.replace(clause, repaired)
            applied.append("pct_without_denominator")
    kinds = {v["kind"] for v in report["violations"]}
    # ★ 2026-12-10 用户截图（工坊分布）：正文末尾被硬追加
    #   「说明：本回答的数字未标注来源，仅供参考。」—— 这是**我们自己的代码**加的
    #   （_SOURCE_NOTE / _CALIBER_NOTE），不是模型写的。用户 2026-12-09 就明确要求
    #   「『本轮未完成』这类回答可以去掉」，这条一直漏网：它把内部质检结果当成了
    #   给用户看的内容，用户看到的是「系统在跟我解释它没干好」，比答案本身更碍眼。
    #   现在**不再改正文**，只在 report.applied 里记账（供日志与 run.completed 可观测）。
    #   「口径/来源没说清」的正确处理是让模型在正文里说清，不是出口补一句免责声明。
    if "missing_caliber" in kinds:
        applied.append("missing_caliber")
    if "missing_source" in kinds:
        applied.append("missing_source")
    return out.strip(), applied


def enforce(content: str, *, data_question: bool) -> tuple[str, dict[str, Any]]:
    """一次校验 + 保守修正；返回值可直接用于交付与观测。"""
    report = audit(content, data_question=data_question)
    fixed, applied = repair(content, report)
    report["applied"] = applied
    report["changed"] = fixed != content
    return fixed, report
