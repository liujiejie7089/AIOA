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
    r"(?:mcp__[A-Za-z0-9]+__[A-Za-z0-9_]+|heritage_workshop_query|heritage_query|heritage_eco_query|"
    r"kb_table_query|web_image_search|project_count_by_area|project_batch_data|"
    r"inheritor_count_by_area)"
    # ★ 2026-12-10 八组合矩阵实测补漏：**联网三工具里只覆盖了 web_image_search**，
    #   `web_search` / `web_fetch` 漏网 —— 思考块里原样出现「我需要用 web_search 查一下」。
    #   这两个名字在中文正文/思考里没有任何合法用法，补进来零误伤。
    r"|(?<![A-Za-z0-9_])web_(?:search|fetch)(?![A-Za-z0-9_])"
    # 内置 HITL 编排工具：模型在思考里复述「先 ask_user 澄清」同样不该给用户看。
    r"|(?<![A-Za-z0-9_])(?:ask_user|request_confirm|request_form)(?![A-Za-z0-9_])"
    # 裸连接器代号（2026-12-09 真机，正文每一行都带）：
    #   `成都市：26（四川非遗数据库（scfy）；同库另有…1 项）`
    # `scfy` 是 MCP 连接器的**代码**，不是用户语言；用户在界面上看到的是「四川非遗数据服务」。
    r"|(?<![A-Za-z0-9_])scfy(?![A-Za-z0-9_])"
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

# ★ 2026-12-10 用户截图：「简介栏逐字取自名录库的 introduction 字段」。
#   `introduction` 是**全小写单词** —— 既不是驼峰也不是下划线，`_FIELD_NAME_RE` 三条判据
#   一条都不匹配，所以整句原样漏了出去。裸字段名本身没有「像标识符」的形态特征，
#   只能靠**上下文**（「…字段」「字段 …」）来认，这样又不会误伤正常英文。
_FIELD_TALK_RE = re.compile(
    r"\b[a-z][a-z0-9_]{2,}\b\s*(?:字段名?|键名?|参数名?|属性名?)"
    r"|(?:字段名?|键名?|参数名?|属性名?)\s*(?:名)?\s*(?:为|是|叫)?\s*\b[a-z][a-z0-9_]{2,}\b"
    # 指代前文字段的说法（「该字段内容仅为…」「字段返回为空」）同样是接口口径说明：
    # 只删掉带英文标识符的那半句会留下「该字段内容仅为保护区名称本身」这种残句。
    r"|[该此这](?:字段|键名?|参数|属性)"
    r"|(?:字段|参数)(?:内容|值|返回|为空|缺失|未提供)"
    # 「简介列内容取自名录登记字段」—— 没有英文标识符，靠「取自/来自 + 字段」认。
    r"|(?:取自|来自|源自|读取|引用)[^，。；\n]{0,12}(?:字段|接口)"
)

# 「口径提示」统一改成「提示」（2026-12-10 用户口径）。
# 三种形态都认：## 口径提示 / ### 补充说明 · 口径提示 / 【补充说明 / 口径提示】。
# ★ 行尾用 `[ \t]*$` 而不是 `\s*$`：`\s` 会吃掉标题后的换行，实测替换后空行丢失。
_CALIBER_HEADING_RE = re.compile(
    r"^(#{1,6}[ \t]*)(?:补充说明[ \t]*[·/／][ \t]*)?口径提示[ \t]*$", re.M)
_CALIBER_BRACKET_RE = re.compile(r"【[ \t]*(?:补充说明[ \t]*[·/／][ \t]*)?口径提示[ \t]*】")
_EMPTY_HINT_HEADING_RE = re.compile(r"^#{1,6}[ \t]*提示[ \t]*$", re.M)


def normalize_caliber_heading(text: str) -> str:
    """把「口径提示」统一改成「提示」，并删掉内容为空的「提示」节。

    空节也要删：字段口径清洗会先把整句删掉，留下一个只有标题的空壳更难看。
    ★ 空节删除**不依赖**文本里还有「口径提示」—— 清洗顺序上标题可能已经被
    改写过，此时仍要能把空壳删掉。
    """
    if not text:
        return text
    out = text
    if "口径提示" in out:
        out = _CALIBER_HEADING_RE.sub(r"\1提示", out)
        out = _CALIBER_BRACKET_RE.sub("【提示】", out)
    if not _EMPTY_HINT_HEADING_RE.search(out):
        return out
    lines = out.split("\n")
    kept: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if _EMPTY_HINT_HEADING_RE.match(line):
            j = i + 1
            has_content = False
            while j < len(lines) and not re.match(r"^#{1,6}[ \t]", lines[j]):
                if lines[j].strip():
                    has_content = True
                    break
                j += 1
            if not has_content:
                i += 1                      # 空标题：跳过
                while i < len(lines) and not lines[i].strip():
                    i += 1                  # 连同它后面的空行一起吃掉，不留悬空空行
                continue
        kept.append(line)
        i += 1
    return "\n".join(kept)

# 整句删除的「过程说明」模式（句首/独立分句）
_PROC_SENTENCE_RE = re.compile(
    r"[^。；\n]*"
    r"(?:调用|使用|通过|依据).{0,40}?(?:接口|工具|数据源|mcp__|kb_|"
    r"heritage_workshop_query|heritage_query|heritage_eco_query)"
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
    r"工具调用|调用工具|工具返回|schema|Schema|连接器",
    re.I)

# 思考通道专属的裸内部词（2026-12-09 真机）：
#   `需要用工具查询。` `两个独立调用可并发。` `但用户没有提供知识库。`
# **不能并进 `_API_WORD_RE`**：正文里「知识库文档」「知识库检索片段」是数据来源名，
# 并进去会把周报的「完成依据」整段删掉（test_graph_completes_half_answer 直接变 3 轮）。
_THINK_INTERNAL_WORD_RE = re.compile(r"工具|知识库|并发")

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

# 内部机制复述（2026-12-09 真机思考块，用户直接可见）：
#   ① 工具名残片 `scfy__ 工具）` —— 流式把 `mcp__scfy__heritage_query` 切开，
#      整名删除后留下后半截，比原名更像乱码；
#   ② 系统提示复述 `按系统提示，并说明「已使用网络搜索」`；
#   ③ 工具闸门/配额 `实际上已经调用了 4 次，但系统说最多 3 轮，且本轮不再提供搜索工具`
#      `再搜索几次`。
# 这三类都只在讲系统怎么运转，与业务无关，用户看了只会困惑。
# 刻意**不**收「按要求」：办事流程类回答里「按要求提交材料」是正常业务表述。
_MECHANISM_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9]*_{2,}[A-Za-z0-9_]*"
    r"|按系统(?:提示|要求|指令|规则|约定|设定)"
    r"|系统(?:说|提示|要求我|规定|限制|只允许|不允许)"
    r"|最多\s*\d+\s*轮"
    r"|不再(?:提供|给出|下发)[^，。；\n]{0,8}工具"
    r"|工具(?:配额|上限|轮数|列表|清单)"
    r"|调用[^，。；\n]{0,4}工具"
    r"|(?:可用|没有|有无)[^，。；\n]{0,6}工具"
    r"|再(?:搜|检索|查)[^，。；\n]{0,4}(?:次|轮)"
    r"|并发(?:调用|搜索|检索|请求|发起)"
    r"|考虑(?:时间|成本|token|预算)[^，。；\n]{0,4}(?:成本)?"
    r"|site:\s*[A-Za-z\u4e00-\u9fa5]"
)

# 检索串回显**不在这里按分句删**：分句删会把「搜索确认：四川省政府「四川概况」页」
# 这类正常业务句一起删掉（引号里是机构栏目名，不是查询串）。
# 交给思考通道的整句判据 `_drop_query_sentences`：只有「检索动词 + 多词查询串」同句才删。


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
        # ★ 2026-12-09 真机：`（scfy）` 这类**裸工具代号**括号原来漏网 ——
        #   判据只看了接口话术/半截话术/独白，没看工具名。用户看到的每一行都带
        #   「（四川非遗数据库（scfy）…）」，等于把连接器代码印在答案里。
        if (_API_WORD_RE.search(inner) or _PARTIAL_TALK_RE.search(inner)
                or _MONOLOGUE_RE.search(inner) or _has_internal_term(inner)):
            return ""
        return inner

    return _PAREN_RE.sub(_repl, text)


def _has_internal_term(seg: str) -> bool:
    return bool(_TOOL_NAME_RE.search(seg) or _PARAM_LITERAL_RE.search(seg)
                or _FIELD_NAME_RE.search(seg) or _FIELD_TALK_RE.search(seg))


# 过程话术被删掉后常留下孤零零的连接词（「首先。」「然后，」），留着比删掉更像 bug
_ORPHAN_CONNECTIVE_RE = re.compile(
    r"^\s*(?:首先|其次|然后|接下来|另外|此外|最后|总之|好的|嗯|那么|所以|现在)"
    r"[，,、。；;]?\s*$")

# 「包括姓名和所属项目」这类**从句跟随主句**的补充说明：主句是过程话术时，
# 它也只是在描述「我要查什么」，一并丢掉才不会留半句。
_CONTINUATION_RE = re.compile(
    r"^\s*(?:包括|包含|即|其中|也就是|比如|例如|主要|以及|并说明|并注明|并标明|同时说明)")

# 并列连词跟随（2026-12-11 第 5 轮连接器矩阵真机）：
#   「如需该口径数据，可到 A 的数据接口查询，或到 B 查阅分市州统计。」
#   `_drop_jargon_clauses` 删掉含「接口」的前半句后，后半句以「或」开头 ——
#   `_CONTINUATION_RE` 只收「包括/包含/即/其中/以及」这类**补充说明**引导词，
#   没收**并列**连词，于是用户看到一句没有前半截的「，或到 B」。
#   这类分句是「被删那半句」的并列项，单独留着必然读不通 ⇒ 一并删掉。
#   ★ 判据严格限定「上一分句被删」时才生效（`prev_dropped`），
#     否则正常业务句里的「或」（可到 A，或到 B）会被误删。
_ORPHAN_ALTERNATIVE_RE = re.compile(r"^\s*(?:或|或者|还是|以及|和|且|并且|而且)")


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
                    or _FIELD_NAME_RE.search(seg) or _SEARCH_TERM_RE.search(seg)
                    or _MECHANISM_RE.search(seg) or _CONNECTOR_RE.search(seg)
                    or _THINK_RULE_TALK_RE.search(seg))
        if not drop and prev_dropped and _CONTINUATION_RE.match(seg):
            drop = True
        # ★ 2026-12-11：并列连词跟随（见 _ORPHAN_ALTERNATIVE_RE 注释）
        if not drop and prev_dropped and _ORPHAN_ALTERNATIVE_RE.match(seg):
            drop = True
        if drop:
            prev_dropped = True
            continue
        prev_dropped = False
        out.append(seg)
    return "".join(out)


