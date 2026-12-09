"""用户可见正文的「内部术语」确定性清洗（2026-12-03）。

背景：用户截图反馈回答里出现 `mcp__scfy__project_type_data`、`level="country"`、
`kb_table_query`、「所有数值均为接口直接返回」等。这些不是工具结果里的字段
（`client._sanitize_mcp_payload` 已挡），而是**模型主动复述工具 schema 里的工具名、
参数名和过程话术** —— 提示词软约束挡不住，必须在回答出口做确定性清洗。

设计原则（保守，别误伤业务内容）：
  1. 只删「内部术语」：工具名（mcp__*__* / heritage_query / kb_table_query）、
     内部参数字面量（level="country" 这类 key="code"）、过程说明句。
  2. 业务数字、项目名称、传承人、来源中文名（「四川非遗数据库」）一律保留。
  3. 句子级：含内部工具名的「过程说明句」整句删（如「调用…接口…获取权威统计」）；
     若句子同时含业务数据，则只做词级删除、保留数字。
"""
from __future__ import annotations

import re

# 内部工具名：MCP 双下划线命名 + 内置编排工具名
_TOOL_NAME_RE = re.compile(
    r"(?:mcp__[A-Za-z0-9]+__[A-Za-z0-9_]+|heritage_workshop_query|heritage_query|"
    r"kb_table_query|web_image_search|project_count_by_area|project_batch_data|"
    r"inheritor_count_by_area)"
)

# 内部参数字面量：level="country" / area='成都市' / `batch="1"` / level=country
# 最后一支（**不带引号**的裸值）是 2026-12-08 真机补的：模型写了
# 「国家级非遗项目（level=country）」—— 带引号的规则一条都匹配不上，参数直接漏给用户。
_PARAM_LITERAL_RE = re.compile(
    r"(?:[`'\"]?)(?P<key>level|area|batch|code|source|tool|type)\s*=\s*"
    r"(?:(?P<q>['\"])(?P<val>[^'\"]{1,40})(?P=q)"
    r"|(?P<bare>[A-Za-z0-9_\u4e00-\u9fa5]{1,20}))(?:[`'\"]?)"
)

# 数据字段名（2026-12-08 真机）：模型把接口返回结构直接抄进正文 ——
# 「以上分类基于数据库返回的 `countAndCategory/pieChartList` 字段」。
# 用户看到的是内部 schema，既看不懂也验证不了。
#
# 只认**英文标识符**形态，不碰正常英文：驼峰要求「小写起头 + 至少两个词峰」
# （countAndCategory / pieChartList / hasMore），下划线要求至少一段
# （project_name / project_base_id）。iPhone、macOS、eBay 这类
# 「单小写字母 + 大写」不匹配；JavaScript 这类大写起头也不匹配。
_FIELD_NAME_RE = re.compile(
    r"`[A-Za-z_][A-Za-z0-9_]*(?:\s*/\s*[A-Za-z_][A-Za-z0-9_]*)?`"
    r"|\b[a-z]{2,}(?:[A-Z][a-z]{2,}){1,}\b"
    r"|\b[a-z]{2,}(?:_[a-z0-9]{2,}){1,}\b"
)

# 整句删除的「过程说明」模式（句首/独立分句）
_PROC_SENTENCE_RE = re.compile(
    r"[^。；\n]*"
    r"(?:调用|使用|通过|依据).{0,40}?(?:接口|工具|数据源|mcp__|kb_|"
    r"heritage_workshop_query|heritage_query)"
    r"[^。；\n]*[。；]?"
    r"|[^。；\n]*(?:接口直接返回|数据皆为接口|均为接口返回|未作任何估算|未作任何推演)"
    r"[^。；\n]*[。；]?"
    r"|[^。；\n]*(?:可立即分页调取|尝试匹配知识库|调取|调接口)"
    r"[^。；\n]*[。；]?"
)

# ---------------------------------------------------------------------------
# 接口类「过程话术」（2026-12-06 用户第三次截图）
# ---------------------------------------------------------------------------
# 现象：回答里出现「本轮接口仅返回了31条完整的传承人记录，不是不回答您需要的省级
# 98条全量数据」「接口查询信息」「并非我推算，而是真实的接口返回」。
#
# 为什么旧实现一条都没拦住：`strip_internal_jargon` 的**入口守卫**只认
#   ①工具名（mcp__*）②参数字面量（level="country"）③两个固定短语「接口直接返回」
#   「数据皆为接口」。
# 上面这些是**普通中文表述**，三个条件一个都不命中 ⇒ 原样放行（=漏网的真因）。
#
# 判据改为「出现接口类词汇就进入清洗」，并按**分句**删除：含接口类词汇的那个分句
# 整段丢掉，同句其它分句里的业务内容（数字、项目名、传承人姓名）不受影响。
#
# 刻意**不含**「上游」「后端」「链路」这类通用词：它们会出现在正常业务正文里
# （岷江上游、请假链路改造、后端表单提交），一旦按分句删就会把答案切碎
# —— `test_delivery_completion` 实测被误伤，故只收「只在讲取数口径时才出现」的词。
_API_WORD_RE = re.compile(
    r"接口|数据源|上游服务|MCP|mcp__|API(?![A-Za-z])|"
    r"工具调用|调用工具|工具返回|schema|Schema",
    re.I)

# 「数据来源：」这种口径前缀（**只删前缀，不删句子**）。
# 2026-12-06 现场：`| **合计** | **94 个** | 数据来源：该数据覆盖泸州市全域…`，
# 它和业务数字同处一个表格单元格/分句，若按 `_API_WORD_RE` 走「整分句删除」，
# 94 会跟着消失。所以单独用这条前缀正则处理，且必须在入口守卫**之前**跑
# （否则文本去掉前缀后不再含任何术语，守卫会直接原样返回）。
_DATA_SRC_PREFIX_RE = re.compile(r"数据来源\s*[:：]\s*")

# 检索词回显（2026-12-09 真机）：正文出现
#   「检索词为：“四川省 国家级非物质文化遗产 代表性传承人 名单 2026”」
#   「检索关键词为：…」
# 那是 agent 拼给搜索引擎的查询串，属于系统内部动作，不是给用户的内容
# （用户此前已明确「不得展示检索词」，见 sources 事件的口径）。
# 只认「检索/搜索/查询 + 关键词/关键字/词」这种明确的回显措辞，
# 不收光秃秃的「关键词」—— 用户自己要的「关键词提取」类回答不能被误删。
_SEARCH_TERM_RE = re.compile(
    r"(?:检索|搜索|查询)(?:关键词|关键字|词|式)\s*(?:为|是|包括)?\s*[:：]")


