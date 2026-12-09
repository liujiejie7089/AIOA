# -*- coding: utf-8 -*-
"""「思考模型失败自愈」真机验收（2026-12-09）。

## 背景：这不是理论缺陷，是逐层查出来的真实故障链

1. 管理端 2026-12-05 给 `deepseek-reasoner` 做过连通性校验 ⇒ `last_check_ok=1`
   ⇒ 模型目录里 `verified=true`；
2. 之后该 DeepSeek 账号余额耗尽，但 `verified` 是**一次成功快照**，没有任何过期机制；
3. 「思考」一开，`pickThinkModelRef()` 按 verified 绑死 `deepseek-reasoner` ⇒ 每轮 402；
4. 关掉思考走全局默认（dashscope）反而正常。

实测证据（同一时刻、同一账号）：

    会话 2121  model_ref=NULL              → assistant 正常回答 ✅
    会话 2125  model_ref=deepseek-reasoner → 只有 user 消息，无回答 ❌

用户看到的只是「开思考就全挂」，完全不知道和余额有关；而且**关掉思考也没用** ——
因为 `subscribe` 会按会话残留的 `model_ref` 原样下发，用户没有任何自救路径。

## 本轮修复的三处

* 前端 `pickThinkModelRef()`：去掉「名字像就选」的 loose 兜底（只认 verified），
  并跳过「最近真的失败过」的 ref（30 分钟冷却，`aios_think_fail`）；
* 前端 `createRun`：选不出推理模型时**显式传 `model_ref='default'`**
  （只留空是不够的 —— 留空则请求里没这个字段，Java 会沿用会话残留）；
* Java `RunService`：显式传 `default`/`auto` 时**清除会话级模型绑定**
  （`wantClearModel` 分支），并跳过对会话残留的可用性闸门
  （否则「模型被停用 ⇒ 连清除绑定都不允许」，会话被永久卡死）。

## 判据

  F1 已进入 OA 界面（不是停在登录页）
  F2 干净状态下确实会选中 deepseek-reasoner（证明前置条件成立）
  F3 第一轮以「余额不足」失败，且该 ref 被写入冷却名单
  F4 冷却后 pickThinkModelRef() 返回空（不再自动选它）
  F5 第二轮**成功**：有实质正文且不含「余额不足」（自愈生效）
  F6 第二轮之后会话的 model_ref 已被清空（Java wantClear 生效）
  F7 无页面 JS 错误

用法：agent/.venv/Scripts/python.exe scripts/_verify_think_model_fallback.py
前置：H5 :5181 + Java :8080 + agent :8000
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "think-model-fallback-2026-12-09")
BASE = os.environ.get("AIOS_H5_BASE", "http://127.0.0.1:5181")
API = "http://127.0.0.1:8080/api/v1"
USER = ("zhangsan", "User@123")
MYSQL = os.environ.get("AIOS_MYSQL", r"D:\dev\mysql\mysql-8.4.10-winx64\bin\mysql.exe")

results: list[tuple[str, bool, str]] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + detail[:220]) if detail else ""))


def ask(pg, text: str, timeout_s: int = 120) -> str:
    """发一句问题，等本轮收口，返回最后一个 ai 气泡的正文（等文本稳定再读）。"""
    before = pg.evaluate("() => document.querySelectorAll('#oaDockList .bub.ai').length")
    pg.fill("#oaInput", text)
    pg.locator("#oaSendBtn").click()

    # 先等新气泡出现
    for _ in range(30):
        if pg.evaluate("() => document.querySelectorAll('#oaDockList .bub.ai').length") > before:
            break
        pg.wait_for_timeout(500)

    # 再等它收口（.ans）
    for _ in range(timeout_s):
        done = pg.evaluate("""(n) => {
            const list = document.querySelectorAll('#oaDockList .bub.ai');
            if(list.length <= n) return false;
            return list[list.length-1].classList.contains('ans');
        }""", before)
        if done:
            break
        pg.wait_for_timeout(1000)

    # ★ 必须等文本稳定：`.ans` 在流式收尾前就可能挂上，读中间态会得到假信号。
    body, prev = "", None
    for _ in range(20):
        cur = pg.evaluate("""() => {
            const list = document.querySelectorAll('#oaDockList .bub.ai');
            if(!list.length) return '';
            const last = list[list.length-1];
            const ans = last.querySelector('.ans-body') || last;
            return ans.innerText || last.innerText || '';
        }""") or ""
        if cur == prev and cur.strip():
            body = cur
            break
        prev = cur
        pg.wait_for_timeout(700)
    return body or (prev or "")


def conversation_model_ref(conv_id: int) -> str:
    """直连库读会话绑定的 model_ref（None 表示已清空）。"""
    try:
        out = subprocess.run(
            [MYSQL, "-uroot", "aios", "-N", "-B", "-e",
             f"SELECT IFNULL(model_ref,'<NULL>') FROM chat_conversation WHERE id={int(conv_id)}"],
            capture_output=True, text=True, timeout=20)
        return (out.stdout or "").strip()
    except Exception as exc:  # noqa: BLE001
        return f"<err:{exc}>"


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=60)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        print("登录失败：", r)
        return 2
    tok, user = r["data"]["accessToken"], r["data"]["user"]
    session = json.dumps({"token": tok, "user": user}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.setItem('aios_think_mode','1');")
        # 从干净状态开始：冷却名单必须为空，否则 F2 会因为上一轮跑过而假红
        ctx.add_init_script("localStorage.removeItem('aios_think_fail');")
        pg = ctx.new_page()
        errs: list[str] = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
        pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(3000)
        pg.evaluate("() => { if (typeof oaSetMode === 'function') oaSetMode('oa'); }")
        pg.wait_for_timeout(2000)

        # ---- F1 真的进了 OA ----
        vis = pg.evaluate("""() => {
            const oa = document.querySelector('.oa');
            const login = document.getElementById('loginView') || document.querySelector('.login-wrap');
            const box = oa ? oa.getBoundingClientRect() : null;
            return {
              oaVisible: !!oa && box.width > 0 && box.height > 0,
              loginVisible: !!login && login.getBoundingClientRect().height > 0,
              inputVisible: (() => { const i = document.getElementById('oaInput');
                                     if(!i) return false; const b = i.getBoundingClientRect();
                                     return b.width > 0 && b.height > 0; })(),
            };
        }""")
        chk("F1 已进入 OA 界面（不是停在登录页）", vis["oaVisible"] and vis["inputVisible"],
            json.dumps(vis, ensure_ascii=False))

        # ---- F2 干净状态下确实会选中推理模型 ----
        pick = pg.evaluate("() => (typeof pickThinkModelRef === 'function' ? pickThinkModelRef() : '<no fn>')")
        chk("F2 干净状态下会选中 deepseek-reasoner（前置条件成立）",
            str(pick) == "deepseek-reasoner", f"pick={pick!r}")

        # ---- F3 第一轮失败并写入冷却 ----
        body1 = ask(pg, "1+1等于几")
        print("---- 第一轮正文 ----")
        print(body1[:400])
        print("---- /第一轮正文 ----")
        fail1 = ("余额不足" in body1) or ("Insufficient" in body1)
        chk("F3 第一轮以「余额不足」失败（复现故障）", fail1, f"len={len(body1)}")

        fail_map = pg.evaluate("() => { try { return JSON.parse(localStorage.getItem('aios_think_fail')||'{}'); } catch(e){ return {}; } }")
        chk("F3b 该 ref 已写入冷却名单", isinstance(fail_map, dict) and "deepseek-reasoner" in fail_map,
            json.dumps(fail_map, ensure_ascii=False))

        # ---- F4 冷却后不再自动选它 ----
        pick2 = pg.evaluate("() => (typeof pickThinkModelRef === 'function' ? pickThinkModelRef() : '<no fn>')")
        chk("F4 冷却后 pickThinkModelRef 返回空（不再自动选它）", str(pick2) == "", f"pick={pick2!r}")

        pg.screenshot(path=os.path.join(OUT, "01-first-round-failed.png"))

        # ---- F5 第二轮自愈成功 ----
        body2 = ask(pg, "2+2等于几")
        print("---- 第二轮正文 ----")
        print(body2[:400])
        print("---- /第二轮正文 ----")
        ok2 = (not ("余额不足" in body2 or "Insufficient" in body2)) and len(body2.strip()) >= 5
        chk("F5 第二轮成功（自愈生效，不再命中余额不足）", ok2, f"len={len(body2)}")
        pg.screenshot(path=os.path.join(OUT, "02-second-round-recovered.png"))

        # ---- F6 会话 model_ref 已被清空 ----
        conv_id = pg.evaluate("""() => {
            try {
              const s = JSON.parse(localStorage.getItem('aios_session')||'{}');
              return (window.state && state.convId) || (s && s.convId) || null;
            } catch(e){ return null; }
        }""")
        if conv_id:
            ref = conversation_model_ref(conv_id)
            chk("F6 会话 model_ref 已清空（Java wantClear 生效）", ref == "<NULL>", f"conv={conv_id} ref={ref}")
        else:
            # 拿不到 convId 时退化为「库里最新会话」——仍然是对同一件事的独立证据
            try:
                out = subprocess.run(
                    [MYSQL, "-uroot", "aios", "-N", "-B", "-e",
                     "SELECT id, IFNULL(model_ref,'<NULL>') FROM chat_conversation "
                     "WHERE user_id=2 ORDER BY id DESC LIMIT 1"],
                    capture_output=True, text=True, timeout=20)
                row = (out.stdout or "").strip().split("\t")
                chk("F6 会话 model_ref 已清空（Java wantClear 生效）",
                    len(row) >= 2 and row[1] == "<NULL>", f"row={row}")
            except Exception as exc:  # noqa: BLE001
                chk("F6 会话 model_ref 已清空（Java wantClear 生效）", False, f"查库失败：{exc}")

        # ---- F7 无 JS 错误 ----
        chk("F7 无页面 JS 错误", not errs, str(errs[:2]))

        b.close()

    ok = sum(1 for _, p, _ in results if p)
    print(f"\n== {ok}/{len(results)} PASS ==")
    print("截图：docs/screenshots/think-model-fallback-2026-12-09")
    with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
        json.dump([{"name": n, "pass": p, "detail": d} for n, p, d in results], f,
                  ensure_ascii=False, indent=2)
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