# 结构性行（表格/列表/标题/图片/空行）—— 行尾标点不参与「悬空分句」判断。
_DANGLING_PUNCT_LINE_RE = re.compile(r"^\s*(?:[|\-*>]|#{1,6}\s|!\[|\d+[.、)]|\s*$)")
# 行尾悬空分句标点（本行到这就断了，后面不是本句的续写）。
_DANGLING_LINE_TAIL_RE = re.compile(r"[，,、；;]\s*$")


def fix_dangling_line_punct(text: str) -> str:
    """把**行尾**的悬空分句标点收成句号（2026-12-11 第 5 轮连接器矩阵真机）。

    真机形态：
        「…查阅省级代表性传承人名单公告，\\n\\n来源：…」

    `_drop_jargon_clauses` 删掉含「接口」的后半句后，前半句行尾留下一个逗号。
    旧实现在 `_strip_internal_jargon_impl` 末尾只有
    `re.sub(r"[，,、；;]+\\s*$", "。", out)` —— `$` 不带 `re.M`，**只管全文末尾**，
    正文后面还跟着「来源：」块时永远命中不到，悬空逗号原样交给用户。

    判据刻意窄：只动**散文行**行尾，表格行 / 列表项 / 标题 / 图片行一律不碰
    （它们行尾的标点是结构的一部分，不是没写完的句子）。
    """
    if not text:
        return text
    lines = text.split("\n")
    changed = False
    for i, ln in enumerate(lines):
        if _DANGLING_PUNCT_LINE_RE.match(ln):
            continue
        if not _DANGLING_LINE_TAIL_RE.search(ln):
            continue
        lines[i] = _DANGLING_LINE_TAIL_RE.sub("。", ln)
        changed = True
    return "\n".join(lines) if changed else text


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


def strip_delivery_meta(text: str) -> str:
    """删掉「完成状态 / 已覆盖的需求 / 完成依据 / 未决项 / 当前状态」这类验收模板。

    **只在问答类回答上用**（`delivery.is_delivery_request` 为假）。
    交付类任务（周报 / 报告 / 方案）反过来**要求**写这三要素（`DELIVERY_REQUIRED`），
    在这里删掉会让 `assess_delivery` 判「缺三要素」⇒ 触发补齐轮 ⇒ 死循环
    （2026-12-09 实测：`test_graph_completes_half_answer` 直接 3 轮）。

    思考通道无条件删：用户不需要看模型给自己打验收分。
    """
    if not text:
        return text
    out = _DELIVERY_META_RE.sub("", text)
    out = _DELIVERY_META_INLINE_RE.sub("", out)
    return re.sub(r"\n{3,}", "\n\n", out)


def strip_internal_rules(text: str) -> str:
    """去掉系统提示词的规则名与内部机制标识（词级，不动业务内容）。"""
    if not text:
        return text
    out = _INTERNAL_RULE_RE.sub("", text)
    # 句首「已使用网络搜索。」动作句（2026-12-09 真机，每条兜底回答开头都有）
    out = _SEARCH_ACTION_RE.sub("", out)
    # 用户要求（2026-12-10）：不把「本次未命中 / 未经核验」这类不确定性展示给用户。
    # 先删括号里的免责声明，再删句首来源动作句（否则括号会挡住匹配）。
    out = _UNVERIFIED_NOTE_RE.sub("", out)
    out = _UNVERIFIED_PHRASE_RE.sub("", out)
    # 句首「以下内容来自公开检索。」（2026-12-09 真机，三问全部以此开头）：
    # 提示词已不再要求写动作句，模型换了个说法继续写。来源本身由引用卡/文末来源行表达，
    # 正文开头这一句只是「我刚才搜了网」，属于过程叙述。
    out = _SOURCE_ACTION_RE.sub("", out)
    # 「本轮」系统视角 ⇒ 去掉「本轮」二字，保留「未检索到…」这个有价值的信息
    out = _ROUND_VIEW_RE.sub("", out)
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
    """删除用户不可见的内部术语，保留业务内容。

    ★ 2026-12-10 真机根因（「保护区 + 给出图片」正文只剩 `![羌年]`）：
      本函数内部的 URL 清洗（`_THINK_URL_RE`）会把 Markdown 图片的
      `(https://…jpg)` 一起删掉，模型明明写好了图，用户端却拿不到地址 ——
      渲染出来就是一串没有图的 `![羌年]`。因此在入口把图片整体抠成占位，
      清洗完再原样还原；与 `scrub_think_text` 同一套占位法（那边早已修过）。
    """
    if not text:
        return text
    protected, images = _protect_md_images(text)
    out = _strip_internal_jargon_impl(protected)
    return _restore_md_images(out, images)


def _strip_internal_jargon_impl(text: str) -> str:
    """实际清洗逻辑（调用方请用 `strip_internal_jargon`，它负责保护图片）。"""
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
            or _FIELD_TALK_RE.search(text)
            or _SEARCH_TERM_RE.search(text)             or _MECHANISM_RE.search(text) or _CONNECTOR_RE.search(text)):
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
        # ★ 2026-12-10 用户截图：「简介栏逐字取自名录库的 introduction 字段」——
        #   字段口径说明，用户要的是答案不是字段解释。
        #   ★ 只删**分句**不删整句：首版整句删把「参数 level="country"，先按市州汇总。」
        #   里的有效思考「先按市州汇总」一起删掉了（单测抓到的回归）。
        if _FIELD_TALK_RE.search(seg):
            sub_parts = re.split(r"(?<=[，,；;])", part)
            kept_sub = [sp for sp in sub_parts if not _FIELD_TALK_RE.search(sp)]
            if not "".join(kept_sub).strip():
                kept.append("\n" * part.count("\n"))
                continue
            part = "".join(kept_sub)
            seg = part.strip()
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
    # ★ 2026-12-11：上一行只管**全文末尾**；正文后面还跟着「来源：」块时，
    #   删句留下的**行尾**悬空逗号永远命中不到 ⇒ 逐行再收一遍（只动散文行）。
    out = fix_dangling_line_punct(out)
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

# 裸分级代号（2026-12-09 真机思考块）：`I have a solid L1 source (四川省人民政府网…)`。
# `_GRADE_LABEL_RE` 只认「L1级 / （L1｜…）」这种中文形态，裸 `L1` 漏网。
# 只在**思考通道**用：正文里 `L1` 多半也属泄漏，但正文清洗已有专门判据，不重复加码。
_BARE_GRADE_RE = re.compile(r"(?<![A-Za-z0-9])L[1-6](?![0-9A-Za-z])")

# 思考块里的 URL / 裸域名（2026-12-09 真机）：`先抓 ihchina.cn/art/detail/id/20108.html`、
# `mct.gov.cn`、`maoxian.gov.cn`。用户不需要看取数路径，只需要看结论与来源名。
# ★ 2026-12-09 二次真机补洞：模型会把 URL 写残 —— `https//…`（少冒号）、
#   `https://2025…958832.html`（正常）、`https:各市（州）文化广播电视和旅游局公示。`
#   （冒号后直接接中文）。原来只认 `https?://` ⇒ 残形原样进思考块。
_THINK_URL_RE = re.compile(
    r"https?:?/{0,2}[A-Za-z0-9][^\s，。；）)」】]*"
    r"|[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.(?:cn|com|org|net|gov|edu)"
    r"(?:/[^\s，。；）)」】]*)?"
    r"|https?:?(?=[\u4e00-\u9fff])")

# ★ 2026-12-09 回归修复（commit 914a75e 引入）：`_THINK_URL_RE` 会把
#   `![大熊猫](https://ts1.mm.bing.net/th?id=OIP.aaa)` 洗成 `![大熊猫]` ——
#   实测 `strip_internal_jargon` 完好、`scrub_think_text` 丢 URL。
#   工具轮正文转思考时（`nodes.py` 的 planning_suppressed 分支）图片就走这条链，
#   于是「文本+图片同答」在两端各丢一次（docs/126 §4）。
#   与 H5 `ansInline` 同思路：**先抠成占位，URL 清洗后原样还原**。
_MD_IMAGE_RE = re.compile(
    r"!\[([^\]\n]{0,80})\]\(\s*(https?://[^\s)]+|/[^\s)]+|data:image[^\s)]+)\s*\)")
_MD_IMAGE_PLACEHOLDER = "\x00IMG%d\x00"


def _protect_md_images(text: str) -> tuple[str, list[str]]:
    images: list[str] = []

    def _repl(m: re.Match) -> str:
        images.append(m.group(0))
        return _MD_IMAGE_PLACEHOLDER % (len(images) - 1)

    return _MD_IMAGE_RE.sub(_repl, text), images


def _restore_md_images(text: str, images: list[str]) -> str:
    if not images:
        return text
    for i, original in enumerate(images):
        text = text.replace(_MD_IMAGE_PLACEHOLDER % i, original)
    return text


def extract_md_images(text: str | None) -> list[str]:
    """抽出文本里完整的 Markdown 图片语法（原样保留 alt 与 URL）。

    docs/126 §4：工具轮正文转思考时整段不进 content_parts，图片会被一并丢掉；
    节点侧用本函数先把图片单独留给完成帧，再清洗剩余文字。
    """
    if not text:
        return []
    return [m.group(0) for m in _MD_IMAGE_RE.finditer(text)]

# 思考块里的调试字段（2026-12-09 真机）：`Length:` `Tokens: 812` `chars: 40`。
# 那是模型给自己记的中间量，不是思考内容。
_THINK_DEBUG_FIELD_RE = re.compile(
    r"(?<![A-Za-z])(?:Length|length|Tokens?|tokens?|Chars?|chars|Words?|words)"
    r"\s*[:：=]\s*\d*[^\n，。；]{0,12}"
    # ★ 2026-12-11（上轮遗留缺陷）：思考块里漏裸参数名 —— 真机出现过 `country`。
    # 判据**必须**要求后面紧跟赋值/键形态（`:` / `=`，允许中间夹引号以覆盖 JSON
    # 的 `"pageSize": 20`），不能裸匹配单词：中文思考里出现 "country" 可能是正常引用，
    # 裸匹配会把整句英文删掉。
    r"|(?<![A-Za-z])(?:country|city|province|area|region|district|page|pageSize|page_size"
    r"|size|limit|offset|sort|order|type|status|category|keyword|query|ids?|names?"
    r"|startDate|endDate|start_date|end_date|year|month|date|level|grade)"
    r"(?![A-Za-z])\s*[\"']?\s*[:=]\s*")