def _drop_bare_source_sentences(text: str) -> str:
    """整句删掉「数据来源：…」引导、且**不含任何数字**的纯口径说明。

    2026-12-06 现场：模型在表格后补一句「数据来源：四川省非遗传承人分市州统计。」，
    只删前缀会剩一个「四川省非遗传承人分市州统计。」—— 是个残缺表头，读着像排版坏了。
    判据用「有没有数字」：带数字的来源说明往往含结论（「…共 94 人」「2026 年最新」），
    只删前缀即可；一个数字都没有的，纯属口径话术，整句删掉。
    """
    if "数据来源" not in text:
        return text
    out: list[str] = []
    for part in re.split(r"(?<=[。；\n])", text):
        if "数据来源" in part and not re.search(r"\d", part):
            # ★ 删句子但**留下它占的行**（2026-12-09）：整段 continue 会把它携带的
            #   换行一起删掉，表格/标题之间的空行因此消失，整篇被压成一行。
            out.append("\n" * part.count("\n"))
            continue
        out.append(part)
    return "".join(out)

# 「只拿到一部分 / 不是推算」的自我辩解句：**不含「接口」也要删**。
# 这类句子对用户没有任何信息量，只在暴露内部取数口径。
# 刻意**不收「无法」**：「凉山州暂无数据，无法获取该市州的传承人信息」是**如实回答**，
# 删了等于把「空集」抹成「没提」，与本仓「空集不等于没有」纪律直接冲突。
_PARTIAL_TALK_RE = re.compile(
    r"(?:仅|只|才|只能|最多)[^，。；\n]{0,8}?(?:返回|给到|拿到|列出|查到|覆盖|展示|呈现)"
    r"|(?:并非|不是|而非|没有|未经)[^，。；\n]{0,8}?(?:推算|估算|猜测|编造|虚构|联想|杜撰)"
    r"|(?:推算|估算|猜测|编造|虚构)[^，。；\n]{0,6}?(?:而非|不是实际|得来)")

# 「我需要先查一下 / 让我先查询 / 我将分页获取」—— 过程独白。
# 真机（2026-12-06 非遗租户）回答正文里整段都是这种话，用户要的是答案不是操作日志。
# 只在**分句开头**匹配（^），避免把「需要查询记录的项目」这类正常句子误删。
_MONOLOGUE_RE = re.compile(
    r"^\s*(?:现在|接下来|然后|那么|好的?|嗯)?[，,、]?\s*"
    r"(?:我(?:需要|先|将|会|来|去)|让我|下面我)"
    r"[^。；\n]{0,60}?(?:查询|查一下|查查|获取|检索|调取|拉取|调用|看看|列出|确认|分页|核对)"
    r"|^\s*(?:我(?:将|会)|接下来我)[^。；\n]{0,40}?(?:分页|分批|逐个|逐市州)")

_CLAUSE_SPLIT_RE = re.compile(r"(?<=[，,。；;！？!?\n])")

# 单层括号（不嵌套）：括号里的注记要么整体保留，要么整体删除
_PAREN_RE = re.compile(r"[（(][^（()）]{0,240}[)）]")


def _strip_jargon_parens(text: str) -> str:
    """括号内含接口话术时**整个括号**删掉。

    为什么必须在分句之前做：分句是按 `，。；` 切的，括号常常横跨两个分句 ——
    「泸州市共有 94 名传承人（数据来源：四川非遗管理平台接口，2026年最新纳统数据）。」
    按逗号切开后，前半句「…（数据来源：…接口，」含「接口」被整句删掉，
    **连业务结论「泸州市共有 94 名传承人」也一起没了**（2026-12-06 实测）。
    先把括号整体处理掉，再分句，业务句就能完整留下。
    """
    if not text or ("（" not in text and "(" not in text):
        return text

    def _repl(m: re.Match) -> str:
        inner = m.group(0)
        if (_API_WORD_RE.search(inner) or _PARTIAL_TALK_RE.search(inner)
                or _MONOLOGUE_RE.search(inner)):
            return ""
        return inner

    return _PAREN_RE.sub(_repl, text)


def _has_internal_term(seg: str) -> bool:
    return bool(_TOOL_NAME_RE.search(seg) or _PARAM_LITERAL_RE.search(seg)
                or _FIELD_NAME_RE.search(seg))


# 过程话术被删掉后常留下孤零零的连接词（「首先。」「然后，」），留着比删掉更像 bug
_ORPHAN_CONNECTIVE_RE = re.compile(
    r"^\s*(?:首先|其次|然后|接下来|另外|此外|最后|总之|好的|嗯|那么|所以|现在)"
    r"[，,、。；;]?\s*$")

# 「包括姓名和所属项目」这类**从句跟随主句**的补充说明：主句是过程话术时，
# 它也只是在描述「我要查什么」，一并丢掉才不会留半句。
_CONTINUATION_RE = re.compile(r"^\s*(?:包括|包含|即|其中|也就是|比如|例如|主要|以及)")


def _drop_jargon_clauses(text: str) -> str:
    """按分句删除含「接口类词汇」或「只返回了一部分」辩解的分句。

    按 `，。；！？换行` 切分（保留分隔符），命中者整分句丢弃。
    这样「四川省国家级项目153项，本轮接口仅返回31条」只丢后半句，前半句的
    业务事实完整保留 —— 比整句删除更不容易误伤数字。

    另外两条**跟随规则**（2026-12-06 真机残留）：
      · 孤零零的连接词（「首先。」）—— 过程话术删完剩下的骨架；
      · 紧跟被删句之后的补充说明（「我需要查询…，包括姓名和所属项目。」）。
    """
    if not text:
        return text
    out: list[str] = []
    prev_dropped = False
    for seg in _CLAUSE_SPLIT_RE.split(text):
        if not seg:
            continue
        drop = bool(_API_WORD_RE.search(seg) or _PARTIAL_TALK_RE.search(seg)
                    or _MONOLOGUE_RE.search(seg) or _ORPHAN_CONNECTIVE_RE.match(seg)
                    or _FIELD_NAME_RE.search(seg) or _SEARCH_TERM_RE.search(seg))
        if not drop and prev_dropped and _CONTINUATION_RE.match(seg):
            drop = True
        if drop:
            prev_dropped = True
            continue
        prev_dropped = False
        out.append(seg)
    return "".join(out)


