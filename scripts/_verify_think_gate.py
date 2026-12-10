# -*- coding: utf-8 -*-
"""验证「选了不支持思考的模型 ⇒ 思考开关禁用 + 点击提示」（2026-12-11 用户要求）。

断言分四组：
  T1 接口层：/v1/model-catalog 每个模型都带 reasoning 字段（不是 undefined）；
             /v1/model-credentials 每个账号都带 reasoning 字段。
  T2 能力口径：reasoning=true 的模型/账号名里确实带推理特征（reasoner/r1/thinking/qwq…），
             reasoning=false 的不带 —— 与后端 ModelCapability 判据一致。
  T3 交互层（浏览器 375px）：
     · 选一个 reasoning=false 的模型 ⇒ 思考 chip 带 disabled class；
     · 此时点击 chip ⇒ **不翻转**开关（仍为「思考 关」），且弹出
       「当前模型不支持深度思考，请更换模型」；
     · 选一个 reasoning=true 的模型 ⇒ chip 恢复可点，点击能正常打开。
  T4 防回归：没显式选模型（自动选择）时 chip 不被禁用（走自动选推理模型的既有逻辑）。

用法：agent/.venv/Scripts/python.exe scripts/_verify_think_gate.py
前置：Java :8080 / H5 :5181（agent :8000 需在跑，供 T3 真实点击后的请求侧防御）
账号：scfy/000000
"""
from __future__ import annotations

import json
import re
import sys

import httpx

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

API = "http://127.0.0.1:8080/api/v1"
H5 = "http://127.0.0.1:5181"
USER = ("scfy", "000000")
REASON_HINT = re.compile(r"reason|thinking|推理|思维链|r1|qwq|o1|o3|o4|hunyuan-t1|glm-z1", re.I)

results: list[tuple[str, bool, str]] = []


def chk(name: str, ok: bool, det: str = "") -> None:
    results.append((name, bool(ok), det))
    print(("  PASS " if ok else "  FAIL ") + name + ((" | " + det) if det else ""))