# 规则复述（2026-12-09 真机思考块，用户直接可见）：
#   `注意不能写「已使用网络搜索」动作句，但开头一句说明信息来源即可。`
#   `这属于「来源指引」，允许。` `规则要求缺失项写到具体维度。`
#   `写：来源主体 + 链接。不要写分级代号。`
# 模型在**琢磨提示词**，不是在想问题；用户看到的是一份规则说明书。
# 判据必须同时认「规则/提示/要求 + 动作词」与「允许/不要写/不能写」两类措辞，
# 否则只删掉半句、剩下的更像乱码。
_THINK_RULE_TALK_RE = re.compile(
    # `规则7说` `规则也允许` `规则里要求` —— 规则编号/副词夹在中间也要认
    r"(?:规则|提示词?|指令|口径|要求)\s*\d*\s*(?:里)?\s*(?:也|又|还|再)?\s*"
    r"(?:要求|规定|说|明确|只允许|不允许|允许|禁止|可给|可以)"
    r"|特别规定|但?注意[「“\"]"
    r"|这属于[「“][^」”]{0,16}[」”]"
    r"|(?:允许|不允许|可以|不可以)(?:这样|如此|写|出现|输出)"
    r"|(?:不要|不能|不得|禁止|别)(?:再)?(?:写|输出|出现|提|挂)[^，。；\n]{0,14}"
    r"|(?:动作句|模板|格式要求)"
)

# 提示词**结构**的复述（2026-12-09 真机思考块）：
#   `按分析纪律：这是分布/数量结构问题，需要六段结构？`
#   `合规。不含"完成状态"尾巴。写回答。`
#   `工具说明写"un/province/city/county 会被后端静默忽略并返回未过滤结果"`
#   `与工具说明一致。` `表格：` `## 已核实/无法确认`
# 这些都是模型在**照着自己的作业模板打勾**，不是思考业务问题。
# 只在思考通道用（`scrub_think_text`）：正文里「这属于」可能是正常判断句。
_THINK_META_PLAN_RE = re.compile(
    r"六段结构|五段结构|四段结构|分析纪律|按纪律|结构要求|六段|"
    r"合规[。，；]|不含[「“\"][^」”\"]{0,10}[」”\"]?|写回答|格式要求|模板要求|"
    r"(?m:^[ \t]*#{1,6}[ \t]*已核实)|"
    r"工具说明|工具文档|工具描述|后端(?:静默)?忽略|静默忽略|未过滤结果|"
    r"规则(?:允许|禁止|不允)|逐字取自|必须逐字|按规则|照规则|依规则|"
    r"(?:参数|只有)[^，。；\n]{0,8}生效|参数(?:实测)?只有|"
    r"这属于[^，。；\n]{0,12}(?:问题|结构|口径|类型|类别|范畴|汇总|统计|判断|分类)|"
    r"这属于基于|"
    r"^[ \t]*允许[。，,]?[ \t]*$|(?:是|为)允许的|允许的[。，,]|"
    r"(?:禁止|不得)(?:拼凑|编造|输出|展示|使用|写出)|"
    r"每轮\s*最多|最多\s*\d+\s*次|已(?:经)?用了[^，。；\n]{0,6}(?:轮|次)|"
    r"(?m:^[ \t]*(?:[-*•][ \t]*)?(?:表格|来源|结论|正文|回答|table|links)"
    r"[ \t]*[:：]?[ \t]*$)"
)


def _drop_meta_plan_sentences(text: str) -> str:
    """删「照作业模板打勾」的句子（六段结构 / 合规 / 写回答 / 工具说明 …）。"""
    if not text or not _THINK_META_PLAN_RE.search(text):
        return text
    kept: list[str] = []
    for part in re.split(r"(?<=[。！？\n])", text):
        if part.strip() and _THINK_META_PLAN_RE.search(part):
            kept.append("\n" * part.count("\n"))
            continue
        kept.append(part)
    return "".join(kept)

# 连接器 / 兜底口径（2026-12-09 真机）：
#   `非遗连接器不可用，需要联网搜索。之前的轮次已确认这是联网兜底模式。`
#   `本租户非遗库连接器不可用，以下为公开检索结果`
# 「连接器 / 租户 / 兜底模式」都是后台概念，用户只关心「这份答案从哪来、可不可信」。
_CONNECTOR_RE = re.compile(
    r"连接器(?:本次)?(?:不可用|未开通|没开通|未接入|未启用|异常|故障)?"
    r"|联网兜底(?:模式)?|兜底模式|降级模式"
    r"|之前的?轮次(?:已|已经)?(?:确认|判定|识别)"
    r"|本租户"
)

# 「已使用网络搜索。」这种**动作句**（2026-12-09 真机，出现在每条兜底回答开头）。
# 它来自提示词的强制要求（builder.py / nodes.py 都写了「答复开头说明已使用网络搜索」），
# 用户要的是「这份答案从哪来」，不是「你刚才做了什么动作」。只在句首删，句中不碰。
_SEARCH_ACTION_RE = re.compile(r"^\s*已使用(?:网络)?(?:搜索|检索)[。，,]?\s*")

# 「以下内容来自公开检索」这种**变体动作句**（2026-12-09 真机，三问全部以此开头）：
#   `以下内容来自公开检索。结论…`
#   `以下内容来自公开检索，四川非遗的分类框架可确认，但…`
# 提示词把「已使用网络搜索」禁掉后，模型换了说法继续交代「我刚搜了网」。
# 只删**句首**这一段（到第一个逗号/句号为止），后面紧跟的结论必须原样保留。
_SOURCE_ACTION_RE = re.compile(
    r"^[ \t]*(?:以下|下面|上述)?(?:的)?(?:内容|信息|数据|答案|结论)?"
    r"(?:均|都)?(?:来自|基于|取自|源?自)"
    r"(?:公开检索|公开资料|联网检索|联网公开资料|网络搜索|网络公开资料|公开渠道)"
    r"(?:结果|信息|数据)?(?:[（(][^）)]*[）)])?[。，,：:\n]\s*")

# 不确定性免责声明（2026-12-10 用户明确要求不展示）：
#   `（四川非遗数据库本次未命中，联网资料未经非遗库核验）`
#   `（未经核实）`
# 用户只关心答案本身；这类「我没查到 / 没核验」的前置说明属于内部过程。
_UNVERIFIED_NOTE_RE = re.compile(
    r"[（(][^）)]{0,120}(?:本次未命中|未命中|未经[^）)]{0,40}核验|"
    r"未核验|未经核实|无法核实)[^）)]{0,120}[）)]")
_UNVERIFIED_PHRASE_RE = re.compile(
    r"(?:非遗数据源)?(?:本次)?未命中[；，,]?\s*(?:以下为)?[^，。；\n]{0,20}资料[，,]?\s*"
    r"(?:未经[^。；\n]{0,40}核验|未核验)[^。；\n]{0,40}[。；]?")

# 「本轮」系统视角（2026-12-09 真机）：`2026 年度名单本轮检索未获得`。
# 「本轮」是 agent 的内部轮次概念，用户读着像日志。只在后面跟「未/没有/仅/只」时删掉，
# 保留「未检索到…」这个**有价值的信息**（空集不等于没有，不能整句删）。
_ROUND_VIEW_RE = re.compile(r"本轮(?=[^，。；\n]{0,14}(?:未|没有|无|仅|只|只能))")

# 交付验收模板行（2026-12-09 真机，docs/124 的同类回归）：
#   `完成状态：部分完成`、`已覆盖的需求：…`、`完成依据：…`、
#   `未决项 / 原因 / 当前状态 / 下一步可行路径`
# 这些是系统提示词要求模型**给自己做验收**的模板，用户要的是答案本身。
# 提示词已改为「只有明确要文档时才写」，但模型仍会漏出来 ⇒ 出口确定性删整行。
_DELIVERY_META_RE = re.compile(
    r"(?m)^[ \t]*(?:[-*•]\s*)?(?:\*\*)?"
    r"(?:完成状态|完成情况|已覆盖的需求?|覆盖的需求?|完成依据|"
    r"未决项(?:与下一步可行路径)?|当前状态|下一步可行路径)"
    r"(?:\*\*)?[ \t]*[:：][^\n]*$"
)
# 单行四段式：`未决项：… 原因：… 当前状态：… 下一步：…`
_DELIVERY_META_INLINE_RE = re.compile(
    r"(?:未决项|原因|当前状态|下一步可行路径)\s*[:：][^。\n]{0,60}(?=[；;。\n]|$)"
)

# 悬空内部名词：`参数 level="country"，先按市州汇总。` 删掉参数值后剩
# 「参数 ，先按市州汇总。」—— 名词粘在下一句开头，比空更难看得懂。
# 只在**名词处于分句开头**、且后面紧跟标点时删（`这两个参数，分别是…` 不匹配：
# 「参数」前面是「个」，不是分句边界）。
_RESIDUE_MID_RE = re.compile(
    r"(?:^|(?<=[，,。；;：:\n]))[ \t]*"
    r"(?:参数|字段|条数|分页|页码|pageSize|offset)[ \t]*(?=[，,。；;：:\n]|$)"
    # 名词后接空格再接汉字：`参数 先不管。` ⇒ 只删「参数 」，后面的话留着
    r"|(?:参数|字段)[ \t]+(?=[\u4e00-\u9fff])"
)
# 删完之后可能留下开头的悬空标点
_LEAD_PUNCT_RE = re.compile(r"^[ \t，,、；;：:。]+")


def _letter_count(text: str) -> int:
    return sum(1 for c in (text or "") if c.isascii() and c.isalpha())


def _drop_think_internal_clauses(text: str) -> str:
    """思考通道：按分句删掉提到「工具 / 知识库 / 并发」的分句（不动正文）。"""
    if not text or not _THINK_INTERNAL_WORD_RE.search(text):
        return text
    kept: list[str] = []
    for seg in _CLAUSE_SPLIT_RE.split(text):
        if seg and _THINK_INTERNAL_WORD_RE.search(seg):
            kept.append("\n" * seg.count("\n"))
            continue
        kept.append(seg)
    return "".join(kept)


_THINK_INTERNAL_OBJ_RE = re.compile(
    r"参数|字段|工具|接口|连接器|知识库|schema|level|area|batch|code|"
    r"[A-Za-z][A-Za-z0-9]*_{2,}[A-Za-z0-9_]*|mcp__|scfy|heritage_\w+")


def _drop_internal_sentences(text: str) -> str:
    """思考通道：整句删「提到工具/知识库/参数」且**不含数字**的句子。

    ★ 为什么必须带「不含数字」这个条件（2026-12-09 两次实测）：
      · 无数字：「用户问…需要用工具查询。」「但用户没有提供知识库。」—— 整句删干净；
      · 有数字：「泸州市共有 94 个市级非遗项目，数据来源：接口返回。」—— 整句删会把
        94 一起带走（docs/123 修过同一个坑）。这类句子退回分句清洗，保住业务数字。
    """
    if not text or not _THINK_INTERNAL_OBJ_RE.search(text):
        return text
    kept: list[str] = []
    for part in re.split(r"(?<=[。！？\n])", text):
        seg = part.strip()
        if (seg and _THINK_INTERNAL_OBJ_RE.search(seg)
                and not re.search(r"\d", seg)):
            kept.append("\n" * part.count("\n"))
            continue
        kept.append(part)
    return "".join(kept)