# 内部规则/机制名（2026-12-05 真机）：模型把**系统提示词里的规则名**直接写给用户 ——
# 「根据规则【联网检索已达上限】，本轮已用尽3轮搜索配额」「当前属于分支 C（证据不足）」。
# 用户看到的是一屏自己看不懂的内部机制名。提示词软约束挡不住（同一轮加了「不许复述」，
# 模型照写），必须在出口确定性清掉。
_INTERNAL_RULE_RE = re.compile(
    r"【\s*(?:联网检索已达上限|联网检索|证据分级与回答分支|工具调用通道|调用轮不写过程说明)"
    r"[^】]{0,24}】"
    r"|分支\s*[ABCD]\s*(?:[（(][^）)]{0,24}[）)])?"
    r"|联网检索已达到上限（?\s*\d+\s*轮?\s*）?"
    r"|根据(?:系统)?规则[，,]?"
    r"|\bMAX_SEARCH_ROUNDS\b|\bMAX_TOOL_ROUNDS\b|\bsearch\.eval\b|\brelevance\.verdict\b"
    r"|\bsite:[A-Za-z0-9._-]+"
    # 证据分级标签 L1–L4：2026-12-07 曾**刻意保留**（当时的判断是「等级是用户可见的
    # 业务信息」），提示词也要求「每条事实都标出等级」。2026-12-09 用户明确否掉了这个
    # 判断 —— 回答里出现「（L1｜政府官网）」「（L2 协会白皮书）」「L1级权威」这类
    # **内部分级代号**，对普通用户既看不懂也无法验证，属于「不便于展示的内容」。
    # 处置改为「两头一起改」：提示词不再要求标等级（builder.py），出口确定性地把
    # 等级括注删掉、只留来源主体中文名与链接。两处必须同步，否则又会互相对撞。
)

# 分级标签（2026-12-09 用户口径）：整段删掉「等级 + 等级说明」的括注，**保留来源主体**。
#   「[四川省文旅厅官网](url)（L1｜政府官网）」 → 「[四川省文旅厅官网](url)」
#   「来源：人社部文件（L1 政府官网）」        → 「来源：人社部文件」
#   「（来源均为政府官网，L1级权威）」        → 「（来源均为政府官网）」
# 刻意只认 L1–L4 这四个代号，不碰「A级景区」「一级资质」这类正常业务表述。
_GRADE_LABEL_RE = re.compile(
    r"[（(]\s*L[1-4]\s*(?:级)?\s*(?:[｜|、／/\-–—]\s*|[ ,，]+\s*)"
    r"[^（()）]{0,14}?[)）]"
    r"|[（(]\s*L[1-4]\s*(?:级)?\s*[)）]"
    r"|(?<![A-Za-z0-9])L[1-4]\s*级(?:权威|可信|官方|来源|资料|平台)?"
)

# 检索过程复述段落（2026-12-05 真机）：正文开头是「虽然第三次检索命中了…但返回结果仍以
# 机构首页为主，未直接呈现…」「根据规则【联网检索已达上限】，本轮已用尽3轮搜索配额」，
# 用户要的是答案，不是检索日志。判据要求「检索动作 + 负面结果/轮次」同时出现，
# 且**只剥离开头连续的**这类段落 —— 正文中间引用检索过程、结尾「说明」小节都保留。
_RECAP_PARA_RE = re.compile(
    r"(?:检索|搜索|抓取|查询|重查).{0,80}?"
    r"(?:未命中|未返回|未直接呈现|未找到|未能获取|未能检索|未能找到|无法获取|无法检索"
    r"|没有返回|失败|用尽|已达上限|已达到上限|上限|配额|仍以.{0,12}为主)"
    r"|(?:第[一二三四五六七八九十]次|多轮|多次|反复|已经|经过).{0,24}?(?:检索|搜索|改写|重查)"
    r"|根据规则.{0,30}?(?:作答|回答|证据|共识)"
)


def strip_process_recap(text: str) -> str:
    """剥离开头连续的「检索过程复述」段落；一段都没删时原样返回（绝不删空）。"""
    if not text:
        return text
    paras = re.split(r"\n\s*\n", text)
    i = 0
    dropped = 0
    while i < len(paras):
        p = paras[i].strip()
        if not p:
            i += 1
            continue
        # 标题 / 表格分隔行是答案结构，不是复述 —— 到这里就停
        if p.startswith("#") or p.startswith("|"):
            break
        if _RECAP_PARA_RE.search(p):
            i += 1
            dropped += 1
            continue
        break
    if not dropped or i >= len(paras):
        return text
    out = "\n\n".join(paras[i:]).strip()
    return out or text


# 「与数据库返回完全一致」这类**内部取数自证**（2026-12-09 真机 3787）：
# 用户既看不到数据库也无法核对，这句话对他没有任何信息量，只暴露了内部实现。
# 只删这半句，前面的业务结论（「7 个均在官网名录中可查」）保留。
# 刻意只认「数据库 / 接口 / 工具 / 数据源」做主语 —— 「与官方口径完全一致」是正常表述。
_INTERNAL_ECHO_RE = re.compile(
    r"[，,；;]?\s*与\s*(?:数据库|接口|工具|数据源|MCP)\s*(?:返回|查询|返回结果|查询结果)?"
    r"(?:结果)?\s*(?:完全|基本|高度|逐条)?\s*一致"
)


def strip_internal_rules(text: str) -> str:
    """去掉系统提示词的规则名与内部机制标识（词级，不动业务内容）。"""
    if not text:
        return text
    out = _INTERNAL_RULE_RE.sub("", text)
    # 证据分级标签（L1–L4）：只删「等级括注」，来源主体与链接原样保留。
    # 必须先于下面的空括号清理跑，否则「（L1｜政府官网）」删完会剩一个空括号。
    out = _GRADE_LABEL_RE.sub("", out)
    # 内部取数自证（「与数据库返回完全一致」）
    out = _INTERNAL_ECHO_RE.sub("", out)
    # 删掉分级标签后常留下「（来源：）」「，）」这类空壳，顺手合掉
    out = re.sub(r"[（(]\s*来源[：:]\s*[）)]", "", out)
    out = re.sub(r"[，,、；;]\s*([）)])", r"\1", out)
    out = re.sub(r"（\s*）|\(\s*\)", "", out)
    out = re.sub(r"[，,]\s*([。！？!?])", r"\1", out)
    out = re.sub(r"(?m)^[：:]\s*", "", out)     # 整块删掉后留下的行首冒号
    return out


