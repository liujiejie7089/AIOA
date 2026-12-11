# -*- coding: utf-8 -*-
"""回答下方六个动作按钮真机验收（2026-12-11 用户要求）。

按钮：复制 / 重新回答 / 点赞 / 不喜欢(跳投诉与建议并预填) / 朗读 / 分享。
两个形态都点：经典(.bubble) 与 OA(.bub)；分享在手机 UA 下走 navigator.share，
桌面降级复制。朗读/分享用 init_script 打桩记录调用，避免依赖设备语音与系统面板。

用法：agent/.venv/Scripts/python.exe scripts/_verify_answer_ops.py
前置：Java :8080 / agent :8000 / hub :8099 / H5 :5181
"""
from __future__ import annotations

import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "answer-ops-2026-12-11")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("scfy", "000000")
QUESTION = "请直接写一句话：四川非遗项目很多。"

results: list[tuple[str, bool, str]] = []


def chk(name: str, ok: bool, det: str = "") -> None:
    results.append((name, bool(ok), det))
    print(("  PASS " if ok else "  FAIL ") + name + ((" | " + det) if det else ""))


def login() -> str:
    c = httpx.Client(trust_env=False, timeout=60)
    r = c.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]}).json()
    if r.get("code") != 0:
        raise SystemExit("登录失败 " + json.dumps(r, ensure_ascii=False)[:300])
    return json.dumps(json.dumps({"token": r["data"]["accessToken"],
                                  "user": r["data"]["user"]}, ensure_ascii=False))


STUB = """
window.__speakCalls=[]; window.__shareCalls=[];
if(!('speechSynthesis' in window)) window.speechSynthesis={};
window.speechSynthesis.speak=function(u){ window.__speakCalls.push(u.text); };
window.speechSynthesis.cancel=function(){};
Object.defineProperty(navigator,'share',{configurable:true,value:function(p){
  window.__shareCalls.push(p); return Promise.resolve();
}});
"""


