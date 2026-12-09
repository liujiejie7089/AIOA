# -*- coding: utf-8 -*-
"""「模型不可用 ⇒ 自动切到已校验的其他模型」真机验收（2026-12-09）。

## 要证明的事

用户诉求原文：「如果模型不可用，自动切换已校验过的其他模型」。

修复前的行为：降级只认环境变量 `AIOS_MODEL_FALLBACK_REF`，没配就**完全不降级** ——
默认模型余额耗尽时每轮 402、全站不可用，而库里另外两个模型明明打得通。

修复后的行为：主模型真实调用失败（余额/鉴权/下线）且**尚未吐出正文**时，
按「平台默认优先 + 已校验模型按 sort」依次尝试，最多 3 个候选。

## 为什么这比「前端冷却」更根本

上一轮修的是前端：思考选中的推理模型失败后记一笔、下轮不再选它。
那仍然要**失败一次**用户才恢复。本轮修在 agent 侧：第一次请求内部就换掉，
用户根本感知不到失败 —— 所以这里的判据是「A5 前端冷却名单必须为空」。

## 判据

  A1 已进入 OA 界面（不是停在登录页）
  A2 干净状态下确实会选中 deepseek-reasoner（构造出「主模型不可用」的前提）
  A3 本轮**成功**：有实质正文且不含「余额不足」
  A4 agent 日志出现「已自动降级到」且落到 dashscope（不靠页面自证）
  A5 前端冷却名单为空（说明失败根本没冒到前端 —— 降级发生在服务端内部）
  A6 无页面 JS 错误

用法：agent/.venv/Scripts/python.exe scripts/_verify_model_auto_fallback.py
前置：H5 :5181 + Java :8080 + agent :8000
"""
from __future__ import annotations

import json
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "model-auto-fallback-2026-12-09")
AGENT_LOG = os.path.join(ROOT, "logs", "agent.log")
BASE = os.environ.get("AIOS_H5_BASE", "http://127.0.0.1:5181")
API = "http://127.0.0.1:8080/api/v1"
USER = ("zhangsan", "User@123")
QUESTION = "3+3等于几"

results: list[tuple[str, bool, str]] = []


def chk(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + detail[:220]) if detail else ""))


def log_size() -> int:
    try:
        return os.path.getsize(AGENT_LOG)
    except OSError:
        return 0


def read_from(offset: int) -> str:
    """只读本轮新增的日志，避免把上一轮的降级记录当成这一轮的证据。"""
    try:
        with open(AGENT_LOG, "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", "ignore")
    except OSError:
        return ""


def ask(pg, text: str, timeout_s: int = 150) -> str:
    before = pg.evaluate("() => document.querySelectorAll('#oaDockList .bub.ai').length")
    pg.fill("#oaInput", text)
    pg.locator("#oaSendBtn").click()
    for _ in range(30):
        if pg.evaluate("() => document.querySelectorAll('#oaDockList .bub.ai').length") > before:
            break
        pg.wait_for_timeout(500)
    for _ in range(timeout_s):
        done = pg.evaluate("""(n) => {
            const list = document.querySelectorAll('#oaDockList .bub.ai');
            if(list.length <= n) return false;
            return list[list.length-1].classList.contains('ans');
        }""", before)
        if done:
            break
        pg.wait_for_timeout(1000)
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

        vis = pg.evaluate("""() => {
            const oa = document.querySelector('.oa');
            const box = oa ? oa.getBoundingClientRect() : null;
            const i = document.getElementById('oaInput');
            const ib = i ? i.getBoundingClientRect() : null;
            return {oaVisible: !!box && box.width > 0 && box.height > 0,
                    inputVisible: !!ib && ib.width > 0 && ib.height > 0};
        }""")
        chk("A1 已进入 OA 界面（不是停在登录页）", vis["oaVisible"] and vis["inputVisible"],
            json.dumps(vis, ensure_ascii=False))

        pick = pg.evaluate("() => (typeof pickThinkModelRef === 'function' ? pickThinkModelRef() : '<no fn>')")
        chk("A2 干净状态下会选中 deepseek-reasoner（构造出主模型不可用的前提）",
            str(pick) == "deepseek-reasoner", f"pick={pick!r}")

        # 只认本轮新增的日志
        off = log_size()
        body = ask(pg, QUESTION)
        print("---- 正文 ----")
        print(body[:500])
        print("---- /正文 ----")

        ok = (not ("余额不足" in body or "Insufficient" in body)) and len(body.strip()) >= 2
        chk("A3 本轮成功：有实质正文且不含「余额不足」", ok, f"len={len(body)}")
        pg.screenshot(path=os.path.join(OUT, "01-auto-fallback-answer.png"))

        # 等日志落盘（tee 有缓冲）
        new_log = ""
        for _ in range(10):
            new_log = read_from(off)
            if "已自动降级到" in new_log:
                break
            pg.wait_for_timeout(800)
        hit = re.search(r"已自动降级到 (\w+) 完成本轮回答", new_log)
        chk("A4 agent 日志确认自动降级且落到 dashscope",
            bool(hit) and hit.group(1) == "dashscope",
            f"hit={hit.group(1) if hit else None}")

        fail_map = pg.evaluate("() => { try { return JSON.parse(localStorage.getItem('aios_think_fail')||'{}'); } catch(e){ return {}; } }")
        chk("A5 前端冷却名单为空（失败没冒到前端，降级在服务端内部完成）",
            not (isinstance(fail_map, dict) and fail_map), json.dumps(fail_map, ensure_ascii=False))

        chk("A6 无页面 JS 错误", not errs, str(errs[:2]))

        b.close()

    ok_n = sum(1 for _, p, _ in results if p)
    print(f"\n== {ok_n}/{len(results)} PASS ==")
    print("截图：docs/screenshots/model-auto-fallback-2026-12-09")
    with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
        json.dump([{"name": n, "pass": p, "detail": d} for n, p, d in results], f,
                  ensure_ascii=False, indent=2)
    return 0 if ok_n == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