def _word_level_clean(text: str) -> str:
    """词级删除：去括号工具名、裸工具名、参数字面量，保留其余文字和数字。"""
    # 先删整括号（含工具名或参数字面量）
    def _paren(m: re.Match) -> str:
        inner = m.group(0)
        if _TOOL_NAME_RE.search(inner) or _PARAM_LITERAL_RE.search(inner):
            return ""
        return inner
    out = re.sub(r"[（(][^()（）]{0,80}[)）]", _paren, text)
    # 参数字面量（可能在反引号里）
    out = _PARAM_LITERAL_RE.sub("", out)
    # 裸工具名
    out = _TOOL_NAME_RE.sub("", out)
    # 「数据源」「权威统计」等过程修饰词（用户明确禁止展示接口/数据来源口径类词汇）
    # 2026-12-06 修：`权威(?:统计|数据)?` 的后缀是可选的，于是裸「权威」也被删掉 ——
    # 现场「是当前最权威的官方统计口径」被吃成「是当前最的官方统计口径」，成了用户
    # 可见的错别字。修饰词只认「权威统计」「权威数据」这两个完整词组，裸词放行。
    out = re.sub(r"数据来源\s*[:：]\s*", "", out)
    out = re.sub(r"数据源(?:的)?", "", out)
    out = re.sub(r"权威(?:统计|数据)", "", out)
    out = re.sub(r"的{2,}", "的", out)
    # 清理删除后产生的多余空格/标点组合
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[，,]\s*[，,]+", "，", out)
    out = re.sub(r"（\s*）|\(\s*\)", "", out)
    return out


def _drop_orphan_parens(text: str) -> str:
    """删掉不成对的括号。

    现场（2026-12-06 泸州人数）：原句「（数据来源：四川非遗管理平台接口，2026年最新纳统数据）」
    里含「接口」的那半句被整分句删掉，**连同左括号一起消失**，正文里就剩下
    「数据来源：2026年最新纳统数据）。」—— 一个孤零零的右括号，看着像排版坏了。
    正常成对的括号一律原样保留。
    """
    if not text:
        return text
    # 第一遍：从左到右，丢掉没有对应左括号的右括号
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch in "（(":
            depth += 1
            out.append(ch)
        elif ch in "）)":
            if depth > 0:
                depth -= 1
                out.append(ch)
        else:
            out.append(ch)
    s = "".join(out)
    if depth == 0:
        return s
    # 第二遍：还有未闭合的左括号，从右往左丢掉它们
    out = []
    depth = 0
    for ch in reversed(s):
        if ch in "）)":
            depth += 1
            out.append(ch)
        elif ch in "（(":
            if depth > 0:
                depth -= 1
                out.append(ch)
        else:
            out.append(ch)
    return "".join(reversed(out))


def strip_internal_jargon(text: str) -> str:
    """删除用户不可见的内部术语，保留业务内容。"""
    if not text:
        return text
    # 「数据来源：」前缀必须在守卫前清掉，且**只删前缀**——它与业务数字同处一分句，
    # 交给下面的分句删除会把 94 这类结论一起带走（2026-12-06 泸州实测）。
    # 先整句丢掉「无数字的来源说明」（剩下一个残缺表头更难看），再删前缀。
    if "数据来源" in text:
        text = _drop_bare_source_sentences(text)
        text = _DATA_SRC_PREFIX_RE.sub("", text)
    # 入口守卫（2026-12-06 修）：原来只认工具名/参数字面量，导致「本轮接口仅返回了
    # 31条」这类普通中文表述整段放行。现在**出现接口类词汇或「只返回一部分」的
    # 辩解句也进入清洗**——用户不能看见这类口径说明。
    if not (_TOOL_NAME_RE.search(text) or _PARAM_LITERAL_RE.search(text)
            or _API_WORD_RE.search(text) or _PARTIAL_TALK_RE.search(text)
            or _MONOLOGUE_RE.search(text) or _FIELD_NAME_RE.search(text)
            or _SEARCH_TERM_RE.search(text)):
        return text

    # 先整体处理「含接口话术的括号」，再分句 —— 顺序不能反（见 _strip_jargon_parens）
    text = _strip_jargon_parens(text)
    # 按换行/句号/分句切成段；含内部工具名的过程句整段删，其余词级清洗
    parts = re.split(r"(?<=[。；\n])", text)
    kept = []
    for part in parts:
        seg = part.strip()
        if not seg:
            # ★★ 2026-12-09 根因修复：纯换行/空白段是 Markdown 的**结构**
            #   （空行分隔标题、表格、列表），不是「内容」。原来这里 `continue`
            #   直接丢掉，等于把整篇压成一行 —— 实测
            #     "第一段。\n\n第二段。\n\n本数据由接口返回。"
            #   → "第一段。第二段。"（4 个换行全没）。真机表现是
            #   「### 一、口径说明 | 表头 | 含义 ||---||---|| 数据 |」这种
            #   标题、表格、分隔线全糊在一行的「格式混乱」，用户两次反馈。
            #   只要本函数被触发（正文出现「接口 / 数据源 / 只返回了 N 条 /
            #   让我先查询」等），整篇换行就会被吃光 —— 这就是「时好时坏」的原因。
            kept.append(part)
            continue
        # 过程说明句：含「调用/使用/通过 + 接口/工具」或「接口直接返回」等，整段删
        if _PROC_SENTENCE_RE.search(seg) and _has_internal_term(seg):
            kept.append("\n" * part.count("\n"))
            continue
        if "接口直接返回" in seg or "数据皆为接口" in seg or "均为接口返回" in seg:
            kept.append("\n" * part.count("\n"))
            continue
        # 先按**分句**丢接口话术，再做词级清洗：顺序不能反 —— 词级清洗会先把
        # 「数据源」等词删掉，导致分句判据失效、只剩半句过程话术留在正文里。
        cleaned = _drop_jargon_clauses(part)
        if not cleaned.strip():
            kept.append("\n" * part.count("\n"))
            continue
        cleaned = _word_level_clean(cleaned)
        if cleaned.strip():
            kept.append(cleaned)
        else:
            kept.append("\n" * part.count("\n"))
    out = "".join(kept)
    if not out.strip():
        # 整段都是过程话术 ⇒ **交空正文**。空正文会走「补齐 / 未完成标注」链路
        # （nodes.finalize 里有 dropped_mid_text 与 fallback_only 两道兜底），
        # 而带过程话术的正文会被当成答案落库，用户拿到的还是一屏内部口径。
        #
        # 这里**不做「词级硬删」兜底**：实测那样只会产出「本轮1条。」这种碎片
        # （2026-12-06 C7b 验收实测），比空更难看得懂，而且它长得像正文，会被当成交付。
        return ""
    # 兜底再扫一遍裸术语（跨段残留）
    out = _word_level_clean(out)
    # 删完分句常留下「…98条，」这类结尾悬空逗号，以及删掉半句后落单的括号
    out = re.sub(r"[，,、；;]+\s*$", "。", out)
    out = _drop_orphan_parens(out)
    return out.strip()