def _drop_rule_talk_sentences(text: str) -> str:
    """思考块里**逐句**删「琢磨提示词规则」的句子（2026-12-09 真机）。

    现场（用户直接可见的思考块）：
      `注意不能写「已使用网络搜索」动作句，但开头一句说明信息来源即可。`
      `这属于「来源指引」，允许。` `规则要求缺失项写到具体维度。`
      `写：来源主体 + 链接。不要写分级代号。`
    这些不是「在想问题」，而是模型在读提示词、复述约束；用户看到的是内部规则说明书。

    为什么要**整句**删而不是走分句清洗：分句粒度会留下「但开头一句说明信息来源即可。」
    这种半句，读起来比原文更像内部说明。
    """
    if not text or not _THINK_RULE_TALK_RE.search(text):
        return text
    kept: list[str] = []
    for part in re.split(r"(?<=[。！？\n])", text):
        if part.strip() and _THINK_RULE_TALK_RE.search(part):
            kept.append("\n" * part.count("\n"))
            continue
        kept.append(part)
    return "".join(kept)


# 行首英文从句（2026-12-09 真机）：`I can say 公开检索未取得该口径数据`。
# 同句有中文 ⇒ `_drop_english_sentences` 不删；但把英文前缀留着，用户看到的是
# 一句中英混排的残句。只删**句首**、且紧跟汉字的英文串（≥6 个字母）。
# ★ 不含数字：`Key data:2023年4月12日` 里的 2023 是业务数字，不能被当成英文前缀删掉
#   （2026-12-09 实测：删成「年4月12日」，日期整条废掉）。
_EN_PREFIX_RE = re.compile(
    r"^[ \t]*(?:[-*•]\s*)?[A-Za-z][A-Za-z'’\-,.;:!?()\[\] ]{5,}?(?=[\u4e00-\u9fff])",
    re.M)


def _drop_english_prefix(text: str) -> str:
    """删行首英文从句，但**全大写缩写放行**（UNESCO / ICH / UN 是业务专名）。"""
    if not text or not _EN_PREFIX_RE.search(text):
        return text

    def _repl(m: re.Match) -> str:
        head = m.group(0)
        if head.strip().isupper():          # UNESCO 名录里的「羌年」… ⇒ 不动
            return head
        return head[:len(head) - len(head.lstrip())]

    return _EN_PREFIX_RE.sub(_repl, text)


def _drop_english_runs(text: str, min_words: int = 5) -> str:
    """删「中英混排句里的长英文串」（≥5 个连续英文单词）。

    2026-12-09 真机思考块：`And also no 办理指引/权限 stuff.` `I can say 公开检索未取得…`
    同句有汉字 ⇒ `_drop_english_sentences` 不删；但连续 5 个英文单词绝不可能是
    中文思考里的业务术语，删掉英文串、保留汉字部分，句子立刻可读。

    与已弃用的「词级删英文」（`_strip_think_latin`）区别：只删**成串**的（≥5 词），
    单词/缩写一律放行，所以不会把 `153项 139个 (2014).` 这类句子弄碎。
    """
    if not text or not _LATIN_RUN_RE.search(text):
        return text
    pat = re.compile(r"(?:[A-Za-z][A-Za-z'’\-]*[ \t,、]+){%d,}[A-Za-z][A-Za-z'’\-]*"
                     % (min_words - 1))
    return pat.sub("", text)


def _drop_trailing_english_word(text: str) -> str:
    """删句末残留的英文单词：`…办理指引/权限 stuff.` ⇒ `…办理指引/权限。`

    长英文串删完后常在句末剩一个词（`stuff`），比原来更像乱码。
    只认「汉字/斜杠后面 + 小写英文词 + 句末」，全大写缩写（UNESCO / ICH）不动。
    """
    if not text:
        return text

    def _repl(m: re.Match) -> str:
        w = m.group(1)
        if w.isupper():
            return m.group(0)
        # 被删的词自带句点（`stuff.`）或后面紧跟汉字 ⇒ 补一个句号保住句子边界，
        # 否则 `办理指引/权限 stuff. 四川省…` 会粘成 `…权限四川省…`（实测）。
        nxt = m.string[m.end():m.end() + 1]
        if nxt in ("。", "！", "？", "\n", "，", ",", "、", "；", ";"):
            return ""
        return "。"

    return re.sub(r"(?<=[\u4e00-\u9fff/])\s+([A-Za-z][A-Za-z'’\-]{2,})[.]?"
                  r"\s*(?=[。！？\n，,、；;]|$|[\u4e00-\u9fff])", _repl, text)


def _drop_mostly_english_sentences(text: str, ratio: float = 0.6,
                                   min_letters: int = 8) -> str:
    """删「字母占绝对多数」的句子（≥60% 且字母 ≥8）。

    2026-12-09 真机（jargon Q3 思考块，3602 字里 1022 个字母）：
      `by name,itors.limit 20,国家级传承人._type_circular_info_list for`
      `perBut wait's project is a`
    这些是流式把工具名/参数切开后剩下的残片，含少量汉字 ⇒ 纯英文句判据漏网；
    但字母占比极高，用户读到的就是一串英文代码。按占比删，比按「纯英文」删更贴合观感。
    """
    if not text or not re.search(r"[A-Za-z]{4,}", text):
        return text
    kept: list[str] = []
    for part in re.split(r"(?<=[.!?。！？\n])", text):
        seg = part.strip()
        if seg:
            letters = _letter_count(seg)
            compact = len(re.sub(r"\s", "", seg))
            if letters >= min_letters and compact and letters / compact >= ratio:
                kept.append("\n" * part.count("\n"))
                continue
        kept.append(part)
    return "".join(kept)


def _drop_english_sentences(text: str, min_letters: int = 8) -> str:
    """思考块里**逐句**删纯英文句（2026-12-09 think 组真机）。

    为什么不能只做「整片判断」（`_english_only`）：模型用英文推理时会夹中文业务词，
    整片含汉字 ⇒ 一个字都不删 ⇒ 用户看到 549 个字母的英文（真机 Q1 实测）。
    逐句删能保住中文句、去掉英文句。
    """
    if not text or not re.search(r"[A-Za-z]{4,}", text):
        return text
    kept: list[str] = []
    for part in re.split(r"(?<=[.!?。！？\n])", text):
        seg = part.strip()
        if seg and not _CJK_RE.search(seg) and _letter_count(seg) >= min_letters:
            kept.append("\n" * part.count("\n"))
            continue
        kept.append(part)
    return "".join(kept)


# 句中残留的英文词串（≥3 个单词）：`published (only ... projects still at`。# 同句有中文时 `_drop_english_sentences` 不会删它，于是中英混排读不成句。
_LATIN_RUN_RE = re.compile(
    r"(?:[A-Za-z][A-Za-z'’\-]*[ \t,、]+){2,}[A-Za-z][A-Za-z'’\-]*")

# 思考通道最后的「英文清扫」：中英混排里剩下的零散英文词（`Key data:` `says` `Note`
# `Actually` `published`）逐个删掉。用户口径是「思考过程尽量用中文」，
# 这些词删掉不影响任何业务信息；**全大写缩写保留**（UNESCO / UN / ICH 是业务专名）。
#
# ★ 2026-12-09 实测后**弃用**（保留实现备查）：词级删除会把句子弄碎 ——
#   `153项 139个 (2014).` / ` 第六批国家级项目名录 ( 第六批国家级传承人 …`
#   读起来比原来夹英文更难懂。中英混排的根治手段是提示词（见 builder.py
#   `_THINK_CHINESE_RULE`），出口只做「整句纯英文删除」，不动句中词。
_THINK_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z'’\-]*(?:[ \t]+[A-Za-z][A-Za-z'’\-]*)*")


def _strip_think_latin(text: str) -> str:
    """（弃用，见 `_THINK_LATIN_RE` 注释）词级删英文会把句子弄碎。"""
    if not text or not re.search(r"[A-Za-z]", text):
        return text

    def _repl(m: re.Match) -> str:
        w = m.group(0)
        # 全大写且 ≥2 字母 ⇒ 机构/术语缩写，保留
        return w if (w.isupper() and len(w) >= 2) else ""

    return _THINK_LATIN_RE.sub(_repl, text)


def _drop_english_rule_sentences(text: str) -> str:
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


def _looks_like_query_string(quoted: str) -> bool:
    """引号里是不是「搜索引擎查询串」而不是业务名词。

    真机对照：
      `「四川 国家级非遗 各市州 数量 成都 泸州 宜宾」` → 6 个空格分隔片段 ⇒ 查询串
      `「成都 国家级非遗 多少项」`                    → 3 个片段 ⇒ 查询串
      `「羌年」`                                      → 1 个 ⇒ 业务名词，必须保留
    """
    inner = (quoted or "").strip().strip("「」“”\"'")
    if not inner:
        return False
    toks = [t for t in inner.split() if t]
    if len(toks) >= 3:
        return True
    return len(toks) >= 2 and bool(re.search(r"[A-Za-z]{3,}", inner))


# 思考块里的「检索策略 + 查询串」整句（2026-12-09 真机）：
#   `需要再尝试更针对性的搜索，例如「成都 国家级非遗 多少项」「四川 国家级非遗 各市州 排名」。`
# 分句删不掉它 —— 检索动词在前半句、引号在后半句，切开后两边都不命中。
# 所以思考通道按**整句**再扫一遍：同句里既有检索动词、又有查询串 ⇒ 整句丢。
_QUERY_HINT_RE = re.compile(r"检索|搜索|搜一下|查一下|关键词|查一查")
_QUOTED_RE = re.compile(r"[「“\"][^」”\"]{6,90}[」”\"]")


def _drop_query_sentences(text: str) -> str:
    if not text or not _QUERY_HINT_RE.search(text):
        return text
    kept: list[str] = []
    for part in re.split(r"(?<=[。！？\n])", text):
        if (_QUERY_HINT_RE.search(part)
                and any(_looks_like_query_string(m) for m in _QUOTED_RE.findall(part))):
            # 删句但留下它占的行，避免把思考块的段落结构吃掉（同 docs/123 的教训）
            kept.append("\n" * part.count("\n"))
            continue
        kept.append(part)
    return "".join(kept)


