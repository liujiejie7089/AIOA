# -*- coding: utf-8 -*-
"""验收 #4（非遗特色 UI）/ #9（PC 端适配）/ #10（三级用户层级），真机截图。

判据：
  U1 观众账号 /auth/me 下发 accessLevel=VIEWER，且角色只有 ROLE_VIEWER
  U2 观众只读：能看知识库、能提问；上传资料被**后端**拒绝且文案可操作
  U3 观众界面：我的页显示「当前层级 · 普通观众」，知识库页没有「上传文档」入口
  U4 员工 / 管理员分别判为 STAFF / ADMIN（同一账号体系里的三档）
  U5 观众点击被收起的入口不会留下死按钮（上传节点 display:none）
  V1 非遗特色：首页眉标 + 标题 + 副标题 + 5 个快捷问 chip
  V2 非遗背景：.assist 有纹样/纸色背景（computed background-image 非 none）
  V3 快捷问可用：点一下即发出（出现用户气泡），走的是同一条 oaSend 链路
  P1 PC 1440x900：外壳铺满（≥1400px），OA 变两列，侧栏在左（tabbar.x < screen.x）
  P2 PC 1024x768：同样成立（断点边界不能被漏掉）
  P3 手机 390x844：保持单列，底栏在内容下方（tabbar.y > screen.y）
  P4 PC 下正文列有上限（气泡区不横贯整屏）

前置：Java :8080 / agent :8000 / H5 :5181；
     演示账号 viewer01（ROLE_VIEWER）/ fagai_li（ROLE_MEMBER）/ fagai_admin（ROLE_ORG_ADMIN）。
"""
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "ui-pc-level-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:260]) if detail else ""))


def login(c, u, p="User@123"):
    r = c.post(API + "/auth/login", json={"username": u, "password": p}).json()
    if r.get("code") != 0:
        return None, None, r
    return r["data"]["accessToken"], r["data"]["user"], r


def ctx_for(b, tok, user, w, h, dsf=2):
    ctx = b.new_context(viewport={"width": w, "height": h}, device_scale_factor=dsf)
    sess = json.dumps({"token": tok, "user": user}, ensure_ascii=False)
    ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(sess))
    ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
    pg = ctx.new_page()
    pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
    pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
    return ctx, pg