# 英文思考里的「内部规则复述 / 自我权衡」句（2026-12-07 现场截图）。
# 真机：关掉连接器后思考块整屏英文，且逐句暴露系统提示的存在——
#   "I've confirmed that the explicit rule for tool unavailability takes higher priority,
#    so I will still follow the requirement to honestly inform the user…"
# 这不叫「思考过程」，是把内部规则翻译给用户听。用户要的是思考，不是规则说明书。
# 只按**句**删除含这些短语的英文句；业务内容（项目名/数字/中文）一律不碰。
_EN_INTERNAL_RULE_RE = re.compile(
    r"(?:explicit\s+rule|system\s+(?:prompt|rule|instruction)|tool\s+unavailability|"
    r"takes\s+higher\s+priority|compliant\s+response|follow\s+the\s+(?:rule|requirement)|"
    r"re-evaluating\s+the\s+possible\s+platform\s+intent|"
    r"confirm(?:ed)?\s+that\s+the\s+applicable\s+condition)",
    re.I,
)


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 悬空内部名词：`参数 level="country"，先按市州汇总。` 删掉参数值后剩
# 「参数 ，先按市州汇总。」—— 名词粘在下一句开头，比空更难看得懂。
# 只在**名词处于分句开头**、且后面紧跟标点时删（`这两个参数，分别是…` 不匹配：
# 「参数」前面是「个」，不是分句边界）。
_RESIDUE_MID_RE = re.compile(
    r"(?:^|(?<=[，,。；;：:\n]))[ \t]*"
    r"(?:参数|字段|条数|分页|页码|pageSize|offset)[ \t]*(?=[，,。；;：:\n]|$)"
)
# 删完之后可能留下开头的悬空标点
_LEAD_PUNCT_RE = re.compile(r"^[ \t，,、；;：:。]+")


def _letter_count(text: str) -> int:
    return sum(1 for c in (text or "") if c.isascii() and c.isalpha())


def _drop_english_rule_sentences(text: str) -> str:
    """整句删掉暴露内部规则的英文句，保留其余思考原文。"""
    if not text or not _EN_INTERNAL_RULE_RE.search(text):
        return text
    # 英文句按句号/换行收口；思考分片可能只含半句，此时宁可保留也不误删业务内容
    parts = re.split(r"(?<=[.!?。！？\n])", text)
    kept = [p for p in parts if not _EN_INTERNAL_RULE_RE.search(p)]
    joined = "".join(kept)
    if joined.strip():
        return joined
    # ★ 2026-12-09 真机修复：整段都是「规则复述」时，删完为空**又回退成原文** ——
    #   等于把最该删的那句原样放行。实测 E1：
    #     "I've confirmed that the explicit rule for tool unavailability takes higher
    #      priority, so I will still follow the requirement to honestly inform the user…"
    #   → 整句命中、删完变空 → 回退 → 一字不改地推给用户。
    #   回退的初衷是「怕误删中文业务内容」，所以只在**原文含中文**时回退；
    #   纯英文一律清空（纯英文思考本来也要按中文口径处置，见 _english_only）。
    return text if _CJK_RE.search(text) else ""


def _english_only(text: str, min_letters: int = 12) -> bool:
    """这段文字是否「纯英文推理」（没有汉字、字母占比高）。

    用于 2026-12-09 用户口径「思考过程尽量用中文」：模型偶尔会整段用英文推理
    （关掉连接器、或英文模型自带思维链），思考块一屏英文对中国用户等于没有。

    判据刻意保守，只认**完全没有汉字**的片段：
      · 中英混杂（`UNESCO 名录里的「羌年」…`）不判英文 —— 业务信息在里面；
      · 纯数字/表格行（`| 1 | 2 | 3 |`）不判英文 —— 没有字母；
      · 太短的片（`Let me think`）不判 —— 可能只是半句，留给下一片合并后再判。

    ``min_letters`` 只在本轮**已经判定为英文思考**（说明句已发）后调低：
    这时再遇到 `not enabled.` 这种短尾巴同样该丢，否则说明句后面会挂半句英文。
    """
    t = (text or "").strip()
    if not t or _CJK_RE.search(t):
        return False
    letters = _letter_count(t)
    if letters < min_letters:
        return False
    return letters / max(len(t), 1) >= 0.45


def _tidy_think_residue(text: str) -> str:
    """删句后只剩标点/只剩一个内部名词的碎片一律清空（思考通道）。

    真机：`分类基于数据库返回的 \\`countAndCategory/pieChartList\\` 字段，详见
    http://…?level=country 。` 逐分句删完，最后只剩一个孤零零的「。」，
    思考块里就挂着一个句号。正文通道有「整段话术 ⇒ 交空正文」的兜底，
    思考通道原来没有，这里补上同一口径。

    另一类碎片来自「参数名被删、中文标签留下」：`参数 level="country"，先按市州汇总。`
    删完剩 `参数 ，先按市州汇总。` —— 悬空名词比空更难看，也仍属内部术语。
    """
    if not text:
        return text
    out = _RESIDUE_MID_RE.sub("", text)
    out = _LEAD_PUNCT_RE.sub("", out)
    if not re.search(r"[0-9A-Za-z\u4e00-\u9fff]", out):
        return ""
    return out