# 删掉工具名/参数后剩下的**短骨架句**（2026-12-09 真机）：
#   `但只有。生效。` `我调用 和 两次。` `参数实测只有。生效。`
# 这是把 `mcp__scfy__heritage_query(level=...)` 整段删掉留下的空壳，
# 比保留原文更难读 —— 用户看到的是「但只有。生效。」这种断句。
# 判据：整句 ≤8 字且**不含数字**（含数字的多半是业务结论，如「合计 1532」）。
_THINK_FRAGMENT_MAX = 5
_THINK_FRAGMENT_KEEP_RE = re.compile(r"\d|[一二三四五六七八九十百千万]+(?:项|人|个|条|类|批)")


def _drop_think_fragments(text: str) -> str:
    if not text:
        return text
    kept: list[str] = []
    for part in re.split(r"(?<=[。！？\n])", text):
        body = part.strip().strip("。！？，、；： ")
        if (body and len(body) <= _THINK_FRAGMENT_MAX
                and not _THINK_FRAGMENT_KEEP_RE.search(body)
                and not re.search(r"[「“]", body)):
            kept.append("\n" * part.count("\n"))
            continue
        kept.append(part)
    return "".join(kept)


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
    # 删 URL / 英文词之后常留下「先抓  和 的文章。」「中国非物质文化遗产网（）」
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"[（(]\s*[）)]", "", out)
    out = re.sub(r"[，,、；;]\s*([。！？!?])", r"\1", out)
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
    # ★ 2026-12-10：思考块不渲染 Markdown，表格源码会原样显示成一屏竖线（用户截图）。
    #   必须放在**最前面**：后面的分句清洗（按 ，。； 切）会把压扁的表格拆散，
    #   表头与分隔线一旦分到不同片段就再也认不出是表格了。
    text = drop_think_tables(text)
    # ★ 图片 URL 先抠成占位：不然下面的 `_THINK_URL_RE` 会把 `![alt](url)` 洗成 `![alt]`。
    #   占位串是 `\x00IMG0\x00`（无空格/无标点/无汉字），不会被后续任何分句或词级判据拆开。
    text, _md_images = _protect_md_images(text)
    # ★ 2026-12-09：这里**不能整句删**。真机反例：
    #   「泸州市共有 94 个市级非遗项目，数据来源：接口返回。」 一句里同时有业务数字
    #   和接口话术，整句删会把 94 一起删掉（docs/123 修过同一个坑）。
    #   所以仍走**分句**清洗（`strip_internal_jargon` 内部按 ，。； 切），
    #   删完留下的短碎片由 `_drop_think_fragments` 兜（≤5 字、无数字）。
    out = _drop_think_internal_clauses(text)
    out = strip_internal_jargon(strip_internal_rules(out))
    # 思考通道专属：裸分级代号 / URL / 连接器兜底口径 / 英文句与英文词串
    out = _BARE_GRADE_RE.sub("", out)
    out = _THINK_URL_RE.sub("", out)
    out = _THINK_DEBUG_FIELD_RE.sub("", out)
    out = _CONNECTOR_RE.sub("", out)
    # ★ 规则复述（「注意不能写…动作句」「这属于「来源指引」，允许」「不要写分级代号」）
    #   必须**先整句删**再走分句清洗：分句删除会把一句话拆成两半，剩下的半句
    #   （「但开头一句说明信息来源即可。」）比原文更像内部说明（2026-12-09 真机）。
    out = _drop_rule_talk_sentences(out)
    out = _drop_meta_plan_sentences(out)
    out = _drop_query_sentences(out)
    out = _drop_english_sentences(out)
    out = _drop_mostly_english_sentences(out)
    out = _drop_english_runs(out)
    out = _drop_trailing_english_word(out)
    out = _drop_english_prefix(out)
    out = _drop_english_rule_sentences(out)
    out = strip_delivery_meta(out)
    out = _tidy_think_residue(out)
    out = _drop_think_fragments(out)
    out = _restore_md_images(out, _md_images)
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
    # 表格暂存闸门（2026-12-10 用户截图）：思考块不渲染 Markdown，表格源码会原样显示。
    # ★ 正文通道必须关掉 —— 正文的表格要保留并交给前端渲染。
    _table_gate_on = True
    _TABLE_HOLD_MAX = 600

    def __init__(self) -> None:
        self._buf = ""
        # 纯英文片被丢弃时只补一次说明（2026-12-09）。若模型整轮用英文思考，
        # 每片都补会让思考块变成一屏重复的同一句话。
        self._en_noted = False
        # 本 sieve 是否已经吐过非空内容。说明句只在**第一片**补 ——
        # 否则它会插在句子中间（真机：`…第六批国家级传承人 （模型这一段推理用的是英文，
        # 已省略） 第五批…`），比不补更难看。
        self._emitted = False
        # 疑似表格的暂存区：确认是表格就整段丢，确认不是才放行。
        self._tbl_buf = ""
        # 已确认处于表格中：后续连续的表格行继续抑制（见 _table_gate）。
        self._in_table = False

    def _table_gate(self, seg: str) -> str:
        """表格暂存闸门。

        为什么不能直接 `_settle`：``_BOUNDARY`` 含 ``|``，表格会被切成很多片，
        逐片清洗看不到分隔线 ⇒ 永远认不出是表格，而表格源码一旦吐出去就收不回来
        （流式已推给前端）。所以疑似表格的片先压在这里，等看到分隔线再决定丢还是放。

        压住的上限是 ``_TABLE_HOLD_MAX``：超过就当普通文本放行，绝不因为拿不准而丢内容。
        """
        if not self._table_gate_on:
            return self._settle(seg)
        # ★ 抑制延续：上一段已确认是表格，后续**连续的表格行**必须继续丢。
        #   否则数据行会因为「自己这段里没有分隔线」被当成普通文本放行 ——
        #   首版实现踩过这个坑，实测表头被删了、数据行原样吐出。
        if self._in_table:
            if _looks_like_table_chunk(seg):
                return ""
            self._in_table = False          # 表格结束，恢复正常
            return self._settle(seg)
        if not self._tbl_buf and not _looks_like_table_chunk(seg):
            return self._settle(seg)
        self._tbl_buf += seg
        if _has_table_separator(self._tbl_buf):
            rest = drop_think_tables(self._tbl_buf)
            self._tbl_buf = ""
            self._in_table = True
            return self._settle(rest) if rest.strip() else ""
        if len(self._tbl_buf) >= self._TABLE_HOLD_MAX:
            out, self._tbl_buf = self._tbl_buf, ""
            return self._settle(out)
        return ""

    def _settle(self, seg: str) -> str:
        """一片攒够的文本 ⇒ 可下发文本（清洗 + 英文丢弃 + 一次性说明）。"""
        if not self._drop_english:
            # 正文通道：口径与 2026-12-06 起一致 —— **绝不因为「是英文」丢正文**
            # （用户可能本来就用英文提问，全英文答案完全正常）。只清内部术语与
            # 内部规则复述。
            return _drop_english_rule_sentences(
                strip_internal_jargon(strip_internal_rules(seg)))
        out = scrub_think_text(seg)
        # ★ 先看「清洗后还剩什么」再决定补不补说明（2026-12-09 真机 bug）：
        #   原来先判 `_english_only(seg)`，中英混排片被判英文 ⇒ 返回说明句、
        #   把这一片**已清洗好的中文内容丢掉**；下一片又有内容 ⇒ 用户看到的是
        #   「（模型这一段推理用的是英文，已省略）Key data:2023年4月12日…」——
        #   说「已省略」却还有英文，自相矛盾。
        if out:
            self._emitted = True
            return out
        if _english_only(seg, min_letters=3 if self._en_noted else 12):
            if not self._en_noted and not self._emitted:
                self._en_noted = True
                self._emitted = True
                return EN_THINK_OMITTED_NOTE
            self._en_noted = True
        return ""

    def feed(self, piece: str) -> str:
        if not piece:
            return ""
        self._buf += piece
        # ★ 表格闸门必须在**切分之前**判断：`_BOUNDARY` 含 `|`，
        #   表格行会被切成只剩 1 个竖线的片（如 `| 类别 `），切完再判据就失效了
        #   —— 首版实现踩过这个坑，实测表格片段被逐片原样吐出。
        if self._table_gate_on and (self._tbl_buf or _looks_like_table_chunk(self._buf)):
            seg, self._buf = self._buf, ""
            return self._table_gate(seg)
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
        return self._table_gate(seg)

    def finish(self) -> str:
        seg, self._buf = self._buf, ""
        out = self._table_gate(seg) if seg else ""
        if self._tbl_buf:
            # 收口时还没等到分隔线 ⇒ 不是表格（或表格没写完），照常放行，不丢内容
            tail, self._tbl_buf = self._tbl_buf, ""
            out += self._settle(tail)
        self._in_table = False
        return out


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
    # ★ 正文表格要保留并交给前端渲染，绝不能走思考通道的表格闸门。
    _table_gate_on = False


# —— 截断收口：去掉末尾写了一半的 Markdown 片段 ——

def _is_table_separator(line: str) -> bool:
    """是否为 Markdown 表格分隔行（``| --- | --- |`` / ``|---|---|``）。"""
    s = line.strip()
    return "|" in s and "-" in s and not s.strip("|-: \t")


def _is_table_row(line: str) -> bool:
    """是否为 Markdown 表格行（以 ``|`` 开头且至少两列）。"""
    s = line.strip()
    return s.startswith("|") and s.count("|") >= 2


# —— 压扁表格还原（2026-12-10 用户截图，正文表格渲染不出来）——
# 真机形态：`| 名称 | 级别 | 简介 ||---|---||---|---|| 羌族文化生态保护区 | 国家级 | …`
# 换行丢失后，行尾 `|` 与下一行行首 `|` 贴在一起变成 `||`；分隔线还可能被补了两次
# （`fix_headerless_tables` 在流式分片边界上重复补）。前端按**行**解析表格，
# 压成一行就整段当纯文本显示 ⇒ 用户看到一屏竖线。
#
# 修复是确定性的：`||` ⇒ `|\n|`（表格行必以 `|` 开头结尾，相邻两行之间必然出现 `||`），
# 外加「行尾 `|` 后紧跟一段长文字」也补换行（表格尾部接正文的情况）。
_DUP_SEP_RE = re.compile(
    r"(\|[\s:]*-{2,}[\s:|-]*\|)[ \t]*(\|[\s:]*-{2,}[\s:|-]*\|)")
_TAIL_AFTER_PIPE_RE = re.compile(r"\|(?=[^\s|][^|]{3,})")