def run_one(b, mode: str, session: str) -> None:
    oa = mode == "oa"
    tag = "OA" if oa else "经典"
    print("=" * 70)
    print("▶", tag)
    ctx = b.new_context(viewport={"width": 430, "height": 932}, device_scale_factor=1,
                        is_mobile=True, has_touch=True,
                        user_agent=("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                                    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
                                    "Mobile/15E148 Safari/604.1"))
    ctx.add_init_script("localStorage.setItem('aios_session', %s)" % session)
    ctx.add_init_script("localStorage.setItem('aios_mode','%s');" % mode)
    ctx.add_init_script(STUB)
    ctx.grant_permissions(["clipboard-read", "clipboard-write"])
    pg = ctx.new_page()
    pg.route("**/fonts.googleapis.com/**", lambda rt: rt.abort())
    pg.route("**/fonts.gstatic.com/**", lambda rt: rt.abort())
    try:
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput" if oa else "#chatInput",
                             state="attached", timeout=30_000)
        pg.wait_for_timeout(1200)
        if not oa:
            pg.locator('.tab[data-page="page-chat"]').click()
            pg.wait_for_timeout(400)

        inp = pg.locator("#oaInput" if oa else "#chatInput")
        inp.fill(QUESTION)
        pg.locator("#oaSendBtn" if oa else "#sendBtn").click()
        # 等生成结束：.bub-stop / .typing 消失且操作条出现
        ops = pg.locator(".ans-ops").last
        ops.wait_for(timeout=90_000)
        pg.wait_for_timeout(500)
        n = pg.locator(".ans-ops").last.locator("button[data-ansop]").count()
        chk(tag + " P1 六个按钮齐全", n == 6, "实际 %d 个" % n)
        order = pg.locator(".ans-ops").last.locator("button[data-ansop]").evaluate_all(
            "els => els.map(e => e.dataset.ansop)")
        chk(tag + " P2 按钮顺序", order == ["copy", "redo", "like", "dislike", "speak", "share"],
            str(order))
        pg.screenshot(path=os.path.join(OUT, "%s-01-ops.png" % tag))

        host = pg.locator(".ans-ops").last.locator("xpath=..")

        # —— 复制 ——
        pg.locator(".ans-ops").last.locator('[data-ansop="copy"]').click()
        pg.wait_for_timeout(250)
        copied = pg.evaluate("() => navigator.clipboard.readText()")
        body = host.locator(".ans-body").inner_text()
        chk(tag + " P3 复制写入剪贴板", body[:10] in copied and len(copied) > 5,
            "剪贴板 %d 字 / 正文 %d 字" % (len(copied), len(body)))

        # —— 点赞 / 不喜欢 ——
        pg.locator(".ans-ops").last.locator('[data-ansop="like"]').click()
        chk(tag + " P4 点赞高亮", "on" in (pg.locator(".ans-ops").last.locator('[data-ansop="like"]')
                                        .get_attribute("class") or ""))
        pg.locator(".ans-ops").last.locator('[data-ansop="dislike"]').click()
        pg.wait_for_timeout(700)
        if oa:
            opened = pg.locator("#v-feedback").is_visible()
            val = pg.locator("#oaFbContent").input_value()
        else:
            opened = pg.evaluate("() => document.getElementById('page-feedback').classList.contains('active')")
            val = pg.locator("#fbContent").input_value()
        chk(tag + " P5 不喜欢进入投诉与建议", opened)
        chk(tag + " P6 反馈内容预填", "针对这条回答的反馈" in val, "预填 %d 字" % len(val))
        pg.screenshot(path=os.path.join(OUT, "%s-02-feedback.png" % tag))
        # 回到对话
        if oa:
            pg.locator(".tab[data-view='home']").first.click()
        else:
            pg.locator('.tab[data-page="page-chat"]').click()
        pg.wait_for_timeout(500)

        # —— 朗读 ——
        pg.locator(".ans-ops").last.locator('[data-ansop="speak"]').click()
        pg.wait_for_timeout(200)
        speaks = pg.evaluate("() => window.__speakCalls.slice()")
        chk(tag + " P7 朗读调用 speechSynthesis", len(speaks) >= 1 and len(speaks[-1]) > 5,
            "%d 次，末次 %d 字" % (len(speaks), len(speaks[-1]) if speaks else 0))
        pg.locator(".ans-ops").last.locator('[data-ansop="speak"]').click()
        pg.wait_for_timeout(150)

        # —— 分享（手机 UA：navigator.share 面板）——
        pg.locator(".ans-ops").last.locator('[data-ansop="share"]').click()
        pg.wait_for_timeout(250)
        shares = pg.evaluate("() => window.__shareCalls.slice()")
        chk(tag + " P8 分享走系统面板", len(shares) >= 1 and bool(shares[-1].get("text")),
            str([len(s.get("text", "")) for s in shares]))

        # —— 重新回答：真点一次，应新增一条用户气泡 + 一条新回答 ——
        before_msgs = pg.locator(".bub.me" if oa else "#msgs .msg.me").count()
        pg.locator(".ans-ops").last.locator('[data-ansop="redo"]').click()
        pg.wait_for_timeout(1200)
        after_msgs = pg.locator(".bub.me" if oa else "#msgs .msg.me").count()
        chk(tag + " P9 重答发出同一问句", after_msgs == before_msgs + 1,
            "%d → %d" % (before_msgs, after_msgs))
        # 等"新回答的"操作条（第 2 条）真正出现；.last 会命中旧条立即返回，造成竞态误判。
        pg.wait_for_function(
            "() => document.querySelectorAll('.ans-ops').length >= 2", timeout=90_000)
        pg.wait_for_timeout(400)
        chk(tag + " P10 新回答也挂操作条",
            pg.locator(".ans-ops").count() >= 2, "共 %d 条" % pg.locator(".ans-ops").count())
        pg.screenshot(path=os.path.join(OUT, "%s-03-redo.png" % tag))
    except Exception as e:
        chk(tag + " 脚本异常", False, repr(e)[:300])
    finally:
        ctx.close()


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    session = login()
    with sync_playwright() as p:
        shell = (os.environ.get("LOCALAPPDATA", "") +
                 r"\ms-playwright\chromium_headless_shell-1255\chrome-headless-shell-win64\chrome-headless-shell.exe")
        browser = p.chromium.launch(headless=True,
                                    executable_path=shell if os.path.isfile(shell) else None)
        for mode in ("oa", "classic"):
            run_one(browser, mode, session)
        browser.close()
    bad = [r for r in results if not r[1]]
    print("=" * 70)
    print("总计 %d，通过 %d，失败 %d" % (len(results), len(results) - len(bad), len(bad)))
    for name, _, det in bad:
        print("  FAIL", name, det)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