def scrub_think_text(text: str) -> str:
    """思考通道同口径清洗（2026-12-06 用户明确：思考过程也不许出现接口信息）。

    与正文共用同一套判据，只是**不剥离开头的检索复述段落** —— 思考模式本来就是
    给用户看「模型在做什么」，剥掉反而空着。接口类词汇一律剔除。

    2026-12-07 追加：英文思考句里复述「系统规则 / 优先级 / 按规则如实答复」的，
    按句删除（见 :data:`_EN_INTERNAL_RULE_RE`）——那不是思考，是内部规则泄露。

    2026-12-09 追加（用户口径「思考过程尽量用中文」）：整片纯英文推理直接丢弃，
    返回空串；流式侧由 :class:`ThinkJargonSieve` 补一句中文说明。
    """
    if not text:
        return text
    out = strip_internal_jargon(strip_internal_rules(text))
    out = _drop_english_rule_sentences(out)
    out = _tidy_think_residue(out)
    if _english_only(out):
        return ""
    return out


# 纯英文思考被丢弃时，思考块里补的一句中文说明（2026-12-09）。
# 为什么要说明而不是静默丢：思考块整片空着，用户会以为「思考功能坏了」；
# 说明一句既如实交代，又保持全中文。每轮只发一次（见 ThinkJargonSieve._en_noted）。
EN_THINK_OMITTED_NOTE = "（模型这一段推理用的是英文，已省略）"

# 非流式路径要用同一个判据决定「要不要补说明」（nodes.py 收口处）
is_english_only = _english_only


class ThinkJargonSieve:
    """思考通道流式清洗：按逗号级粒度收口，再整句清洗。

    为什么不能直接对每个 delta 片调 `strip_internal_jargon`：上游分片很碎，
    「接口」两个字常被切到两片里（`…本轮接` + `口仅返回…`），逐片清洗必然漏。
    所以要攒到**一个完整的可判定单元**再吐。

    <h3>★ 2026-12-06：收口粒度从「句号」改成「逗号」（用户反馈思考不逐字）</h3>
    原来是 {@code _BOUNDARY = "。；！？\n"}、{@code _HOLD_MAX = 600}。用户现场截图：
    思考区一次性弹出整段，没有逐字展开。根因是模型那段思考是**一整段**——表格被压成
    一行（{@code 1 | 羌族… | 国家级 | 2 | …}），既没有句号也没有换行，于是要攒满 600
    字才吐一次（实测：`think.delta` 只发了 **1** 次，而正文 `message.delta` 发了 39 次）。

    现在按逗号/冒号/**表格竖线**收口，且 {@code _HOLD_MAX} 降到 40：
    <ul>
      <li>与 {@code _drop_jargon_clauses} 的分句粒度（{@code ，。；}）**对齐**——
          每片恰好是一个完整分句，整句删除仍然准确，不会留下残句；</li>
      <li>{@code |} 是可见字符，术语不可能跨它，切开是安全的；</li>
      <li>完全没有标点的长串，最多压 40 字。</li>
    </ul>
    """

    _BOUNDARY = "，,、；;。！？!?\n：:|"
    _SOFT = "。！？!?\n"
    _HOLD_MAX = 40
    # 思考通道专属：整片纯英文推理要丢（用户口径「思考过程尽量用中文」）。
    # 正文通道（LiveTextSieve）置 False —— 英文答案不能被当成「英文思考」删掉。
    _drop_english = True

    def __init__(self) -> None:
        self._buf = ""
        # 纯英文片被丢弃时只补一次说明（2026-12-09）。若模型整轮用英文思考，
        # 每片都补会让思考块变成一屏重复的同一句话。
        self._en_noted = False

    def _settle(self, seg: str) -> str:
        """一片攒够的文本 ⇒ 可下发文本（清洗 + 英文丢弃 + 一次性说明）。"""
        if not self._drop_english:
            # 正文通道：口径与 2026-12-06 起一致 —— **绝不因为「是英文」丢正文**
            # （用户可能本来就用英文提问，全英文答案完全正常）。只清内部术语与
            # 内部规则复述。
            return _drop_english_rule_sentences(
                strip_internal_jargon(strip_internal_rules(seg)))
        out = scrub_think_text(seg)
        # 先判英文再判「有没有剩东西」：`scrub_think_text` 内部的英文判据是保守的
        # （≥12 字母），短尾巴（`not enabled.`，9 字母）会原样返回，这里按本轮
        # 是否已进入英文模式再判一次。
        if _english_only(seg, min_letters=3 if self._en_noted else 12):
            if not self._en_noted:
                self._en_noted = True
                return EN_THINK_OMITTED_NOTE
            return ""
        return out

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self._buf += piece
        cut = 0
        for i in range(len(self._buf) - 1, -1, -1):
            if self._buf[i] in self._BOUNDARY:
                cut = i + 1
                break
        if cut == 0 and len(self._buf) >= self._HOLD_MAX:
            for i in range(len(self._buf) - 1, -1, -1):
                if self._buf[i] in self._SOFT:
                    cut = i + 1
                    break
            if cut == 0:
                cut = len(self._buf)   # 兜底：长时间无标点也不能一直压着不发
        if cut <= 0:
            return ""
        seg, self._buf = self._buf[:cut], self._buf[cut:]
        return self._settle(seg)

    def finish(self) -> str:
        seg, self._buf = self._buf, ""
        return self._settle(seg) if seg else ""


class LiveTextSieve(ThinkJargonSieve):
    """**正文**流式清洗（2026-12-06 用户第三次截图的关键修复）。

    现场：回答正文最终落库的那份是被清洗过的（nodes.py 收口处的 strip_internal_jargon），
    但 `message.delta` 是**边生成边推**的原始文本 —— 用户盯着屏幕时看到的是没洗的那份：
    「我需要查询…让我先查询全省传承人名录的分页列表…接口目前没有返回有效数据」。
    出口只洗最终正文，等于洗了个寂寞。

    与思考通道同一套判据，区别只在**切分粒度**：正文按逗号/顿号也切，
    这样「当前分句」最多压一个短句，用户几乎察觉不到延迟，而
    「接口 / 数据源 / 只返回了 N 条 / 让我先查询」在流式阶段就不会出现。
    """

    _BOUNDARY = "，,、；;。！？!?\n：:"
    _SOFT = "。！？!?\n"
    _HOLD_MAX = 400
    _drop_english = False