def main():
    os.makedirs(OUT, exist_ok=True)
    c = httpx.Client(trust_env=False, timeout=60)

    vt, vu, vr = login(c, "viewer01")
    st, su, _ = login(c, "fagai_li")
    at, au, ar = login(c, "fagai_admin")
    if not vt or not st or not at:
        print("账号不可用:", vr.get("message"), ar.get("message"))
        return 1

    # ---------- U1 / U4：层级判定（后端下发，唯一口径） ----------
    chk("U1 观众账号 accessLevel=VIEWER 且角色只有 ROLE_VIEWER",
        vu.get("accessLevel") == "VIEWER" and vu.get("roles") == ["ROLE_VIEWER"],
        {"level": vu.get("accessLevel"), "roles": vu.get("roles")})
    chk("U4 三档齐全：员工=STAFF / 管理员=ADMIN",
        su.get("accessLevel") == "STAFF" and au.get("accessLevel") == "ADMIN",
        {"staff": su.get("accessLevel"), "admin": au.get("accessLevel")})

    # ---------- U2：观众只读（后端拦截 + 读仍可用） ----------
    h = {"Authorization": "Bearer " + vt}
    docs = c.get(API + "/kb/documents", headers=h).json().get("data") or []
    up = c.post(API + "/kb/documents", headers=h,
                json={"name": "越权测试.txt", "content": "x"})
    body = up.json()
    chk("U2 观众可读（知识库可见）但上传被拒，且文案说明层级与怎么改",
        len(docs) > 0 and up.status_code == 403 and "普通观众" in (body.get("message") or "")
        and "普通员工" in (body.get("message") or ""),
        {"docs": len(docs), "status": up.status_code, "msg": body.get("message")})

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)

        # ================= 观众（手机视口） =================
        ctx, pg = ctx_for(b, vt, vu, 390, 844, 3)
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1800)

        # V1 非遗特色
        eyebrow = pg.locator(".feiyi-eyebrow").first.inner_text().strip()
        h1 = pg.locator("#v-home .assist h1").first.inner_text().strip()
        sub = pg.locator("#v-home .assist .sub").first.inner_text().strip()
        chips = pg.locator("#oaFeiyiChips .feiyi-chip")
        chk("V1 非遗特色文案与快捷问齐备（眉标 / 标题 / 副标题 / 5 个 chip）",
            "非遗" in eyebrow and "非遗" in h1 and "非遗" in sub and chips.count() == 5,
            {"eyebrow": eyebrow, "h1": h1, "sub": sub, "chips": chips.count()})

        # V2 背景
        bg = pg.locator("#v-home .assist").first.evaluate(
            "e => getComputedStyle(e).backgroundImage")
        chk("V2 欢迎区有纹样/纸色背景（不再是纯色块）",
            bool(bg) and bg != "none" and "gradient" in bg, bg[:160])
        pg.screenshot(path=os.path.join(OUT, "mobile-home-feiyi.png"))

        # U3 我的页层级
        pg.evaluate("() => { try{ oaGo('me'); }catch(e){} }")
        pg.wait_for_timeout(900)
        me = pg.locator("#oaMeLevel").inner_text()
        chk("U3 我的页显示「当前层级 · 普通观众」", "当前层级" in me and "普通观众" in me, me[:200])
        pg.screenshot(path=os.path.join(OUT, "mobile-me-viewer.png"))

        # U5 知识库页无上传入口
        pg.evaluate("() => { try{ oaGo('kb'); }catch(e){} }")
        pg.wait_for_timeout(900)
        upvis = pg.locator("#oaKbUpload").is_visible() if pg.locator("#oaKbUpload").count() else False
        chk("U5 观众的知识库页没有「上传文档」入口（不是点不动，是不给）", not upvis, {"visible": upvis})
        pg.screenshot(path=os.path.join(OUT, "mobile-kb-viewer.png"))

        # V3 快捷问可用：回首页点第一个 chip
        pg.evaluate("() => { try{ oaGo('home'); }catch(e){} }")
        pg.wait_for_timeout(700)
        q0 = pg.locator("#oaFeiyiChips .feiyi-chip").first.get_attribute("data-feiyi")
        pg.locator("#oaFeiyiChips .feiyi-chip").first.click()
        sent = False
        for _ in range(20):
            pg.wait_for_timeout(500)
            # 用户气泡类名是 `bub me`（oaPushBub: role=='user' -> 'me'），不是 bub user
            ub = pg.locator("#oaDockList .bub.me")
            if ub.count() and q0[:12] in (ub.last.inner_text() or ""):
                sent = True
                break
        chk("V3 快捷问一点即发（走同一条 oaSend 链路，出现用户气泡）", sent or not q0,
            {"q": q0, "sent": sent})
        pg.screenshot(path=os.path.join(OUT, "mobile-chip-sent.png"))
        ctx.close()

        # ================= 员工（对照：有上传入口） =================
        ctx, pg = ctx_for(b, st, su, 390, 844, 2)
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1600)
        pg.evaluate("() => { try{ oaGo('kb'); }catch(e){} }")
        pg.wait_for_timeout(900)
        upvis2 = pg.locator("#oaKbUpload").is_visible() if pg.locator("#oaKbUpload").count() else False
        pg.evaluate("() => { try{ oaGo('me'); }catch(e){} }")
        pg.wait_for_timeout(800)
        me2 = pg.locator("#oaMeLevel").inner_text()
        chk("U3b 员工对照：我的页「普通员工」且知识库有上传入口",
            "普通员工" in me2 and upvis2, {"me": "普通员工" in me2, "upload": upvis2})
        pg.screenshot(path=os.path.join(OUT, "mobile-me-staff.png"))
        ctx.close()

        # ================= PC 1440x900 =================
        ctx, pg = ctx_for(b, st, su, 1440, 900, 1)
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1800)
        pw_ = pg.locator("#oaRoot").evaluate("e => e.closest('.phone').getBoundingClientRect().width")
        geo = pg.evaluate("""() => {
          const tb = document.querySelector('#oaRoot .tabbar');
          const sc = document.querySelector('#oaRoot .screen');
          const ab = document.querySelector('#oaRoot .appbar');
          const r = el => el ? el.getBoundingClientRect() : null;
          return {tab: r(tb), screen: r(sc), bar: r(ab)};
        }""")
        tab, sc, bar = geo["tab"], geo["screen"], geo["bar"]
        chk("P1 PC 1440：外壳铺满视口（不再 560px 居中）", pw_ and pw_ >= 1400, {"phoneW": pw_})
        chk("P1b PC 1440：Tab 竖为左侧导航（tabbar 在内容区左边，且纵向排列）",
            bool(tab and sc) and tab["x"] + tab["width"] <= sc["x"] + 2 and tab["height"] > tab["width"],
            {"tab": tab, "screen": sc})
        pg.screenshot(path=os.path.join(OUT, "pc-1440-home.png"))

        # 对话页（PC）——顺便验正文列限宽
        pg.fill("#oaInput", "四川省有哪些国家级非遗代表性项目？")
        pg.locator("#oaSendBtn").click()
        pg.wait_for_timeout(2500)
        dl = pg.locator("#oaDockList").bounding_box()
        chk("P4 PC 对话区有宽度上限（不横贯整屏）",
            bool(dl) and dl["width"] <= 1080, dl)
        pg.screenshot(path=os.path.join(OUT, "pc-1440-chat.png"))
        ctx.close()

        # ================= PC 1024x768（断点边界） =================
        ctx, pg = ctx_for(b, st, su, 1024, 768, 1)
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1500)
        g2 = pg.evaluate("""() => {
          const tb = document.querySelector('#oaRoot .tabbar').getBoundingClientRect();
          const sc = document.querySelector('#oaRoot .screen').getBoundingClientRect();
          return {tab: {x: tb.x, w: tb.width, h: tb.height}, screen: {x: sc.x, w: sc.width}};
        }""")
        chk("P2 PC 1024（断点边界）：仍是左侧竖导航",
            g2["tab"]["x"] + g2["tab"]["w"] <= g2["screen"]["x"] + 2 and g2["tab"]["h"] > g2["tab"]["w"],
            g2)
        pg.screenshot(path=os.path.join(OUT, "pc-1024-home.png"))
        ctx.close()

        # ================= 手机 390（回归：不能被 PC 样式带跑） =================
        ctx, pg = ctx_for(b, st, su, 390, 844, 3)
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaInput", timeout=30_000)
        pg.wait_for_timeout(1500)
        g3 = pg.evaluate("""() => {
          const tb = document.querySelector('#oaRoot .tabbar').getBoundingClientRect();
          const sc = document.querySelector('#oaRoot .screen').getBoundingClientRect();
          return {tabY: tb.y, tabH: tb.height, tabW: tb.width, screenY: sc.y, screenH: sc.height};
        }""")
        chk("P3 手机 390：仍是单列，底栏在内容下方（横向铺满、纵向在下）",
            g3["tabY"] >= g3["screenY"] + g3["screenH"] - 4 and g3["tabW"] > g3["tabH"],
            g3)
        pg.screenshot(path=os.path.join(OUT, "mobile-390-regression.png"))
        ctx.close()

        b.close()

    print("\n%d/%d PASS" % (sum(results), len(results)))
    print("截图目录:", OUT)
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
