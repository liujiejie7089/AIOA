# -*- coding: utf-8 -*-
"""验收 #7「AI 问答检索报错」的真正根因与修复（真机 + 真实上游）。

问题报告是「AI 问答检索报错」。实测根因**不是检索坏了**：
  · 有额度的账号（fagai_li）问「报销标准是多少」能正确命中《员工考勤与报销制度》并给引用；
  · 没额度的账号（fagai_liu）拿到的是 `请求失败：今日免费额度已用完，请购买词元套餐或明日再试`
    —— 红字长得像「功能出错」，且「明日再试」是**错的口径**（额度没有按日/按月重置）。

判据（全部来自真实 DOM / 真实接口）：
  Q1 额度充足：H5 提问能命中知识库并给出引用（证明检索链路本身正常）
  Q2 额度耗尽首答：文案含真实数字（额度 X、已用 Y），且**不含**「明日再试」
  Q3 额度耗尽再问：走发气泡前的**预检**，给可操作三选一，不再是红字「请求失败」
  Q4 预检文案不编造重置时机（不含「下月」「明日」）
  Q5 「额度与账单」页出现计费口径卡：计费单位 + 换算公式 + 三档单价 + 示例
  Q6 计费口径卡里的示例金额与后端 amount() 同算式（用 /prices/default 复算比对）

前置：Java :8080 / agent :8000 / H5 :5181。
额度耗尽场景用**临时改库**构造，结束一定恢复原值（见 finally）。
"""
import json
import os
import re
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
import pymysql
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "kb-quota-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"

RICH = ("fagai_li", "User@123")      # 有额度 + 知识库有制度
POOR = ("fagai_liu", "User@123")     # 构造额度耗尽

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:300]) if detail else ""))


def db():
    return pymysql.connect(host="127.0.0.1", user="root", password="",
                           database="aios", charset="utf8mb4")


def login(c, u, p):
    r = c.post(API + "/auth/login", json={"username": u, "password": p}).json()
    return r["data"]["accessToken"], r["data"]["user"]


def ask(pg, q, wait_ms=150_000):
    pg.fill("#oaInput", q)
    pg.locator("#oaSendBtn").click()
    import time
    t0 = time.time()
    while time.time() - t0 < wait_ms / 1000.0:
        tx = pg.locator("#oaDockList .bub.ai .tx").last
        if tx.count():
            s = (tx.inner_text() or "").strip()
            # 收口判据：出现回答正文类容器 .ans，或出现明确的失败红字
            if pg.locator("#oaDockList .bub.ai .ans").count() or "请求失败" in s or "额度" in s:
                return s
        pg.wait_for_timeout(800)
    return pg.locator("#oaDockList").inner_text()


def open_bill(pg):
    pg.evaluate("() => { try{ oaGo('me'); }catch(e){} }")
    pg.wait_for_timeout(600)
    pg.evaluate("() => { try{ oaGo('bill'); }catch(e){} }")
    pg.wait_for_timeout(1200)