# —— 截断收口：去掉末尾写了一半的 Markdown 片段 ——

def _is_table_separator(line: str) -> bool:
    """是否为 Markdown 表格分隔行（``| --- | --- |`` / ``|---|---|``）。"""
    s = line.strip()
    return "|" in s and "-" in s and not s.strip("|-: \t")


def _is_table_row(line: str) -> bool:
    """是否为 Markdown 表格行（以 ``|`` 开头且至少两列）。"""
    s = line.strip()
    return s.startswith("|") and s.count("|") >= 2


# 「以下为完整表格，」「详见下表：」——指向后续内容的引导句。
# 只认表格/列表类词：`以下是三个要点：` 不在内，避免把正常的总结句当残句删掉。
_DANGLING_LEAD_IN = re.compile(
    r"^(以下|下面|如下|详见|见下|附表|参考下表|具体见)[^。！？!?]{0,24}"
    r"(表格|列表|清单|明细|表)[^。！？!?]{0,10}$"
)


def _is_dangling_lead_in(line: str) -> bool:
    """末尾这行是不是「指向后续表格/列表、但后续内容没写出来」的悬空引导句。

    2026-12-09 真机：结论先行规则生效后，模型改成「先给结论 + 以下为完整表格，」
    再写表；8 秒到点时表格还没开始写，页面上只剩半句引导语，比空表更像加载失败。
    """
    s = (line or "").strip().rstrip("，,：:、;；. ")
    if not s or len(s) > 40:
        return False
    if s.endswith(("。", "！", "？", "!", "?")):
        return False
    return bool(_DANGLING_LEAD_IN.match(s))


def trim_truncated_tail(text: str) -> str:
    """快速模式到点截断时，把末尾「写了一半」的表格片段剪掉。

    为什么需要（2026-12-08 真机）：8 秒墙钟在表格中间到点，用户看到的是

        ### 四川国家级非遗中传统技艺类项目数量
        |----------|------|----------------|
        （回答已简化）

    —— 只有表头分隔线、一行数据都没有。这比「不给答案」更误导：用户会以为
    「该类没有项目」或者「表格渲染坏了」。同样地，末尾缺列的半行
    （``| 传统技艺 | 12``）剪掉比留着更好，否则会渲染出一个怪表。

    **只碰表格**：普通散文即使没有换行结尾（模型说到最后一句就被掐断）也必须保留 ——
    那正是最有价值的结论句。早期版本按「无换行即半行」整行丢弃，把
    「成都非遗工坊共有 58 家，其中传统技艺类 40 家」这种完整结论一起删了（单测抓到）。
    """
    if not text:
        return text

    lines = text.split("\n")
    while lines and not lines[-1].strip():
        lines.pop()

    # 1) 末尾是缺列的半截表格行（以 | 开头但不以 | 收尾），或只剩一个孤零零的 |
    if lines:
        _last = lines[-1].strip()
        if _last == "|" or (_is_table_row(_last) and not _last.endswith("|")):
            lines.pop()
            while lines and not lines[-1].strip():
                lines.pop()

    # 2) 尾部「表头 + 分隔线」但没有任何数据行 ⇒ 整块残表删掉
    if (len(lines) >= 2 and _is_table_separator(lines[-1])
            and _is_table_row(lines[-2])):
        del lines[-2:]
        while lines and not lines[-1].strip():
            lines.pop()

    # 3) 尾部表格块**缺表头**（块首就是分隔线）⇒ 整块删掉。
    #    真机：截断后只剩 `|------|------|` 加一行数据，渲染出来是一张没有列名的怪表，
    #    比直接给一行文字更难看懂。
    i = len(lines)
    while i > 0 and (_is_table_row(lines[i - 1]) or _is_table_separator(lines[i - 1])):
        i -= 1
    if i < len(lines) and _is_table_separator(lines[i]):
        del lines[i:]
        while lines and not lines[-1].strip():
            lines.pop()

    # 4) 末尾是**悬空的表格引导句**（「以下为完整表格，」「详见下表：」）⇒ 删掉。
    #    2026-12-09 真机：结论先行规则生效后，模型改成「先给结论 + 以下为完整表格，」再写表；
    #    8 秒到点时表格还没开始写，页面上就只剩半句「以下为完整表格，」，比空表更像加载失败。
    #    只认「表格/列表/清单/明细」这类**指向后续内容**的词，避免误删「以下是三个要点」。
    if lines:
        _last = lines[-1].strip()
        if _is_dangling_lead_in(_last):
            lines.pop()
            while lines and not lines[-1].strip():
                lines.pop()

    # 5) 末尾是「根据…（截至2026年），」这类**引用来源的引导从句** ⇒ 整行删掉。
    #    它后面本该跟结论，被截断后只剩一句「根据某某口径，」，读起来像话说一半。
    #    只认「根据/依据/按照/参照/依照」开头且以逗号收尾的行：
    #    「根据《简册》，四川有153项非遗。」是完整句（句号结尾），不会命中。
    #    ★ 必须在下面「去悬空标点」之前：否则逗号先被 rstrip 掉就匹配不上了。
    if lines:
        _s = lines[-1].rstrip()
        if _s.endswith(("，", ",")) and re.match(r"^(根据|依据|按照|参照|依照)", _s):
            lines.pop()
            while lines and not lines[-1].strip():
                lines.pop()

    # 6) 末尾停在半个列举上（「直辖市：北京、天津、上海、」）⇒ 去掉悬空的顿号/逗号。
    #    2026-12-09 真机：max_tokens 用尽时正文硬切在列举中间，末尾一个孤零零的「、」
    #    看起来像页面卡住。去掉标点 + 后面的「（回答已简化）」一起读才通顺。
    if lines:
        _s = lines[-1].rstrip()
        if _s and _s[-1] in "、，,；;":
            lines[-1] = _s[:-1].rstrip()

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 兜底：整篇被压成一行时把 Markdown 结构补回来
# ---------------------------------------------------------------------------
# 真机（2026-12-09，回答 2298 字）：落库正文的 `\n` 数为 0，而 `###`、`|---|`、
# `- ` 全都在 —— 等于把标题、表格、列表糊成一行，用户看到的就是「格式又混乱了」。
# 主因已在 `strip_internal_jargon` 修掉（那里会丢掉纯换行段），但线上可能还有
# 别的压平路径，所以在收口处再加一道**确定性兜底**。
#
# 判据刻意收窄：**完全没有换行** 且 至少两类结构标记 —— 正常的散文、短回答、
# 纯表格（有换行的）一律不碰，不会把「A|B 两种口径」这类正文改坏。
_STRUCT_MARK_RE = re.compile(r"#{2,4}\s|\|--|\|\||- \*\*")