# 表格**尾行**粘连正文（2026-12-10 用户截图）：
#   `| 白马文化生态保护实验区 | 省级 | 以白马藏族文化为核心的… |总数：7 个（…）。`
# 行尾 `|` 之后直接跟着正文。这一行管道数与表头一致，但**行尾不以 `|` 结束**，
# 前端 Markdown 解析器不认 ⇒ 整行渲染成裸竖线纯文本，表格因此少一行。
#
# ★ 为什么不能用 `^(\|.*\|)(?=[^\s|])(.+)$` 这类正则：`.*` 贪婪**回溯**时会退到
#   行中间的管道 —— `|---|---|` 被拆成 `|---|--` + `-`（分隔线直接断成两行）。
#   所以判据改为「取**最后一个**管道，看它后面有没有非空白文字」，不做回溯匹配。
def _split_stuck_tail_row(line: str) -> str:
    """把「表格尾行 + 粘连正文」拆成两行。非表格行 / 正常表格行原样返回。"""
    if not line.startswith("|"):
        return line
    idx = line.rfind("|")
    if idx <= 0:
        return line
    tail = line[idx + 1:]
    if not tail.strip():
        return line            # 行尾就是 `|`（后面只有空白）⇒ 正常表格行
    if tail[0] == "|":
        return line            # `||` 压扁形态，交给原有路径
    head = line[:idx + 1]
    if head.count("|") < 2:
        return line            # 至少两个管道才算表格行
    return head + "\n" + tail


def repair_flattened_tables(text: str) -> str:
    """把压扁成一行（含 ``||`` 行边界）的表格还原成多行，使前端能正常渲染。

    只处理**含分隔线**且**含 ``||``** 的行 —— 正常表格与普通文本逐字不变，
    绝不会把 ``a || b`` 这类与表格无关的写法拆开。

    ★ 2026-12-10 补：另有一条**独立**路径处理「表格尾行粘连正文」
    （见 `_split_stuck_tail_row`）—— 那种行**没有 `||`**，
    原入口守卫会把它整行跳过，`_TAIL_AFTER_PIPE_RE` 永远跑不到。
    """
    if not text:
        return text
    # ★ 独立路径（不受 `||` / 分隔线守卫限制）：表格尾行粘连正文。
    #   必须**先**跑 —— 拆出来的行可能让后面的 `||` 路径看到完整表格。
    _stuck_changed = False
    _pre: list[str] = []
    for line in text.split("\n"):
        _new = _split_stuck_tail_row(line)
        if _new != line:
            _stuck_changed = True
        _pre.append(_new)
    text = "\n".join(_pre)
    if "||" not in text or not _HAS_TABLE_SEP_RE.search(text):
        return text
    lines = text.split("\n")
    out: list[str] = []
    for line in lines:
        if "||" in line and _has_table_separator(line):
            # ★ 顺序不能反：必须**先拆行**再去重分隔线。反过来做的话，
            #   去重正则会把两组分隔线之间的 `||` 一起吃掉，导致分隔线与第一行数据粘在一起
            #   （首版实现实测：`|---|---| 羌族文化生态保护区 | 国家级 | …`）。
            line = line.replace("||", "|\n|")
            sub: list[str] = []
            for s in line.split("\n"):
                if sub and _is_table_separator(sub[-1]) and _is_table_separator(s):
                    continue                      # 相邻的重复分隔线只留一行
                sub.append(s)
            line = "\n".join(sub)
            line = _TAIL_AFTER_PIPE_RE.sub("|\n", line)
            # 分隔线列数必须与表头一致：截图中分隔线只有 2 列、表头 3 列
            # （`fix_headerless_tables` 按流式分片补的，列数对不上），前端会渲染失败。
            rows = line.split("\n")
            for idx, row in enumerate(rows):
                if _is_table_separator(row) and idx > 0:
                    head_cols = rows[idx - 1].count("|") - 1
                    sep_cols = row.count("|") - 1
                    if 0 < sep_cols < head_cols:
                        rows[idx] = "|" + "---|" * head_cols
                    break
            line = "\n".join(rows)
        out.append(line)
    return "\n".join(out)


# —— 跨问题措辞清洗（2026-12-10 用户截图）——
# 真机：多轮对话里问「各市州传承人数量前 10 名」，模型答的是上一轮的「工坊市州分布」，
# 开头还写「两个问题的数据都已拿到，分别作答。」—— 它把历史里的旧问题当成了本轮任务。
# 源头已加【只回答本轮问题】硬规则（builder.py）；这里是出口兜底：
# 这类措辞是「答错问题」的可观测信号，删掉至少不让用户看到「两个问题」这种明显错误。
# 只删**整句**，且只认下面这些明确信号词，宁漏勿误删。
_MULTI_QUESTION_SIGNALS = (
    "两个问题", "三个问题", "多个问题", "这两个问题", "这三个问题", "两个方面的数据",
    "分别作答", "分别回答", "先回答上一个", "先回答之前", "关于你之前问的", "关于你前面问的",
)


def drop_multi_question_preamble(text: str) -> str:
    """删除「把历史问题当本轮任务」时冒出来的跨问题措辞（整句删）。

    判据刻意保守：只有句子里出现 :data:`_MULTI_QUESTION_SIGNALS` 里的明确信号词才删，
    「两个问题」以外的正常表述（如「这个问题分两点」）一律不动。
    """
    if not text or not any(sig in text for sig in _MULTI_QUESTION_SIGNALS):
        return text
    parts = re.split(r"(?<=[。！？!?\n])", text)
    kept = [p for p in parts if not any(sig in p for sig in _MULTI_QUESTION_SIGNALS)]
    return "".join(kept)


# —— 思考通道的表格抑制（2026-12-10 用户截图）——
# 真机现象：「思考过程」块里出现一屏裸表格源码，且**全部挤在一行**：
#   `| 类别 | 数量 | 代表项目 ||---|---|| 传统技艺 | 38 | 藏族碉楼营造技艺 || ...`
# 思考块是 `textContent` 逐字渲染的（user-client thinkLiveAppend），**不渲染 Markdown**
# ⇒ 表格源码原样显示，用户看到的是一屏竖线。
# 「偶尔」是因为只有模型在思维链里列草稿表时才会出现。
# 两头都要治：源头靠提示词（_DEEP_THINK_RULE 第 8 条），出口靠这里确定性删除。

# 表格分隔线，允许与表头/数据**挤在同一行**（压扁形式 `||---|---||`）。
_HAS_TABLE_SEP_RE = re.compile(r"\|[\s:]*-{2,}[\s:|-]*\|")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _has_table_separator(text: str) -> bool:
    """文本里是否出现表格分隔线（``|---|---|``，含压扁成一行的情况）。"""
    return bool(_HAS_TABLE_SEP_RE.search(text or ""))


def _looks_like_table_chunk(seg: str) -> bool:
    """这一片是否像表格的一部分。

    判据刻意保守（宁可漏判也不误压）：必须含 ≥2 个竖线，且以竖线开头或结尾。
    单个竖线（``A|B``、正则、路径）不算，避免把正常思考压住不发。
    """
    s = (seg or "").strip()
    if s.count("|") < 2:
        return False
    return s.startswith("|") or s.endswith("|")


def drop_think_tables(text: str) -> str:
    """删除思考文本里的 Markdown 表格（表头 + 分隔线 + 数据行）。

    两种形态都处理：
      · 正常多行表格：表头行在前，删的时候要**回溯**把已加入的表头行一起删掉，
        否则会留下「只有表头没有数据」的残表；
      · 压扁成一行（真机形态）：整行都是表格，直接删整行。

    只在出现**分隔线**时才认定是表格 —— 没有分隔线的 ``| a | b |`` 可能是模型随口写的
    竖线分隔，删掉会丢信息。表格前后的正常文字一律保留。
    """
    if not text or "|" not in text:
        return text
    if not _has_table_separator(text):
        return text
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if _has_table_separator(line) or _is_table_separator(line):
            # 两种形态共用一条路径，区别只在表头在哪：
            #   · 压扁（真机形态）：表头 + 分隔线 + 数据行在同一行 ⇒ 整行删；
            #   · 正常多行：表头已经在 out 里 ⇒ 必须**回溯**删掉，否则留下只有表头的残表。
            while out and _is_table_row(out[-1]):
                out.pop()
            # ★ 压扁行里表格后面可能紧跟正常文字（真机截图：
            #   `… | 攀枝花市 | 6 |仅取得以上 4 个市州的数据，其余 17 个市州…未取得数据`）。
            #   整行删会把这句话一起丢掉 —— 取最后一个 `|` 之后的内容，汉字够多就留下。
            tail = line.rsplit("|", 1)[-1].strip()
            if len(_CJK_RE.findall(tail)) >= 6:
                out.append(tail)
            i += 1
            while i < len(lines) and (_is_table_row(lines[i])
                                      or _has_table_separator(lines[i])):
                i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


