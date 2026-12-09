# -*- coding: utf-8 -*-
"""真实用户对话修复复验 · 分组截图（2026-12-09）。

用户口径：「这几轮的对话修复情况进行修复，然后多启动几个 agent 进行真实的用户进行截图的测试」。

本脚本**只跑一组**，由不同 agent 并行各跑一组（互不共享会话/目录），
避免「一个脚本串行跑九轮、半小时才出结果」。

每组判据都来自**真机 DOM**（不读后端日志、不做同源推断，铁律 7/12）：
  A1 正文换行数 ≥ 8（docs/123 的「整篇被压成一行」）
  A2 正文无分级代号（`L1`/`L2`/`（L1｜…）`/`L1级权威`，docs/123）
  A3 正文无内部术语（接口/数据源/mcp__/schema/字段名/检索词回显）
  A4 正文无内部状态说明（本轮未完成/未决项/当前状态/下一步可行）
  A5 表格都有表头（不出现以 `|---|` 开头的表格块，docs/123）
  A6 思考块非空时全中文（字母占比 ≤ 15%，docs/125）
  A7 思考块无内部术语（docs/125）
  A8 思考块有「用时 N 秒」（docs/124）

用法：
  agent/.venv/Scripts/python.exe scripts/_shot_dialog_fix_audit.py --group think
  agent/.venv/Scripts/python.exe scripts/_shot_dialog_fix_audit.py --group format
  agent/.venv/Scripts/python.exe scripts/_shot_dialog_fix_audit.py --group jargon
产物：
  docs/screenshots/dialog-fix-audit-2026-12-09/<group>/*.png
  docs/screenshots/dialog-fix-audit-2026-12-09/<group>/report.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:5181"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
OUTROOT = ROOT / "docs" / "screenshots" / "dialog-fix-audit-2026-12-09"

# 三组各 3 个真实问句。刻意覆盖不同链路：
#   think  —— 需要多轮检索、能逼出思考块与过程叙述
#   format —— 数据/统计类，最容易被压平、最容易出无表头表格
#   jargon —— 取数类，最容易冒出「接口只返回了 N 条」「检索词为：…」
GROUPS: dict[str, list[str]] = {
    "think": [
        "四川省国家级非遗代表性项目一共有多少个？给我一个总数和口径说明",
        "成都和绵阳的非遗项目数量对比一下，谁多",
        "我想了解羌年这个非遗项目，它是什么级别的，在哪儿",
    ],
    "format": [
        "按市州列出四川省国家级非遗项目的数量分布",
        "四川非遗分几大类？每类各有多少项，做个汇总表",
        "把四川省非遗代表性传承人按级别统计一下数量",
    ],
    "jargon": [
        "四川省有多少个非遗工坊？在哪些市州",
        "帮我查一下四川省级非遗项目的总数",
        "四川省有哪些国家级非遗代表性传承人？列举5位",
    ],
}

GRADE_RE = re.compile(r"(?<![A-Za-z0-9])L[1-4]\s*级|（\s*L[1-4]\s*[｜|、）)]|\(\s*L[1-4]\s*[|｜]")
# 2026-12-09 补洞（audit-format 实测漏检）：原来只有 接口/数据源/mcp__/schema，
# 漏掉了「连接器 / 租户 / 工具 / 数据库 / 知识库 / 已使用网络搜索」这些同样属后台的词。
# ★ 2026-12-09 口径细分（不是放宽，是纠偏）：
#   · 「四川非遗数据库」是**数据来源名**（跟「中国非物质文化遗产网」同级，用户可见）；
#     真正该拦的是**工具代号/接口话术**：`scfy`、`mcp__`、`接口`、`工具返回`。
#     故「数据库」不整词拦，只拦「数据库（scfy）」这类带代号的形态（见 DB_CODE_RE）。
#   · 「公开检索未取得…」是**如实说明**，不是内部术语 ⇒ 不拦；
#     该拦的是动作句「以下内容来自公开检索」。
INTERNAL_WORDS = ("接口", "数据源", "mcp__", "schema", "Schema", "工具返回",
                  "工具调用", "检索词为", "检索关键词", "上游服务",
                  "连接器", "租户", "知识库", "已使用网络搜索",
                  "兜底模式", "联网兜底", "工具",
                  "以下内容来自", "已使用网络", "scfy")
# 数据来源名后面挂工具代号：`四川非遗数据库（scfy）` ⇒ 只认这种形态
DB_CODE_RE = re.compile(r"数据库\s*[（(]\s*[A-Za-z0-9_]+\s*[)）]")
# 思考块里**琢磨提示词**的话（2026-12-09 audit-jargon / audit-think 实测）：
#   「注意不能写「已使用网络搜索」动作句」「这属于「来源指引」，允许」「不要写分级代号」
#   「规则说 L1 是政府官网」「注意规则：禁止拼凑」「（规则允许对缺失项给权威获取渠道）」
#   「我已经用了两轮共5次」「每轮最多 3 次」
THINK_META_WORDS = ("规则要求", "按规则", "提示词", "系统提示", "动作句",
                    "允许", "不要写", "不能写", "不得写", "这属于",
                    "规则说", "注意规则", "禁止拼凑", "每轮最多", "已用了")
# R1 规则复述（audit-think 口径：基线 5 处，目标 0）
THINK_RULE_RE = re.compile(
    r"规则(?:说|要求|允许|禁止|不允|规定)|提示词|系统提示|"
    r"(?:不|只)允许|不要写|不能写|不得写|注意规则|每轮最多|已(?:经)?用了[^，。；]{0,6}(?:轮|次)")
# R2 URL 残形：`https:` 后面不是 `//` 就算残形（含 `https:province=四川`）
THINK_URL_RESIDUE_RE = re.compile(r"https?:(?!//)[^\s]{0,40}|https?://[^\s，。；）)]+")
# R3 连续英文单词 ≥5（`And also no 办理指引/权限 stuff.`）
THINK_EN_RUN_RE = re.compile(r"(?:[A-Za-z][A-Za-z'\-]*[ \t]+){4,}[A-Za-z][A-Za-z'\-]*")
# R4 占位说明后紧跟英文（说明句成谎）
THINK_PLACEHOLDER = "模型这一段推理用的是英文，已省略"
# R5 草稿骨架：`## 已核实/无法确认` / `- links` / 独行 `table`
THINK_DRAFT_RE = re.compile(
    r"(?m)^[ \t]*#{1,6}\s*已核实|^[ \t]*[-*•]\s*links?\s*$|^[ \t]*table\s*$|^[ \t]*表格[ \t]*[:：]?[ \t]*$")
UNFINISHED = ("本轮未完成", "本轮回答不完整", "未决项", "当前状态", "下一步可行路径",
              "完成状态", "已覆盖的需求", "完成依据")


def headerless_tables(text: str) -> int:
    """数「以分隔线开头的表格块」+「伪表」。

    两类都要数（2026-12-09 两轮实测）：
      ① 模型跳过表头直接写 `|---|` ⇒ 界面上是无表头的表格；
      ② 伪表：用全角竖线 `｜` 拼的「表格」（`- A ｜ B ｜ C`）—— 前端 `formatAnswer`
         只认 ASCII `|`，这类在界面上就是**一屏带竖线的纯文本**。
    判据不能只看分隔线形态：audit-jargon 现场那三行伪表每格都有文字，
    旧判据（`set(去掉竖线) <= set("-:")`）永远匹配不到 ⇒ 假绿。
    """
    n = 0
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        is_sep = all(c and set(c) <= set("-: ") for c in cells)
        if not is_sep:
            continue
        prev = lines[i - 1].strip() if i > 0 else ""
        if not prev.startswith("|"):
            n += 1
    # 伪表：一行里出现 ≥2 个竖线（半角或全角），且竖线之间是**文字**而不是分隔符。
    # 例：`- 成都市 ｜ 川A、川G ｜ 2093.8`、`成都 | 川A | 2093.8`（不在表格块里）
    for ln in lines:
        s = ln.strip()
        if s.startswith("|"):
            continue                      # 已在上面按表格块判定
        for sep in ("｜", "|"):
            if s.count(sep) >= 2:
                cells = [c.strip() for c in s.split(sep)]
                if sum(1 for c in cells if c) >= 2:
                    n += 1
                    break
    return n


def cjk_stats(text: str) -> tuple[int, int]:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return cjk, latin


def shot(page, path: Path, label: str) -> bool:
    try:
        page.screenshot(path=str(path))
        print(f"  ✓ 截图 {label} -> {path.name}", flush=True)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  ✗ 截图 {label} 失败: {str(exc)[:120]}", flush=True)
        return False


def read_state(page) -> dict:
    return page.evaluate("""() => {
        // OA 形态气泡是 `.bub.ai`，正文包在 `.ans-body` 里（index.html:9188-9197）；
        // 经典形态是 `.bubble.ans`。两种都取，避免「界面有字、脚本读 0」。
        const bubs = document.querySelectorAll('.bub.ai, .bubble.ans');
        const last = bubs.length ? bubs[bubs.length - 1] : null;
        const bodyEl = last ? (last.querySelector('.ans-body') || last) : null;
        // ★ 正文里要**剔除思考块**：OA 形态下 details[data-think-live] 与 .ans-body 同在
        //   .tx 内，直接取 innerText 会把「思考过程 用时 N 秒 …」算进正文长度/换行，
        //   判据全被污染（2026-12-09 实测：正文 204 字里 190 字是思考）。
        let clean = '';
        if (bodyEl) {
            // ★ 不能 clone 后取 innerText：detached 节点没有布局信息，innerText 退化成
            //   textContent（换行全丢）—— 2026-12-09 实测「正文 1684 字 / 换行 0」，
            //   而截图里标题、列表、加粗都正常。改为**临时隐藏**思考块再取 innerText。
            const thinks = bodyEl.querySelectorAll('details[data-think-live], .think-live');
            const prev = [];
            thinks.forEach((e, i) => { prev.push(e.style.display); e.style.display = 'none'; });
            clean = bodyEl.innerText || '';
            thinks.forEach((e, i) => { e.style.display = prev[i] || ''; });
        }
        const thinks = document.querySelectorAll('details[data-think-live] .think-body');
        const t = thinks.length ? thinks[thinks.length - 1] : null;
        const sums = document.querySelectorAll('details[data-think-live] summary');
        const s = sums.length ? sums[sums.length - 1] : null;
        const dock = document.getElementById('oaDockList');
        const chip = document.getElementById('oaThinkChipText');
        return {
          answer: clean,
          answerHtml: bodyEl ? (bodyEl.innerHTML || '') : '',
          // ★ 2026-12-09 audit-jargon 实测：收口后思考块会**自动折叠**
          //   （`el.removeAttribute('open')`），此时 `.think-body` 的 innerText 为 ''
          //   ⇒ think_len=0 ⇒ A6/A7/A8 全部空跑判绿（假绿）。textContent 不依赖布局，
          //   折叠后照样能读到，所以这里必须回落。
          think: t ? (t.innerText || t.textContent || '') : '',
          thinkSummary: s ? (s.innerText || '') : '',
          thinkOpen: t ? !!t.closest('details').open : false,
          thinkOn: chip ? (chip.innerText || '').indexOf('开') >= 0 : null,
          dockLen: dock ? (dock.innerText || '').length : 0
        };
    }""")


def ensure_think_on(page) -> bool:
    """把对话级「思考」开关打开（OA 形态是 #oaThinkChip，默认是关的）。

    不打开就永远测不到思考通道：快速模式 8 秒截断，数据类问句直接落到
    「本次生成被时限中断，没有产出可用内容」（真机 2026-12-09 实测）。
    """
    try:
        on = page.evaluate(
            "() => { const t = document.getElementById('oaThinkChipText');"
            " return t ? (t.innerText || '').indexOf('开') >= 0 : null; }")
        if on is False:
            page.evaluate("() => toggleThinkMode()")
            page.wait_for_timeout(600)
            on = page.evaluate(
                "() => { const t = document.getElementById('oaThinkChipText');"
                " return t ? (t.innerText || '').indexOf('开') >= 0 : null; }")
        return bool(on)
    except Exception:
        return False


def is_busy(page) -> bool:
    """本轮是否还在生成 —— 看气泡右下角的「停止生成」按钮。

    `window.S` / `oaNewChat` 这些都在 index.html 的 IIFE 里，`page.evaluate` 的全局
    作用域**取不到**（`typeof S === 'undefined'`）。所以不能用 `S.busy`。
    可靠的外部信号是 `.bub-stop`（index.html:15763 生成时 append，finally 摘掉）。
    """
    try:
        return bool(page.evaluate("() => !!document.querySelector('.bub-stop')"))
    except Exception:
        return False


def wait_done(page, timeout_s: int = 240) -> None:
    """等本轮真正收口：先等它开始（`.bub-stop` 出现），再等它消失。

    只靠「文本长度连续几次不变」会误判 —— 工具轮之间本来就有几秒不动，
    于是下一轮切会话时上一轮还在跑，问句落进上一条会话（2026-12-09 真机串台）。
    """
    waited = 0.0
    for _ in range(40):          # 最多等 20s 让它开始
        page.wait_for_timeout(500)
        waited += 0.5
        if is_busy(page):
            break
    while waited < timeout_s:
        page.wait_for_timeout(1000)
        waited += 1.0
        if not is_busy(page):
            page.wait_for_timeout(1200)   # 收口后还有一帧排版/补发
            return


def fresh_chat(page) -> bool:
    """开一条**确实空**的新会话；返回是否成功。

    入口用抽屉里的「新对话」项 `#odNewChat`（index.html:4127），不用 `oaNewChat()` ——
    后者在 IIFE 内，全局作用域调不到（`oaNewChat is not defined`）。
    校验用**对话坞文本长度归零**，不能用子节点数：首页欢迎卡/数字人卡片也会往里塞节点。
    """
    for _ in range(6):
        try:
            page.evaluate("() => { const b = document.getElementById('odNewChat');"
                          " if (b) b.click(); }")
            page.wait_for_timeout(1200)
            n = page.evaluate("() => { const d = document.getElementById('oaDockList');"
                              " return d ? (d.innerText || '').trim().length : -1; }")
            if n == 0 and not is_busy(page):
                return True
        except Exception:
            pass
        page.wait_for_timeout(1500)
    return False


def run_group(group: str, user: str, pwd: str) -> int:
    questions = GROUPS[group]
    out = OUTROOT / group
    out.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    fails: list[str] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 430, "height": 932},
                                  device_scale_factor=2, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        page.goto(BASE + "/", wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        page.fill("#lgUser", user)
        page.fill("#lgPass", pwd)
        page.click("#lgBtn")
        page.wait_for_timeout(4000)
        # ★ 语义别搞反：body.auth 是**已登录**（index.html:11654 登录成功后 add('auth')，
        #   5129 退出时 remove）。`_shot_h5_feature_audit.py` 里 `if not contains('auth')`
        #   才是失败分支 —— 这里照抄那个方向。
        if not page.evaluate("() => document.body.classList.contains('auth')"):
            try:
                msg = page.locator("#lgErr").inner_text()
            except Exception:
                msg = "(读不到 #lgErr)"
            print(f"✗ 登录失败：{msg}", flush=True)
            shot(page, out / "00-login-failed.png", "登录失败")
            browser.close()
            return 2
        print(f"✓ 登录成功 {user}（组 {group}）", flush=True)
        page.evaluate("oaSetMode('oa')")
        page.wait_for_timeout(1800)
        think_on = ensure_think_on(page)
        print(f"  思考开关：{'开' if think_on else '关（思考通道无法验收）'}", flush=True)

        for i, q in enumerate(questions, 1):
            print(f"\n[{group} {i}/{len(questions)}] {q}", flush=True)
            if not fresh_chat(page):
                print("  ⚠ 新会话没开起来（上一轮可能还在跑）⇒ 本轮作废，换一条重试", flush=True)
                if not fresh_chat(page):
                    rows.append({"q": q, "error": "新会话无法开启（S.busy 未释放）"})
                    fails.append(f"A0-Q{i} 新会话无法开启，本轮未测到")
                    continue
            # 新会话可能把开关复位（对话级开关按会话存），每轮再确认一次
            ensure_think_on(page)
            page.evaluate("""(q) => {
                const t = document.getElementById('oaInput');
                t.value = q;
                t.dispatchEvent(new Event('input', { bubbles: true }));
                oaSend();
            }""", q)

            # 思考块是流式长的：先等到有字就截一张，再等收口
            think_shot = False
            for _ in range(24):
                page.wait_for_timeout(1000)
                st = read_state(page)
                if st["think"].strip():
                    shot(page, out / f"{i:02d}a-thinking.png", f"Q{i} 思考中")
                    think_shot = True
                    break
            if not think_shot:
                shot(page, out / f"{i:02d}a-thinking.png", f"Q{i} 无思考块")

            wait_done(page)
            page.wait_for_timeout(1200)
            st = read_state(page)
            # 收口后默认折叠思考块：先截「正文」一张（把最后一个 AI 气泡滚进视口，
            # 否则思考块一展开就把正文顶出屏幕，截图里看不到答案 —— 真机踩过），
            # 再展开思考块截「思考+用时」一张。
            try:
                page.evaluate("""() => {
                    const ds = document.querySelectorAll('details[data-think-live]');
                    if (ds.length) ds[ds.length - 1].open = false;
                    const bs = document.querySelectorAll('.bub.ai, .bubble.ans');
                    const last = bs.length ? bs[bs.length - 1] : null;
                    if (last) last.scrollIntoView({block: 'start'});
                }""")
                page.wait_for_timeout(600)
            except Exception:
                pass
            shot(page, out / f"{i:02d}b-answer.png", f"Q{i} 正文")
            try:
                page.evaluate("""() => {
                    const ds = document.querySelectorAll('details[data-think-live]');
                    if (ds.length) ds[ds.length - 1].open = true;
                    const ts = document.querySelectorAll('details[data-think-live]');
                    if (ts.length) ts[ts.length - 1].scrollIntoView({block: 'start'});
                }""")
                page.wait_for_timeout(600)
            except Exception:
                pass
            shot(page, out / f"{i:02d}c-think.png", f"Q{i} 思考块")

            ans, think = st["answer"], st["think"]
            # ★ 额度墙（2026-12-09 实测）：`zhangsan` 的 tenant_quota 已打穿
            #   （used 2,805,071 / quota 2,802,382），任何提问都返回「词元额度已用完」。
            #   这不是格式缺陷，混进 fails 会把「额度问题」误报成「回答被压平」。
            if re.search(r"额度已用完|额度不足|QUOTA", ans or ""):
                print("  ⚠ 命中额度墙 ⇒ 本轮标记 skipped（换账号再测）", flush=True)
                rows.append({"q": q, "skipped": "quota"})
                continue
            cjk, latin = cjk_stats(think)
            # 纯英文句占比：比「字母总数」更贴近用户感受 —— 中英混排句里夹几个英文词
            # 不影响阅读，整句英文才是「一屏英文」（2026-12-09 audit-think 反馈）。
            eng_chars = sum(len(p) for p in re.split(r"(?<=[.!?。！？\n])", think)
                            if p.strip() and not re.search(r"[\u4e00-\u9fff]", p)
                            and len(re.findall(r"[A-Za-z]", p)) >= 8)
            row = {
                "q": q,
                "answer_len": len(ans),
                "answer_newlines": ans.count("\n"),
                "answer_head": ans[:160],
                "think_len": len(think),
                "think_text": think,
                "think_summary": st["thinkSummary"],
                "think_cjk": cjk,
                "think_latin": latin,
                "think_english_sent_ratio": round(eng_chars / max(len(think), 1), 3),
                "answer_has_think": "思考过程" in ans or "用时" in ans[:40],
                "grade_hits": GRADE_RE.findall(ans),
                "internal_hits": ([w for w in INTERNAL_WORDS if w in ans]
                                  + (["数据库（工具代号）"] if DB_CODE_RE.search(ans) else [])),
                "unfinished_hits": [w for w in UNFINISHED if w in ans],
                "headerless_tables": headerless_tables(ans),
                "think_internal_hits": [w for w in (INTERNAL_WORDS + THINK_META_WORDS)
                                        if w in think],
                "think_has_time": bool(re.search(r"用时\s*\d", st["thinkSummary"] or "")),
            }
            rows.append(row)
            print(f"  正文 {row['answer_len']} 字 / 换行 {row['answer_newlines']} / "
                  f"思考 {row['think_len']} 字（汉字 {cjk} 字母 {latin}）", flush=True)
            print(f"  分级 {row['grade_hits']} 内部词 {row['internal_hits']} "
                  f"状态说明 {row['unfinished_hits']} 无表头表格 {row['headerless_tables']}", flush=True)

        browser.close()

    # ---- 汇总判据 ----
    for i, r in enumerate(rows, 1):
        if r.get("error") or r.get("skipped"):
            continue
        if r["answer_has_think"]:
            # 硬断言：正文里不许混进思考块（2026-12-09 实测污染过全部判据）
            fails.append(f"A0-Q{i} 正文混入思考块（answer 里出现「思考过程/用时」）")
        if r["answer_len"] < 80:
            fails.append(f"A0-Q{i} 正文过短（{r['answer_len']} 字），可能没出答案")
        # A1 口径（2026-12-09 二次校准）：要抓的缺陷是「结构化长回答被压成一行」，
        # 不是「短答不够多行」。179 字的结论 + 补充说明只有 5 个换行，本来就是对的；
        # 按绝对阈值 ≥8 判红属于**量具误判**。改为与长度挂钩：
        #   长答（≥400 字）必须 ≥8 行；短答（≥120 字）至少 ≥2 行（不能压成一行）。
        nl, alen = r["answer_newlines"], r["answer_len"]
        if alen >= 400 and nl < 8:
            fails.append(f"A1-Q{i} 长回答（{alen} 字）换行只有 {nl} 个（应为结构化多行）")
        elif alen >= 120 and nl < 2:
            fails.append(f"A1-Q{i} 正文（{alen} 字）只有 {nl} 个换行（被压成一行）")
        if r["grade_hits"]:
            fails.append(f"A2-Q{i} 正文出现分级代号 {r['grade_hits']}")
        if r["internal_hits"]:
            fails.append(f"A3-Q{i} 正文出现内部术语 {r['internal_hits']}")
        if r["unfinished_hits"]:
            fails.append(f"A4-Q{i} 正文出现内部状态说明 {r['unfinished_hits']}")
        if r["headerless_tables"]:
            fails.append(f"A5-Q{i} 有 {r['headerless_tables']} 个表格缺表头/是伪表")
        if r["think_len"] > 0:
            if r["think_english_sent_ratio"] > 0.15:
                fails.append(f"A6-Q{i} 思考块纯英文句占 {r['think_english_sent_ratio']:.0%}"
                             f"（汉字 {r['think_cjk']} / 字母 {r['think_latin']}）")
            if r["think_internal_hits"]:
                fails.append(f"A7-Q{i} 思考块出现内部术语 {r['think_internal_hits']}")
            t = r.get("think_text") or ""
            if THINK_RULE_RE.search(t):
                fails.append(f"A7b-Q{i} 思考块复述提示词规则："
                             f"{THINK_RULE_RE.findall(t)[:4]}")
            if THINK_URL_RESIDUE_RE.search(t):
                fails.append(f"A7c-Q{i} 思考块残留 URL："
                             f"{THINK_URL_RESIDUE_RE.findall(t)[:2]}")
            if THINK_EN_RUN_RE.search(t):
                fails.append(f"A7d-Q{i} 思考块出现连续英文单词："
                             f"{THINK_EN_RUN_RE.findall(t)[:1]}")
            if THINK_PLACEHOLDER in t:
                tail = t.split(THINK_PLACEHOLDER, 1)[1][:60]
                if re.search(r"[A-Za-z]{3,}", tail):
                    fails.append(f"A7e-Q{i} 「已省略」说明后仍跟英文：{tail!r}")
            if THINK_DRAFT_RE.search(t):
                fails.append(f"A7f-Q{i} 思考块残留草稿骨架："
                             f"{THINK_DRAFT_RE.findall(t)[:2]}")
            if not r["think_has_time"]:
                fails.append(f"A8-Q{i} 思考摘要无「用时 N 秒」：{r['think_summary']!r}")
        elif r["think_has_time"]:
            # ★ 量具失灵要报错，不能空跑判绿（2026-12-09 audit-jargon 实测：
            #   思考块收口后自动折叠，innerText 读成 0 字 ⇒ A6/A7 全是假绿）。
            fails.append(f"A8-Q{i} 思考块有摘要（{r['think_summary']!r}）却读不到正文，"
                         f"量具失灵，A6/A7 无法判定")

    report = {"group": group, "user": user, "rows": rows,
              "fails": fails, "generated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                     encoding="utf-8")

    print("\n" + "=" * 60)
    if fails:
        print(f"RESULT: FAIL {len(fails)} 项（组 {group}）")
        for f in fails:
            print("  ✗", f)
        return 1
    print(f"RESULT: ALL PASS（组 {group}，{len(rows)} 个问句）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--group", required=True, choices=sorted(GROUPS))
    # ★ 默认账号必须是**非遗租户**（scfy）：这三组问句全问非遗。
    #   用 fagai_li（发改委租户）时非遗连接器未开通 ⇒ 走联网兜底 ⇒ 三问全部
    #   「公开检索未取得数据」，格式判据能测、内容判据测不出东西
    #   （2026-12-09 audit-jargon 实测三问全空）。scfy 额度 10,000,000，已用 5.3M。
    #   zhangsan 的 tenant_quota 已打穿（used 2,805,071 / quota 2,802,382）⇒ 必然 QUOTA_EXCEEDED。
    ap.add_argument("--user", default="scfy")
    ap.add_argument("--password", default="000000")
    a = ap.parse_args()
    return run_group(a.group, a.user, a.password)


if __name__ == "__main__":
    sys.exit(main())