def _looks_flattened(text: str) -> bool:
    if not text or "\n" in text:
        return False
    # ★ 用正则数「几类结构」，不用子串：`### ` 天然包含 `## `，用 `in` 会把
    #   一句「你可以用 ### 写三级标题」数成两个标记，然后强行断行。
    #   `#{2,4}\s` 是贪婪的，`### ` 只算一次。
    return len(_STRUCT_MARK_RE.findall(text)) >= 2


def restore_markdown_structure(text: str) -> str:
    """把「0 换行但带 Markdown 结构标记」的正文按标记补回换行。"""
    if not _looks_flattened(text):
        return text
    s = text
    # 1) 水平线紧跟标题：`。---### 一、` → `。\\n\\n---\\n\\n### 一、`
    s = re.sub(r"-{3,}\s*(?=#{1,4}\s)", "\n\n---\n\n", s)
    # 2) 标题：`说明### 二、` → `说明\\n\\n### 二、`
    #    ★ 必须「整串 `#` 一起匹配、只看后面有没有空白」：写成 `(#{1,4}\s)` 会在
    #      `### ` 的**第三个 `#`** 上匹配（它后面正好是空格），把 `###` 劈成
    #      `##` + `#`，渲染出两个空标题（本轮实测）。
    s = re.sub(r"(?<![#\n])(#{1,4})(?=\s)", r"\n\n\1", s)
    # 3) 表格行：拍平后行间分隔符从 `|\\n|` 变成 `||`
    s = re.sub(r"\|\|", "|\n|", s)
    # 4) 标题行尾巴挂着表格表头：`### 一、口径说明 | 列1 | 列2 |` → 表头另起一段
    s = re.sub(r"(?m)^(#{1,4}\s[^\n|]*?)\s\|", r"\1\n\n|", s)
    # 5) 无序列表项紧贴在上一句后面（`[ \t]*` 而不是 `\s*`：后者会把刚补出来的
    #    空行再吃掉，标题与列表之间就没有分隔了）
    s = re.sub(r"(?<=[^\n])[ \t]*- \*\*", "\n- **", s)
    s = re.sub(r"(?<=[。：:；;）)])[ \t]*(?=- [\u4e00-\u9fa5])", "\n", s)
    s = re.sub(r"(?<=[\u4e00-\u9fa5）)])[ \t]*-(?= [\u4e00-\u9fa5])", "\n-", s)
    # 6) 引用块 / 风险提示块紧贴在上一句后面
    s = re.sub(r"(?<=[\u4e00-\u9fa5）)])\s*(?=>\s)", "\n\n", s)
    return s


# ---------------------------------------------------------------------------
# 开头的「我要去查…」自述
# ---------------------------------------------------------------------------
# 真机（2026-12-09）：最终回答的第一句是
#   「让我访问四川省统计局的官方网站，那里应该有最新的官方统计数据。」
# 后面才是真正的表格。用户要的是答案，不是模型的自言自语 —— 这是
# 「不便于给用户展示的内容」，确定性删掉。
#
# 三条硬约束，防止误删业务句：
#   1. 只删**开头连续的**句子（最多两句），正文中间的引用一律不动；
#   2. 只删**不含数字**的句子 —— 「我需要查询四川非遗项目，共 153 项。」是结论，不能删；
#   3. 删完剩余内容必须仍然够长，否则宁可原样返回（绝不删成空答案）。
_LEADING_NARRATION_RE = re.compile(
    r"^\s*(?:好的?[，,]?\s*)?(?:让我|我们|下面我|我)"
    r"(?:需要|先|将|会|来|去|马上)?[^。！？!?\n]{0,30}?"
    r"(?:查找|搜索|检索|查询|调阅|翻查|统计|核对|比对|汇总|调取|获取|拉取|访问|"
    r"看看|查一下|确认)"
    r"[^。！？!?\n]{0,80}[。！？!?]\s*"
)


def strip_leading_narration(text: str) -> str:
    """删掉开头「让我去查一下…」这类自述句（最多两句，不含数字才删）。"""
    if not text:
        return text
    out = text
    for _ in range(2):
        m = _LEADING_NARRATION_RE.match(out)
        if not m:
            break
        head = m.group(0)
        if re.search(r"\d", head):
            break
        rest = out[m.end():]
        if len(rest.strip()) < 40:
            break
        out = rest
    return out


# ---------------------------------------------------------------------------
# 表格缺表头 ⇒ 降级成列表
# ---------------------------------------------------------------------------
# 真机（2026-12-09，3/3 次复现）：模型直接写
#     |------|------|------------------|--------------|
#     | 成都市 | 川A、川G | 2093.8 | 来源：… |
# **没有表头行** ⇒ GFM 不认这是表格，整块渲染成一行行带 `|` 的纯文本 ——
# 用户看到的就是「格式乱了」。列名无法凭空补（补错比不补更误导），
# 所以确定性**降级为列表**：数据一行不少，排版一定正常。
def _is_table_sep_line(line: str) -> bool:
    t = (line or "").strip()
    return "|" in t and "-" in t and not t.strip("|-: \t")


def fix_headerless_tables(text: str) -> str:
    if not text or "|" not in text:
        return text
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if _is_table_sep_line(line):
            prev = out[-1].strip() if out else ""
            if not (prev.startswith("|") and prev.count("|") >= 2):
                # 分隔线前面没有表头 ⇒ 本块是残表，降级成列表
                j = i + 1
                rows: list[str] = []
                while j < len(lines) and lines[j].strip().startswith("|"):
                    rows.append(lines[j].strip())
                    j += 1
                if rows:
                    for r in rows:
                        cells = [c.strip() for c in r.strip("|").split("|")]
                        cells = [c for c in cells if c]
                        if cells:
                            out.append("- " + " ｜ ".join(cells))
                    i = j
                    continue
            out.append(line)
            i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out)