def main():
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=60)
    snapshot = None
    conn = db()
    try:
        # ---------- 0. 记录被改动账号的额度原值 ----------
        cur = conn.cursor()
        cur.execute("select quota_tokens,used_tokens,free_tokens from tenant_quota "
                    "where tenant_id=2 and user_id=7")
        snapshot = cur.fetchone()
        print("fagai_liu 额度原值:", snapshot)

        with sync_playwright() as pw:
            b = pw.chromium.launch(channel="msedge", headless=True)

            # ========== Q1：额度充足 → 检索正常 ==========
            tok, user = login(c, *RICH)
            sess = json.dumps({"token": tok, "user": user}, ensure_ascii=False)
            ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
            ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(sess))
            ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
            pg = ctx.new_page()
            pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
            pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
            pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
            pg.wait_for_selector("#oaInput", timeout=30_000)
            pg.wait_for_timeout(1500)
            txt = ask(pg, "根据知识库里的制度，报销标准是多少？")
            pg.screenshot(path=os.path.join(OUT, "q1-ok-answer.png"), full_page=True)
            ok_cite = ("员工考勤与报销制度" in txt) or ("知识库" in txt and "数据来源" in txt)
            chk("Q1 额度充足时命中知识库并给出引用（检索链路本身正常）",
                ok_cite and "请求失败" not in txt, txt[-260:])
            ctx.close()

            # ========== 构造额度耗尽 ==========
            cur = conn.cursor()
            cur.execute("update tenant_quota set used_tokens = quota_tokens + coalesce(free_tokens,0) + 1 "
                        "where tenant_id=2 and user_id=7")
            conn.commit()

            tok, user = login(c, *POOR)
            sess = json.dumps({"token": tok, "user": user}, ensure_ascii=False)
            ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
            ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(sess))
            ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
            pg = ctx.new_page()
            pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
            pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
            pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
            pg.wait_for_selector("#oaInput", timeout=30_000)
            pg.wait_for_timeout(1800)

            # ========== Q2：首答文案（后端口径，直接打接口，绕开预检） ==========
            # 注意：OA 形态**首问就会被预检拦住**（boot 时已拉到 exhausted=true），
            # 所以「后端那句文案」在界面上正常情况下看不到 —— 它只在 quotaInfo 过期/缺失时兜底。
            # 要验它必须直接打接口，否则验的其实是前端预检（两者都要能说对）。
            h = {"Authorization": "Bearer " + tok}
            conv = c.post(API + "/conversations", headers=h,
                          json={"title": "额度文案验收", "source": "aios-client"}).json()["data"]
            r = c.post(API + "/conversations/%s/runs" % conv["id"], headers=h,
                       json={"text": "报销标准是多少", "context": {}, "kb_on": True})
            body = r.json()
            msg = body.get("message") or ""
            has_num = bool(re.search(r"额度\s*[\d,]{3,}", msg)) and bool(re.search(r"已用\s*[\d,]{3,}", msg))
            chk("Q2 后端降级文案：带真实数字（额度 X、已用 Y）且不含「明日再试」",
                body.get("code") == 403 and body.get("errorCode") == "QUOTA_EXCEEDED"
                and has_num and "明日再试" not in msg, {"code": body.get("code"), "msg": msg})

            t1 = ask(pg, "根据知识库里的制度，报销标准是多少？", wait_ms=40_000)
            pg.screenshot(path=os.path.join(OUT, "q2-quota-first.png"), full_page=True)

            # ========== Q3：再问走预检 ==========
            t2 = ask(pg, "再查一下报销流程", wait_ms=30_000)
            pg.screenshot(path=os.path.join(OUT, "q3-quota-precheck.png"), full_page=True)
            chk("Q3 再问命中预检：给「购买词元包 / 联系管理员」可操作项，不再是红字请求失败",
                ("购买词元包" in t2 or "购买词元" in t2) and "请求失败" not in t2, t2[-300:])

            # ========== Q4：不编造重置时机 ==========
            chk("Q4 预检文案不编造重置时机（不含「下月」「明日」）",
                "下月" not in t2 and "明日" not in t2, t2[-200:])

            # ========== Q5/Q6：计费口径卡 ==========
            open_bill(pg)
            pg.screenshot(path=os.path.join(OUT, "q5-billing-basis.png"), full_page=True)
            basis = pg.locator("#oaBillBasis").inner_text() if pg.locator("#oaBillBasis").count() else ""
            chk("Q5 账单页出现计费口径卡（单位 + 公式 + 三档单价 + 示例）",
                ("词元（token）" in basis or "词元" in basis) and "÷ 1,000,000" in basis
                and "缓存" in basis and "示例" in basis, basis[:400])

            price = c.get(API + "/prices/default",
                          headers={"Authorization": "Bearer " + tok}).json()["data"]
            ex = (float(price["cacheHitPerMillion"]) * 2000 + float(price["inputPerMillion"]) * 8000
                  + float(price["outputPerMillion"]) * 2000) / 1000000
            m = re.search(r"≈\s*¥\s*([0-9.]+)", basis)
            got = float(m.group(1)) if m else None
            chk("Q6 示例金额与后端算式一致（复用同一公式复算）",
                got is not None and abs(got - round(ex, 4)) < 1e-6,
                {"ui": got, "recomputed": round(ex, 4), "price": price})

            ctx.close()
            b.close()
    finally:
        # 一定恢复额度原值（否则演示账号被这轮验收打挂）
        if snapshot:
            cur = conn.cursor()
            cur.execute("update tenant_quota set quota_tokens=%s, used_tokens=%s, free_tokens=%s "
                        "where tenant_id=2 and user_id=7", snapshot)
            conn.commit()
            cur.execute("select quota_tokens,used_tokens,free_tokens,"
                        "quota_tokens+coalesce(free_tokens,0)-used_tokens "
                        "from tenant_quota where tenant_id=2 and user_id=7")
            print("fagai_liu 额度已恢复:", cur.fetchone())
        conn.close()

    print("\n%d/%d PASS" % (sum(results), len(results)))
    print("截图目录:", OUT)
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