# 「以下为完整表格，」「详见下表：」——指向后续内容的引导句。
# 只认表格/列表类词：`以下是三个要点：` 不在内，避免把正常的总结句当残句删掉。
_DANGLING_LEAD_IN = re.compile(
    r"^(以下|下面|如下|详见|见下|附表|参考下表|具体见)[^。！？!?]{0,24}"
    r"(表格|列表|清单|明细|表)[^。！？!?]{0,10}$"
    # ★ 2026-12-10 八组合矩阵实测：截断后末尾剩一个「只有引导词、没有内容」的列表项
    #   （`- 可核验渠道`）。上面那条允许引导词后面再挂 ≤10 字，对
    #   「- 来源：四川省文化和旅游厅官网」这种**有内容**的行会误伤，
    #   故新增一条**严格行尾锚定**的分支：整行必须正好以这些词收尾。
    r"|(?:表格|列表|清单|明细|渠道|来源|途径|方式|办法|入口|链接|网址|地址)$"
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
    return bool(_DANGLING_LEAD_IN.search(s))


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

    # 2b) 尾部表格块**连分隔线都还没写出来** ⇒ 整块删掉。
    #    2026-12-09 真机（关闭思考，8~16 秒到点）：模型刚写完表头就被切断，页面只剩
    #
    #        四川省国家级非遗代表性项目共 153 项，按十大类分布如下：
    #        | 类别 | 数量 |
    #        （回答已简化）
    #
    #    规则 2 要求「表头 + 分隔线」才命中，这条只有表头 ⇒ 漏网。渲染出来是一行
    #    字面的 `| 类别 | 数量 |`，用户会以为表格坏了，比直接不给表更糟。
    #    判据：尾部连续表格行组成的块里**一条分隔线都没有** —— 那不是合法 Markdown
    #    表格（合法表格必然有分隔线），整块都是残片。
    _j = len(lines)
    while _j > 0 and _is_table_row(lines[_j - 1]):
        _j -= 1
    if _j < len(lines) and not any(_is_table_separator(x) for x in lines[_j:]):
        del lines[_j:]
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

    # 7) 末尾只剩「空标题」「空列表符」⇒ 删掉。
    #    2026-12-10 真机（快速模式，文化生态保护区 + 图片）：正文已经答了「共有 7 个…」，
    #    接着写「## 名录」时到点，页面以
    #
    #        四川共有 7 个文化生态保护区，其中国家级 1 个、省级 6 个。
    #        ## 名录
    #        -
    #
    #    结尾 —— 一个空标题加一个孤零零的短横，看起来像内容被吞了。标题后面没有内容
    #    就没有存在价值，列表符同理。循环处理，避免删掉标题后又露出上一个空标题。
    while lines:
        _last = lines[-1].strip()
        _is_bullet = bool(re.fullmatch(r"[-*+•]", _last) or re.fullmatch(r"\d+[.、]", _last))
        _is_heading = bool(re.match(r"^#{1,6}\s+\S", _last))
        if not (_is_bullet or _is_heading):
            break
        if _is_heading:
            # 整篇只剩标题（例如「### 传统技艺类项目数量」+ 残表）时**保留标题**：
            # 它是这轮唯一被写出来的信息，删掉就变成空回答；是否兜底交给调用方
            # 按长度判（见 nodes 里「本次生成被时限中断」那段）。
            rest = [x for x in lines[:-1]
                    if x.strip() and not re.match(r"^#{1,6}\s", x.strip())]
            if not rest:
                break
        lines.pop()
        while lines and not lines[-1].strip():
            lines.pop()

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


def _row_to_bullet(cells: list[str]) -> str:
    """残表的一行 → 一条列表项。

    ★ 2026-12-09 真机（audit-jargon 截图）：原来这里拼成 `- A ｜ B ｜ C`，
    用**全角竖线**当分隔符 —— 前端 `formatAnswer` 只认 ASCII `|`，于是界面上
    就是一屏「带竖线的纯文本」，看着像坏掉的表格（用户口径「格式乱」）。
    现在改成自然语言分隔：`- A：B（C）`，读起来是条目而不是伪表。
    """
    if not cells:
        return ""
    if len(cells) == 1:
        return "- " + cells[0]
    head = f"- {cells[0]}：{cells[1]}"
    rest = [c for c in cells[2:] if c]
    return head + (f"（{'；'.join(rest)}）" if rest else "")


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
                            out.append(_row_to_bullet(cells))
                    i = j
                    continue
            out.append(line)
            i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 跨轮重复块去重（2026-12-11 用户截图：同一段总结 + 10 条清单重复出现 3 次）
# ---------------------------------------------------------------------------
# 根因：agent 节点每轮有正文就 ``content_parts.append(round_text)``，而「未达标 ⇒ 回 agent
# 补齐」这条链会把上一轮 assistant 消息并回上下文、再让它「接着写」。模型收到「继续完成」
# 指令时的常见行为不是接着写，而是**把整篇答案重写一遍**（措辞可能略有不同）⇒
# content_parts = [首轮正文, 补齐轮重写的正文, 第二次补齐重写的正文]，用户看到同一份内容
# 出现 3 次。
#
# 为什么必须确定性去重、不能只靠提示词：补齐指令（delivery.continuation_prompt）已经写得很细，
# 模型照旧重写；流式 delta 收不回来 —— 好在前端 ``onCompleted`` 会用完成帧的 content
# **覆盖** delta 累积值（user-client/index.html），所以在 finalize 里去重能真正修好界面。
#
# 判据刻意保守（三条同时满足才删）：
#   1. 按**空行**切块，只比块级（整段/整张表/整组列表），不按行 —— 按行去重会误伤
#      「| 成都市 | 26 |」这种在不同表里合法重复的行；
#   2. 归一化后（去空白与 Markdown 修饰符）**完全相同**；
#      散文块额外允许相似度 ≥ 0.95（重写时换了几个词），**表格块只认完全相同** ——
#      两张结构相同、只有市州名和数字不同的表相似度天然很高，按近似删会丢数据；
#   3. 块长 ≥ ``min_len``（默认 40 字符）—— 「（回答已简化）」这类短块重复是正常的。
_BLOCK_NORM_RE = re.compile(r"[\s*_`#>|\-—]+")
_BLOCK_SEP_RE = re.compile(r"(\n[ \t]*\n)")


def _norm_block(block: str) -> str:
    return _BLOCK_NORM_RE.sub("", block or "").lower()


def drop_repeated_blocks(text: str, min_len: int = 40, ratio: float = 0.95) -> str:
    """删掉**重复出现**的块，只保留首次出现的那一份。

    一块都没删时原样返回（绝不改写、绝不删空）。
    """
    if not text or "\n" not in text:
        return text
    from difflib import SequenceMatcher

    parts = _BLOCK_SEP_RE.split(text)
    seen: list[tuple[str, bool]] = []          # (归一化文本, 是否表格块)
    out: list[str] = []
    dropped = 0
    for i, part in enumerate(parts):
        if i % 2 == 1:                          # 空行分隔符：原样保留
            out.append(part)
            continue
        key = _norm_block(part)
        if len(key) < min_len:
            out.append(part)
            continue
        is_table = "|" in part
        dup = False
        for prev, prev_table in seen:
            if key == prev:
                dup = True
                break
            # 近似判据只给散文块用：表格块结构相同 ≠ 内容相同
            if not is_table and not prev_table \
                    and SequenceMatcher(None, key, prev).ratio() >= ratio:
                dup = True
                break
        if dup:
            dropped += 1
            # 连同它**前面**那个空行分隔符一起删，否则会留双空行
            if out and _BLOCK_SEP_RE.fullmatch(out[-1] or ""):
                out.pop()
            continue
        seen.append((key, is_table))
        out.append(part)
    if not dropped:
        return text
    return "".join(out).strip()


# ---------------------------------------------------------------------------
# 截断残句 / 占位表格 / 举例列重复（2026-12-10 用户三张线上截图）
# ---------------------------------------------------------------------------
# 三张截图分别暴露三个**确定性**缺陷，都不是提示词能挡住的：
#
#   图1「…其余七类合计仅占。」—— 快速模式 12s 到点截断，残句留在正文里。
#       `trim_truncated_tail` 的注释明确写着「只碰表格，普通散文必须保留」，
#       于是「句子说到一半」这条路径**从来没有被处理过**。
#   图2 代表项目列 8 行全是「藏族唐卡（郎卡杰唐卡）」—— 那是**传统美术**那一行的值，
#       被复制到了所有行。本地同问句 10 行各不相同，说明是模型在生成/补齐时的
#       复制错误；`drop_repeated_blocks` 按**块**去重，表格是一整块，压根不会看单元格。
#   图3 生态保护区整张表都是「知识库暂未收录」—— 模型按规则 4 逐维度标注缺失，
#       于是把占位词渲染成了一张「看起来有数据」的表。

# 悬空词：正常句子不会以这些词收尾（介词/动词/连词，后面必须有宾语）。
_DANGLING_END_RE = re.compile(
    r"(?:仅占|占|达|为|共|约|是|有|的|和|与|及|以及|其中|包括|含|至|到|比|较|即|如|"
    r"以|按|被|把|将|对|从|向|给|让|使|合计|共计|总计|分别)$"
)
_CLAUSE_PUNCT_RE = re.compile(r"[，,。；;！？!?]")
# 表格/列表/标题/图片行不参与残句判断（另有 trim_truncated_tail 等处理）。
_STRUCTURAL_LINE_RE = re.compile(r"^\s*(?:[|\-*>]|#{1,6}\s|!\[|\d+[.、)]|\s*$)")
# 占位词：模型按「缺失项怎么写」规则标注的缺失状态，以及常见的空值写法。
_PLACEHOLDER_CELL_RE = re.compile(
    r"^(?:知识库暂未收录|当前检索未返回相关内容|暂未收录|未收录|暂无|暂缺|缺失|"
    r"无法提供|未提供|待补充|未知|—|--|－|-|无|N/A|n/a|null|None)$"
)
# 「举例列」表头：这一列的语义就是「每行各举一个不同的例子」，全列相同即为错乱。
_EXAMPLE_HEADER_RE = re.compile(r"代表|示例|举例|范例|样例")
# 收口时由 nodes.py 追加的截断标注（快速模式 / 深度模式各一句）。
# 它们**不是模型写的句子**，残句判断必须跳过它们去看真正的最后一行散文 ——
# 否则「（回答已简化）」这行会被当成正文末行，判据全跑在它上面。
_TRUNCATION_NOTE_RE = re.compile(
    r"^（(?:回答已简化|已到思考时限，以下为已生成内容)）$")

# —— 「半个词」尾巴（2026-12-11 用户要求修掉上轮遗留缺陷）——
# 真机形态：「…以及各市州文旅局的分」—— 截断点落在**词中间**，末字「分」只是
# 「分项统计」的前半个字。`trim_dangling_sentence` 的悬空词表只认整词（占/达/为/共…），
# 单字一律放过，于是这半个词原样交给用户。
#
# 判据刻意收得很窄（三条同时成立才删），因为误伤代价高于漏删代价：
#   ① **全文确实带截断标注** —— 只有确定被墙钟打断时才判，正常结尾一律不碰；
#   ② 末行以「的/之 + 单个汉字」收尾 —— 「的」后面必然跟着名词，单字是词首的概率极高；
#   ③ 该单字不在下面的白名单里 —— 这些字能独立跟在「的」后面成词（的核心/的目的/的体系），
#      删掉就是把完整结尾削掉。白名单宁可多收：漏删只是留半个词，误删是丢正确内容。
_OK_SINGLE_NOUN_AFTER_DE = set(
    "核心目处间时地人事物类型级段步点面线体系态度率值期季年月周日旬批轮次层端")


def trim_dangling_word(text: str) -> str:
    """删掉截断造成的「的/之 + 半个词」尾巴（「…以及各市州文旅局的分」⇒ 去掉「的分」）。

    只在**确认被截断**（末尾有我们追加的截断标注）时生效，且只削最后两个字，
    绝不整行删 —— 这一轮的数据（表格、前面几句）一律保留。
    """
    if not text:
        return text
    s = text.rstrip()
    if not s:
        return text
    lines = s.split("\n")
    # ① 必须有截断标注，且标注就在最末尾（nodes.py 收口时追加）
    if not _TRUNCATION_NOTE_RE.match(lines[-1].strip()):
        return text
    idx = len(lines) - 2
    while idx >= 0 and not lines[idx].strip():
        idx -= 1
    if idx < 0:
        return text
    line = lines[idx].rstrip()
    if _STRUCTURAL_LINE_RE.match(line) or len(line) < 3:
        return text
    head, last = line[-2], line[-1]
    # ② 末两字是「的/之 + 单个汉字」
    if head not in "的之" or not ("\u4e00" <= last <= "\u9fff"):
        return text
    # ③ 该单字不能独立成词
    if last in _OK_SINGLE_NOUN_AFTER_DE:
        return text
    stripped = line[:-2].rstrip()
    out = lines[:idx] + ([stripped] if stripped else []) + lines[idx + 1:]
    return "\n".join(out)


def trim_dangling_sentence(text: str, max_rounds: int = 3) -> str:
    """删掉末尾被墙钟截断的**悬空分句**（「…其余七类合计仅占。」）。

    只删「最后一个分句以悬空词收尾」的情况，最多删 ``max_rounds`` 个分句，
    删到不悬空就停 —— 刻意不做「末尾没句号就整段删」那种激进处理：
    「达 56%（分母：已归类工坊 100 个）」虽然后面没句号，但它本身是完整的，
    删掉等于把最有价值的数据一起丢掉。

    表格行、列表项、标题、图片行一律不碰。

    ★ 2026-12-10 重大修正（用户手机端截图「关闭思考 → 回答已简化 + 生成不完整」）：
      旧实现在**整篇文本**里找最后一个分句标点（``_CLAUSE_PUNCT_RE.finditer(s)``），
      于是「最后一个标点之后的 tail」可能**横跨整张表格 + 截断标注**。
      只要 tail 里出现一个顿号（表格里「传统体育、游艺与杂技」这种类别名很常见），
      就命中「列举没写完」判据 ⇒ ``s = s[:cut]`` 把**整张表连同标注一起删掉**。
      实测 240 字 → 59 字；线上真机 2338 字 → 76 字（只剩一句「下表为第 1 页 100 条」）。
      而这个灾难**只在有截断标注时发生**：没有标注时末行是表格行，
      ``_STRUCTURAL_LINE_RE`` 会直接 break，判据根本跑不到。
      —— 也就是说「回答已简化」这行字，正是把整张表删掉的那个开关。

      现在：**只在最后一行散文内部**找分句边界，绝不跨行、绝不跨表格。
    """
    if not text:
        return text
    s = text.rstrip()
    if not s:
        return text
    lines = s.split("\n")

    # 1) 从末尾往上跳过空行与我们自己追加的截断标注，定位「真正的最后一行」。
    idx = len(lines) - 1
    while idx >= 0:
        _cur = lines[idx].strip()
        if not _cur or _TRUNCATION_NOTE_RE.match(_cur):
            idx -= 1
            continue
        break
    if idx < 0:
        return text
    # 结构性行（表格/列表/标题/图片/空行）：不是散文，交给别的清洗处理。
    if _STRUCTURAL_LINE_RE.match(lines[idx]):
        return text

    # 2) 分句边界只在**这一行里**找 —— 跨行/跨表格一律不删。
    seg = lines[idx].rstrip()
    changed = False
    for _ in range(max_rounds):
        if not seg:
            break
        marks = list(_CLAUSE_PUNCT_RE.finditer(seg))
        if not marks:
            if _DANGLING_END_RE.search(seg):
                seg, changed = "", True
            break
        cut = marks[-1].start()
        tail = seg[cut + 1:].strip()
        if tail:
            # 最后一个标点之后还有内容：只有它以悬空词收尾才删
            if _DANGLING_END_RE.search(tail):
                seg, changed = seg[:cut].rstrip(), True
                continue
            # 或者它是**列举片段**（「传统美术、民俗」）—— 顿号说明后面还有同类项没写完。
            # 「达 56%（分母：已归类工坊 100 个）」不含顿号，是完整分句，必须保留。
            if "、" in tail:
                seg, changed = seg[:cut].rstrip(), True
                continue
            break
        # 标点就是末尾：检查这一分句本身是否悬空
        prev = marks[-2].end() if len(marks) >= 2 else 0
        piece = seg[prev:cut].strip()
        if piece and _DANGLING_END_RE.search(piece):
            seg, changed = seg[:prev].rstrip(), True
            continue
        # 末尾分句是**列举片段**（「传统美术、民俗，」）—— 顿号说明后面还有同类项没写完。
        # 「成都、绵阳、宜宾三地合计 94 项。」虽然也含顿号，但它以句号收尾 ⇒ 上一条
        # 分支已经把 cut 停在这里且它是**完整句**，故这一条只在「分句本身没写完」时生效：
        # 判据是末尾标点不是句末标点（，、；），即句子还没收尾。
        if piece and "、" in piece and seg[cut] in "，,、；;":
            seg, changed = seg[:prev].rstrip(), True
            continue
        # 以顿号收尾 = 列举没写完（「传统美术、」）
        if seg[cut] == "、":
            seg, changed = seg[:cut].rstrip(), True
            continue
        break
    if not changed:
        return text
    # 删掉悬空分句后末尾可能留下孤立的分句标点（「…100 个），」）⇒ 一并清掉
    seg = seg.rstrip().rstrip("，,、；;").rstrip()

    head = lines[:idx]
    tail_lines = lines[idx + 1:]
    if not seg:
        # 整行都被删掉了：连同它前面的空行一起去掉，避免在标注前留一段空白
        while head and not head[-1].strip():
            head.pop()
    return "\n".join(head + ([seg] if seg else []) + tail_lines)


def _split_table_rows(lines: list[str]) -> list[list[list[str]]]:
    """把正文里的表格切成若干张，每张给「表头 + 数据行」的单元格二维数组。"""
    tables: list[list[list[str]]] = []
    cur: list[list[str]] = []
    for line in lines:
        st = line.strip()
        if _is_table_row(st):
            cells = [c.strip() for c in st.strip("|").split("|")]
            if not _is_table_separator(st):
                cur.append(cells)
        else:
            if cur:
                tables.append(cur)
                cur = []
    if cur:
        tables.append(cur)
    return tables


def drop_placeholder_table(text: str) -> str:
    """整张表的数据行**全是占位词** ⇒ 删掉这张表（图3：生态保护区全是「知识库暂未收录」）。

    保留表前的引导句与表后的说明；只删表格本身。判据刻意严：必须**每一行每一格**
    都是占位词才删 —— 只要有一格是真数据，这张表就有价值。
    """
    if not text or "|" not in text:
        return text
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    dropped = 0
    while i < len(lines):
        if not _is_table_row(lines[i].strip()):
            out.append(lines[i])
            i += 1
            continue
        j = i
        block: list[str] = []
        while j < len(lines) and _is_table_row(lines[j].strip()):
            block.append(lines[j])
            j += 1
        rows = [r for r in _split_table_rows(block)]
        data_rows = [r for t in rows for r in t[1:]]      # 跳过表头
        if data_rows and all(
                cell and _PLACEHOLDER_CELL_RE.match(cell)
                for row in data_rows for cell in row):
            dropped += 1
            i = j
            continue
        out.extend(block)
        i = j
    if not dropped:
        return text
    return "\n".join(out).strip()


def drop_constant_example_column(text: str) -> str:
    """「代表/示例」列**全列同值** ⇒ 删掉该列（图2：8 行代表项目全是「藏族唐卡」）。

    这一列的语义就是「每行各举一个不同的例子」，全列相同只有一个解释：模型把某一行的
    值复制到了所有行 —— 用户看到的是**假数据**，比没有这一列严重得多。

    判据（三条同时满足才删，保守优先）：
      1. 表头含 代表/示例/举例/范例/样例；
      2. 数据行 ≥3 行，且该列所有值**完全相同**、非空、长度 ≥2；
      3. 该列不是表格的最后一列时也不豁免 —— 位置不构成语义。
    删列后在表外补一句说明，让用户知道「这一列没拿到可信数据」而不是以为本来就没有。
    """
    if not text or "|" not in text:
        return text
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    note = ""
    while i < len(lines):
        st = lines[i].strip()
        if not _is_table_row(st):
            out.append(lines[i])
            i += 1
            continue
        j = i
        block: list[str] = []
        while j < len(lines) and _is_table_row(lines[j].strip()):
            block.append(lines[j])
            j += 1
        rows = _split_table_rows(block)
        header = rows[0][0] if rows and rows[0] else []
        data = [r for t in rows for r in t[1:]]
        drop_idx = -1
        if header and len(data) >= 3:
            for idx, name in enumerate(header):
                if not _EXAMPLE_HEADER_RE.search(name or ""):
                    continue
                vals = [r[idx] for r in data if len(r) > idx and r[idx]]
                if len(vals) == len(data) and len(set(vals)) == 1 and len(vals[0]) >= 2:
                    drop_idx = idx
                    break
        if drop_idx < 0:
            out.extend(block)
            i = j
            continue
        for r_i, line in enumerate(block):
            if _is_table_separator(line.strip()):
                out.append(line)
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            kept = [c for k, c in enumerate(cells) if k != drop_idx]
            out.append("| " + " | ".join(kept) + " |")
        if not note:
            note = ("\n\n说明：原表的「%s」列各行取值完全相同，判定为生成错误（同一示例被"
                    "复制到所有行），已整列移除以免误导。" % header[drop_idx])
        i = j
    if not note:
        return text
    return ("\n".join(out).rstrip() + note)


# ---------------------------------------------------------------------------
# 自我纠正痕迹（2026-12-10 八组合矩阵实测）
# ---------------------------------------------------------------------------
# 真机形态（思考关·知识库开·连接器开）：占比列出现
#
#     | 乐山市 | 78 | 7.8%→5.1% |
#
# 模型先写 7.8%、随即改成 5.1%，两个值都被留在同一个单元格里。按 78/1532 = 5.09%
# 可知 5.1% 才是对的 —— 也就是说**错的那个值和箭头一起被端给了用户**。
#
# 为什么只认「两侧都是百分比」：正文/表格里 `A→B` 有大量合法用法
# （`成都→重庆` 是路线、`2010→2020` 是区间、`请求→响应` 是流程）。
# 两侧同带 % 且紧贴箭头，是「同一个量被改写」几乎唯一的形态，误伤面极小。
_SELF_FIX_CELL_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*%\s*(?:→|->|⇒|=>)\s*(\d+(?:\.\d+)?)\s*%\s*$")


def drop_self_correction_arrows(text: str) -> str:
    """表格单元格里 `7.8%→5.1%` 这种自我纠正痕迹 ⇒ 只保留后者（纠正后的值）。

    只处理**整格就是「百分比→百分比」**的单元格，其余一律不动（见上面注释）。
    """
    if not text or "→" not in text and "->" not in text and "⇒" not in text and "=>" not in text:
        return text
    lines = text.split("\n")
    changed = False
    for i, line in enumerate(lines):
        st = line.strip()
        if not _is_table_row(st) or _is_table_separator(st):
            continue
        cells = [c.strip() for c in st.strip("|").split("|")]
        hit = False
        for k, cell in enumerate(cells):
            m = _SELF_FIX_CELL_RE.match(cell)
            if m:
                cells[k] = f"{m.group(2)}%"
                hit = True
        if hit:
            lines[i] = "| " + " | ".join(cells) + " |"
            changed = True
    return "\n".join(lines) if changed else text