def main() -> int:
    c = httpx.Client(trust_env=False, timeout=60)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败", json.dumps(r, ensure_ascii=False)[:300])
        return 2
    tok = r["data"]["accessToken"]
    c.headers["Authorization"] = "Bearer " + tok

    print("── T1/T2 接口层能力字段 ──")
    cat = c.get(API + "/model-catalog").json().get("data") or {}
    models = cat.get("models") or []
    chk("T1a 目录非空", bool(models), f"{len(models)} 个模型")
    missing = [m.get("key") for m in models if "reasoning" not in m]
    chk("T1b 每个模型都带 reasoning", not missing, f"缺：{missing}")

    acc = c.get(API + "/model-credentials").json().get("data") or {}
    creds = (acc.get("mine") or []) + (acc.get("company") or []) + (acc.get("shared") or [])
    missing_c = [x.get("name") for x in creds if "reasoning" not in x]
    chk("T1c 每个账号都带 reasoning", not missing_c,
        f"{len(creds)} 个账号；缺：{missing_c}")

    # T2：能力与模型名是否自洽（平台模型读 cap_reasoning 列，管理员可人工改 ⇒ 只查明显矛盾）
    bad = []
    for m in models:
        label = f"{m.get('key','')} {m.get('model','')} {m.get('name','')}"
        has_hint = bool(REASON_HINT.search(label))
        if m.get("reasoning") and not has_hint:
            bad.append(f"{m.get('key')}=true 但名字无推理特征")
    chk("T2a reasoning=true 的模型名带推理特征", not bad, "；".join(bad))

    non_reason = [m for m in models if not m.get("reasoning")]
    reason = [m for m in models if m.get("reasoning")]
    print(f"    可思考模型：{[m.get('key') for m in reason]}")
    print(f"    不可思考模型：{[m.get('key') for m in non_reason]}")

    print("\n── T3/T4 交互层（375px）──")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 375, "height": 812}, device_scale_factor=2,
                            is_mobile=True, has_touch=True)
        session = json.dumps({"token": tok, "user": r["data"]["user"]}, ensure_ascii=False)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        # 注意**不能**用 init_script 固定 aios_think_mode —— init_script 每次导航都会重跑，
        # 会把 T3g 里手动设的 '1' 覆盖回 '0'。留空即等于「思考 关」（thinkEnabled() 只认 '1'）。
        pg = ctx.new_page()
        # H5 引了 Google Fonts，国内不通会卡住 domcontentloaded（与矩阵脚本同一处理）
        pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
        pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
        pg.goto(H5 + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1500)

        # T4：未显式选模型 ⇒ 不禁用
        blocked = pg.evaluate(
            "!!document.getElementById('oaThinkChip').classList.contains('disabled')")
        chk("T4 未显式选模型 ⇒ 思考 chip 不禁用", not blocked)

        if not non_reason:
            print("  [SKIP] 目录里没有 reasoning=false 的模型，T3 无法测禁用态")
        else:
            target = non_reason[0]
            # 直接构造「已显式选了该模型」的状态，再触发目录加载与 chip 同步
            pg.evaluate(
                "k => { localStorage.setItem('aios_model',"
                " JSON.stringify({key:k,label:k})); }", target["key"])
            pg.reload(wait_until="domcontentloaded")
            pg.wait_for_selector("#oaInput", timeout=30_000)
            pg.wait_for_timeout(2000)

            blocked = pg.evaluate(
                "!!document.getElementById('oaThinkChip').classList.contains('disabled')")
            title = pg.evaluate("document.getElementById('oaThinkChip').title || ''")
            chk(f"T3a 选「{target['key']}」⇒ chip 禁用", blocked)
            chk("T3b chip title 写明不支持", "不支持深度思考" in title, title)

            # 点击：不应翻转开关，且要弹提示
            pg.evaluate("document.getElementById('oaThinkChip').click()")
            pg.wait_for_timeout(600)
            still_off = pg.evaluate("localStorage.getItem('aios_think_mode') !== '1'")
            chk("T3c 点击后开关**未**打开", still_off,
                "think_mode=" + str(pg.evaluate("localStorage.getItem('aios_think_mode')")))
            toast_txt = pg.evaluate(
                "(() => { const t = document.querySelector('.toast, #toast, [class*=toast]');"
                " return t ? t.innerText : ''; })()")
            chk("T3d 弹出「当前模型不支持深度思考，请更换模型」",
                "当前模型不支持深度思考" in (toast_txt or ""), (toast_txt or "")[:80])

        if reason:
            target = reason[0]
            pg.evaluate(
                "k => { localStorage.setItem('aios_model',"
                " JSON.stringify({key:k,label:k})); }", target["key"])
            pg.reload(wait_until="domcontentloaded")
            pg.wait_for_selector("#oaInput", timeout=30_000)
            pg.wait_for_timeout(2000)
            blocked = pg.evaluate(
                "!!document.getElementById('oaThinkChip').classList.contains('disabled')")
            chk(f"T3e 选「{target['key']}」⇒ chip 可用", not blocked)
            pg.evaluate("document.getElementById('oaThinkChip').click()")
            pg.wait_for_timeout(600)
            now_on = pg.evaluate("localStorage.getItem('aios_think_mode') === '1'")
            chk("T3f 点击后开关正常打开", now_on)
        else:
            print("  [SKIP] 目录里没有 reasoning=true 的模型，T3e/T3f 跳过")

        # T3g：思考**已开**时真实点选一个不支持思考的模型 ⇒ 自动关掉并说明
        #      （走真实 UI 链路：顶栏模型 chip → sheet → data-mkey 行 → oaPickModel）
        if reason and non_reason:
            pg.evaluate("localStorage.setItem('aios_think_mode','1')")
            pg.reload(wait_until="domcontentloaded")
            pg.wait_for_selector("#oaInput", timeout=30_000)
            pg.wait_for_timeout(1500)
            before = pg.evaluate("localStorage.getItem('aios_think_mode')")
            pg.click("#oaModelChip")
            pg.wait_for_timeout(900)
            sel = f'[data-mkey="{non_reason[0]["key"]}"]'
            try:
                pg.wait_for_selector(sel, timeout=8000)
                pg.click(sel)
                pg.wait_for_timeout(900)
                after = pg.evaluate("localStorage.getItem('aios_think_mode')")
                toast2 = pg.evaluate(
                    "(() => { const t = document.querySelector('.toast, #toast, [class*=toast]');"
                    " return t ? t.innerText : ''; })()")
                chk("T3g 思考已开时切到不支持的模型 ⇒ 自动关闭",
                    before == "1" and after == "0", f"before={before} after={after}")
                chk("T3g2 并说明原因", "不支持深度思考" in (toast2 or ""), (toast2 or "")[:80])
            except Exception as exc:  # noqa: BLE001
                chk("T3g 思考已开时切到不支持的模型 ⇒ 自动关闭", False,
                    "模型 sheet 交互失败：" + str(exc)[:120])

        b.close()

    fails = [x for x in results if not x[1]]
    print(f"\n{'=' * 70}\n总判据 {len(results)} 项，失败 {len(fails)} 项")
    for n, _, d in fails:
        print(f"  ✗ {n}" + (f" | {d}" if d else ""))
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
