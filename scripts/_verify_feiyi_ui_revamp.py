#!/usr/bin/env python3
"""四川非遗租户 UI 改版 H5 截图验收（2026-12-02）。

验收点：
  1) 非遗租户（tenantId=5 / tenantName=四川非遗）：
     - 首页四张 OA 指标卡隐藏；熊猫形象显示；四张连接器场景卡显示；
     - 副标题/提示语改为非遗连接器口径；定时欢迎定时器存在。
  2) 普通租户：四卡仍在、机器人仍是原 base64、无场景卡（零影响）。

关键点：页面 init() 会用 /auth/me 的真实返回覆盖 sessionStorage 里注入的 user，
所以这里用 page.route mock /auth/me 返回 tenantId=5，才能稳定触发前端门控。

用法：
  AIOS_TEST_TOKEN=<JWT> agent/.venv/Scripts/python.exe scripts/_verify_feiyi_ui_revamp.py
产物：docs/screenshots/feiyi-ui-revamp-2026-12-02/
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = os.environ.get("AIOS_H5_BASE", "http://127.0.0.1:5181")
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
OUT = ROOT / "docs" / "screenshots" / "feiyi-ui-revamp-2026-12-02"
OUT.mkdir(parents=True, exist_ok=True)

TOKEN = os.environ.get("AIOS_TEST_TOKEN")
if not TOKEN:
    print("缺少 AIOS_TEST_TOKEN", file=sys.stderr)
    sys.exit(2)

FEIYI_ME = {"id": 42, "username": "scfy_admin", "nickname": "非遗管理员",
            "roles": ["ROLE_TENANT_ADMIN", "ROLE_MEMBER"],
            "tenantId": 5, "tenantName": "四川非遗", "accessLevel": "ADMIN"}
NORMAL_ME = {"id": 4, "username": "fagai_admin", "nickname": "发改管理员",
             "roles": ["ROLE_ORG_ADMIN", "ROLE_MEMBER"],
             "tenantId": 2, "tenantName": "某某市某某区大数据管理局", "accessLevel": "ADMIN"}

rows: list[dict] = []


def shot(page, no: str, name: str, note: str = "") -> None:
    path = OUT / f"{no}-{name}.png"
    page.screenshot(path=str(path))
    rows.append({"no": no, "name": name, "note": note,
                 "shot": str(path.relative_to(ROOT)).replace("\\", "/")})
    print(f"SHOT {no} {name} {note}")


def set_me(page, me: dict):
    """注册 /auth/me 的 mock（返回信封，API.req 会解包 data）。"""
    page.unroute("**/v1/auth/me")
    page.route("**/v1/auth/me", lambda route: route.fulfill(
        status=200, content_type="application/json",
        body=json.dumps({"code": 0, "data": me}, ensure_ascii=False)))


def inject(page, me: dict) -> None:
    set_me(page, me)
    page.evaluate("""([token, user]) => {
        sessionStorage.setItem('aios_session', JSON.stringify({token, user}));
        localStorage.setItem('aios_think_mode', '0');
    }""", [TOKEN, me])
    page.reload(wait_until="domcontentloaded")
    page.wait_for_timeout(3200)
    page.evaluate("() => { if (typeof oaSetMode === 'function') oaSetMode('oa'); }")
    # 等「已切换到新版」toast 自行消失，避免盖住输入栏截图
    page.wait_for_timeout(4200)


def probe(page) -> dict:
    return page.evaluate("""() => {
        // 真可见：父容器 display:none 时 getClientRects() 为空
        const vis = el => !!el && el.getClientRects().length > 0;
        const img = document.getElementById('oaRobotImg');
        const kpis = Array.from(document.querySelectorAll('#v-home .kpi-float'));
        const scenes = Array.from(document.querySelectorAll('#oaFeiyiScenes .feiyi-scene'));
        const ripple = document.querySelector('#oaRobot .panda-ripple');
        const plate = document.querySelectorAll('#v-home .panda-nameplate');
        const chips = Array.from(document.querySelectorAll('#oaFeiyiChips .feiyi-chip'));
        const deco = document.querySelectorAll('.feiyi-stage-bg .fy-deco');
        const tabs = Array.from(document.querySelectorAll('#oaTabs .tab'));
        const title = document.getElementById('oaHomeTitle');
        const box = document.querySelector('#v-home .composer .box');
        const composer = document.querySelector('#v-home .composer');
        const assist = document.querySelector('#v-home .assist');
        const stage = document.querySelector('#v-home .feiyi-stage-bg');
        const nav = document.getElementById('oaTabs');
        const screen = document.querySelector('.oa .screen');
        const think = document.getElementById('oaThinkChip');
        const kb = document.getElementById('oaKbChip');
        return {
          feiyiBody: document.body.classList.contains('feiyi-tenant'),
          feiyiAttr: document.documentElement.getAttribute('data-feiyi-tenant'),
          title: (document.getElementById('oaHomeTitle')||{}).textContent,
          sub: (document.getElementById('oaHomeSub')||{}).textContent,
          hint: (document.getElementById('oaHint')||{}).textContent.trim(),
          imgSrc: img ? img.getAttribute('src').slice(0, 60) : '',
          isPanda: !!img && img.classList.contains('is-panda'),
          imgNatural: img ? (img.naturalWidth + 'x' + img.naturalHeight) : '',
          kpiCount: kpis.length,
          kpiVisible: kpis.filter(vis).length,
          sceneCount: scenes.length,
          sceneVisible: scenes.filter(vis).length,
          sceneLabels: scenes.filter(vis).map(s => s.querySelector('b')?.textContent),
          rippleVisible: vis(ripple),
          rippleAnim: ripple ? getComputedStyle(ripple.querySelector('i')).animationName : '',
          plateCount: plate.length,
          plateVisible: Array.from(plate).filter(vis).length,
          chipCount: chips.length,
          chipVisible: chips.filter(vis).length,
          chipLabels: chips.filter(vis).map(c => c.innerText.replace(/\\s+/g,'').trim()),
          decoCount: deco.length,
          decoVisible: Array.from(deco).filter(vis).length,
          stageBg: stage ? getComputedStyle(stage).backgroundImage : '',
          stageSize: stage ? getComputedStyle(stage).backgroundSize : '',
          assistBg: assist ? getComputedStyle(assist).backgroundImage : '',
          inputBg: box ? getComputedStyle(box).backgroundImage : '',
          inputBoxOverflow: box ? getComputedStyle(box).overflow : '',
          composerBg: composer ? getComputedStyle(composer).backgroundImage : '',
          navDecoBg: nav ? getComputedStyle(nav, '::before').backgroundImage : '',
          screenBg: screen ? getComputedStyle(screen).backgroundImage : '',
          screenSize: screen ? getComputedStyle(screen).backgroundSize : '',
          sideBg: (() => { const s=document.querySelector('.oa .tabbar');
                           return s ? getComputedStyle(s).backgroundImage : ''; })(),
          chipBoxes: chips.filter(vis).map(c => {
            const r = c.getBoundingClientRect();
            return [Math.round(r.width), Math.round(r.height), getComputedStyle(c).paddingLeft];
          }),
          pandaPct: img && img.parentElement ? Math.round(
            img.getBoundingClientRect().width / img.parentElement.getBoundingClientRect().width * 100) : 0,
          pandaOffset: (() => {
            if (!img || !stage) return 999;
            const a = img.getBoundingClientRect(), b = stage.getBoundingClientRect();
            return Math.round((a.left + a.width / 2) - (b.left + b.width / 2));
          })(),
          thinkStyle: think ? {
            radius: getComputedStyle(think).borderRadius,
            border: getComputedStyle(think).borderTopColor,
            bg: getComputedStyle(think).backgroundImage,
            color: getComputedStyle(think).color,
            height: Math.round(think.getBoundingClientRect().height),
          } : null,
          kbStyle: kb ? {color: getComputedStyle(kb).color} : null,
          titleFont: title ? getComputedStyle(title).fontFamily : '',
          titleFill: title ? getComputedStyle(title).webkitTextFillColor : '',
          inputBorder: box ? getComputedStyle(box).borderTopColor : '',
          // 只读文本节点，忽略 .cnt 数字角标（任务数会随测试数据变化）
          tabLabels: tabs.map(t => Array.from(t.childNodes).filter(n => n.nodeType === 3)
                                        .map(n => n.textContent).join('').replace(/\\s+/g,'')),
          tabOnLabel: Array.from((tabs.find(t => t.classList.contains('on')) || {childNodes: []}).childNodes)
                        .filter(n => n.nodeType === 3).map(n => n.textContent).join('').replace(/\\s+/g,''),
          hasWaveTimer: !!(window.applyTenantTheme && applyTenantTheme._waveTimer),
        };
    }""")


def main() -> int:
    result = {"base": BASE, "feiyi": None, "normal": None, "checks": [], "shots": rows}
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server"])
        ctx = browser.new_context(viewport={"width": 430, "height": 932},
                                  device_scale_factor=2, is_mobile=True, has_touch=True)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        page.goto(BASE + "/", wait_until="domcontentloaded")
        inject(page, FEIYI_ME)
        f = probe(page)
        result["feiyi"] = f
        result["assets"] = {
            name: page.request.get(f"{BASE}/assets/{name}").status
            for name in ("feiyi-panda.webp", "feiyi-stage-shujin.jpg",
                         "feiyi-corner-left.png", "feiyi-corner-right.png",
                         "feiyi-corner-left-bottom.png", "feiyi-corner-right-bottom.png",
                         "feiyi-bg-tile.png", "feiyi-input-bg.png", "feiyi-nav-bg.png")
        }
        result["assetPixels"] = page.evaluate("""async () => {
            const names = ['feiyi-stage-shujin.jpg', 'feiyi-bg-tile.png', 'feiyi-input-bg.png'];
            return await Promise.all(names.map(n => new Promise(resolve => {
                const img = new Image();
                img.onload = () => resolve([n, img.naturalWidth, img.naturalHeight]);
                img.onerror = () => resolve([n, 0, 0]);
                img.src = '/assets/' + n;
            })));
        }""")
        result["bgPixel"] = page.evaluate("""async () => {
            const i = new Image(); i.src = '/assets/feiyi-stage-shujin.jpg';
            await i.decode();
            const c = document.createElement('canvas'); c.width = i.naturalWidth; c.height = i.naturalHeight;
            c.getContext('2d').drawImage(i, 0, 0);
            const d = c.getContext('2d').getImageData(60, 30, 1, 1).data;
            return [d[0], d[1], d[2]];
        }""")
        shot(page, "01", "feiyi-home", "四川非遗租户首页：重绘清晰纹样 + 无题签")
        print("FEIYI", json.dumps(f, ensure_ascii=False))

        page.evaluate("() => { const r=document.getElementById('oaRobot'); if(r) r.classList.add('waving'); }")
        page.wait_for_timeout(300)
        wave = page.evaluate("""() => {
            const r=document.getElementById('oaRobot');
            const b=r ? r.querySelector('.r-bob') : null;
            return b ? getComputedStyle(b).animationName : '';
        }""")
        result["waveAnimName"] = wave
        shot(page, "02", "panda-waving", f"熊猫欢迎动效 animationName={wave}")
        page.evaluate("() => { const r=document.getElementById('oaRobot'); if(r) r.classList.remove('waving'); }")

        page.evaluate("() => { const s=document.querySelector('#oaFeiyiChips .feiyi-chip'); if(s) s.click(); }")
        page.wait_for_timeout(600)
        # 点击快捷问会直接 oaSend（输入框随即清空），因此断言看对话坞是否出现该问法
        dock = page.evaluate("() => document.getElementById('oaDockList').innerText || ''")
        result["sceneClickFilled"] = ("国家级非遗代表性项目" in dock) or \
                                     ("四川省有哪些国家级非遗" in dock)
        shot(page, "03", "chip-click", "点底部快捷问：直接发起非遗项目问法对话")

        # PC 端复核：重新注入并刷新，回到非对话态再看花纹与四胶囊
        page.set_viewport_size({"width": 1280, "height": 900})
        inject(page, FEIYI_ME)
        # 刷新会恢复上一条会话；直接收起对话态并清空对话坞，拿干净首页截图
        page.evaluate("""() => {
            if (typeof oaSetChatting === 'function') oaSetChatting(false);
            const list = document.getElementById('oaDockList'); if (list) list.innerHTML = '';
            const home = document.getElementById('v-home'); if (home) home.classList.remove('chatting');
        }""")
        page.wait_for_timeout(700)
        result["pc"] = probe(page)
        shot(page, "08", "shujin-1to1-pc", "PC 首屏：蜀锦花纹 + 放大熊猫 + 输入栏样式不溢出")

        # 子页面主题：抽屉 / 办公协同（用户截图指出的白蓝组件）
        # oaOpenDrawer 在 IIFE 内，不是全局函数；点顶栏「目录」按钮才是真实入口
        page.click("#oaLeft")
        page.wait_for_timeout(900)
        result["drawer"] = page.evaluate("""() => {
            const d = document.getElementById('oaDrawer');
            const item = document.querySelector('#oaDrawer .dnav-item.on');
            return {bg: d ? getComputedStyle(d).backgroundImage : '',
                    onBg: item ? getComputedStyle(item).backgroundImage : ''};
        }""")
        shot(page, "09", "drawer-theme", "抽屉：米白丝绸 + 蜀锦暗纹")
        page.click("#oaOverlay")
        page.click('#oaTabs .tab[data-view="collab"]')
        page.wait_for_timeout(900)
        result["collab"] = page.evaluate("""() => {
            const h = document.querySelector('.collab-head');
            const rail = document.getElementById('oaRail');
            const ct = document.querySelector('.collab-head .ct');
            const on = document.querySelector('#oaRail .rail-item.on');
            return {head: h ? getComputedStyle(h).backgroundImage : '',
                    rail: rail ? getComputedStyle(rail).backgroundImage : '',
                    color: ct ? getComputedStyle(ct).color : '',
                    activeBar: on ? getComputedStyle(on, '::before').backgroundColor : '',
                    mainBg: (() => { const m=document.querySelector('.rail-main');
                                     return m ? getComputedStyle(m).backgroundColor : ''; })()};
        }""")
        shot(page, "10", "collab-theme", "办公协同：朱砂标题条 + 米白导轨")
        page.set_viewport_size({"width": 430, "height": 932})

        inject(page, NORMAL_ME)
        n = probe(page)
        result["normal"] = n
        shot(page, "04", "normal-tenant-home", "普通租户首页：原四卡 + 原机器人（零影响）")
        print("NORMAL", json.dumps(n, ensure_ascii=False))

        result["pageErrors"] = errors
        browser.close()

    checks = []
    f = result["feiyi"]
    checks.append(("非遗主题生效", f["feiyiBody"] and f["feiyiAttr"] == "1"))
    checks.append(("首页副标题非遗口径", "一键查" in (f["sub"] or "")))
    checks.append(("提示语非遗口径", "熊猫" in (f["hint"] or "")))
    checks.append(("熊猫形象已加载", f["isPanda"] and "feiyi-panda" in f["imgSrc"] and f["imgNatural"].startswith("596")))
    checks.append(("四个OA指标卡隐藏", f["kpiVisible"] == 0))
    checks.append(("熊猫四周四卡已移除", f["sceneVisible"] == 0))
    checks.append(("水面涟漪显示且有呼吸动画", f["rippleVisible"] and "ripple" in (f["rippleAnim"] or "")))
    checks.append(("熊猫身份题签已移除", f["plateCount"] == 0 and f["plateVisible"] == 0))
    expect_chips = ["查非遗", "找传承人", "看手工作坊", "了解生态保护"]
    checks.append(("四个蜀锦胶囊按钮文案正确", f["chipCount"] == 4 and f["chipVisible"] == 4
                   and f["chipLabels"] == expect_chips,
                   f"labels={f['chipLabels']}"))
    checks.append(("标题定制宋体+朱砂渐变字", "Songti" in (f["titleFont"] or "")
                   and "rgba(0, 0, 0, 0)" in (f["titleFill"] or ""),
                   f"font={f['titleFont']} fill={f['titleFill']}"))
    checks.append(("主图花纹来自参考图 1:1", "feiyi-stage-shujin.jpg" in (f["stageBg"] or "")
                   and f["decoCount"] == 0, f"bg={f['stageBg'][:120]}"))
    pc = result["pc"]
    checks.append(("PC 主图铺满整块内容区", "feiyi-stage-shujin.jpg" in (pc.get("screenBg") or "")
                   and "cover" in (pc.get("screenSize") or "")
                   and pc.get("stageBg") == "none",
                   f"size={pc.get('screenSize')} stage={pc.get('stageBg')}"))
    checks.append(("PC 背景不加罩色保留原图颜色",
                   "linear-gradient" not in (pc.get("screenBg") or ""),
                   f"bg={(pc.get('screenBg') or '')[-130:]}"))
    checks.append(("输入栏样式不超出输入框（composer 无矩形罩色）",
                   (pc.get("composerBg") or "") == "none"
                   and (pc.get("inputBoxOverflow") or "") in ("hidden", "clip"),
                   f"composerBg={pc.get('composerBg')} overflow={pc.get('inputBoxOverflow')}"))
    checks.append(("背景左上角水印已去除",
                   sum(result["bgPixel"]) / 3 < 130,
                   f"pixel={result['bgPixel']}"))
    checks.append(("PC 四角花纹对称且暗纹贯穿背景",
                   all(k in (pc.get("screenBg") or "") for k in (
                       "feiyi-corner-left.png", "feiyi-corner-right.png",
                       "feiyi-corner-left-bottom.png", "feiyi-corner-right-bottom.png"))
                   and "feiyi-bg-tile.png" in (pc.get("sideBg") or ""),
                   f"bg={(pc.get('screenBg') or '')[:160]} side={(pc.get('sideBg') or '')[:80]}"))
    checks.append(("PC 快问按钮紧凑无多余留白",
                   len(pc.get("chipBoxes") or []) == 4
                   and all(80 <= w <= 170 and h <= 36 and pad == "13px"
                           for w, h, pad in pc["chipBoxes"]),
                   f"boxes={pc.get('chipBoxes')}"))
    ts, ks = pc.get("thinkStyle") or {}, pc.get("kbStyle") or {}
    checks.append(("PC 思考/知识库按钮同步蜀锦规范",
                   "999px" in (ts.get("radius") or "")
                   and "201, 160, 99" in (ts.get("border") or "")
                   and "gradient" in (ts.get("bg") or "")
                   and ts.get("height") == 26
                   and ks.get("color") == "rgb(107, 58, 46)",
                   f"think={ts} kb={ks}"))
    checks.append(("PC 熊猫放大且严格居中、无竹枝",
                   pc.get("pandaPct", 0) >= 105 and abs(pc.get("pandaOffset", 999)) <= 3,
                   f"panda={pc.get('pandaPct')}% offset={pc.get('pandaOffset')}px"))
    checks.append(("抽屉已换成非遗丝绸主题",
                   "feiyi-bg-tile.png" in ((result["drawer"] or {}).get("bg") or ""),
                   f"bg={str((result['drawer'] or {}).get('bg'))[:100]}"))
    co = result["collab"]
    checks.append(("办公协同已换成非遗主题",
                   "rgb(110, 51, 40)" in (co.get("head") or "")
                   and "feiyi-bg-tile.png" in (co.get("rail") or "")
                   and "178, 58, 72" in (co.get("activeBar") or "")
                   and "0.96" in (co.get("mainBg") or ""),
                   f"head={str(co.get('head'))[:90]} bar={co.get('activeBar')} main={co.get('mainBg')}"))
    checks.append(("顶部芙蓉/竹叶角花 1:1", "feiyi-corner-left.png" in (f["screenBg"] or "")
                   and "feiyi-corner-right.png" in (f["screenBg"] or "")))
    checks.append(("输入栏织锦花纹 1:1", "feiyi-input-bg.png" in (f["inputBg"] or "")))
    checks.append(("底部导航竹叶/芙蓉花纹 1:1", "feiyi-nav-bg.png" in (f["navDecoBg"] or "")))
    checks.append(("花纹素材全部可访问", all(v == 200 for v in result["assets"].values()),
                   str(result["assets"])))
    pixels = {n: (w, h) for n, w, h in result["assetPixels"]}
    checks.append(("纹样为高清重绘非截图放大",
                   pixels.get("feiyi-stage-shujin.jpg") == (1920, 1080)
                   and pixels.get("feiyi-bg-tile.png") == (240, 240)
                   and pixels.get("feiyi-input-bg.png") == (1200, 100),
                   str(pixels)))
    checks.append(("输入栏暖金描边", "201, 160, 99" in (f["inputBorder"] or ""),
                   f"border={f['inputBorder']}"))
    checks.append(("底部导航顺序与首页朱砂高亮",
                   f["tabLabels"] == ["首页", "任务", "知识库", "部门", "我的"]
                   and f["tabOnLabel"] == "首页",
                   f"tabs={f['tabLabels']} on={f['tabOnLabel']}"))
    checks.append(("定时欢迎定时器已建", f["hasWaveTimer"]))
    checks.append(("欢迎动效keyframes绑定", result.get("waveAnimName") == "panda-wave"))
    checks.append(("快捷问点击发起对话", result.get("sceneClickFilled") is True))
    n = result["normal"]
    checks.append(("普通租户无非遗主题", not n["feiyiBody"] and n["feiyiAttr"] == "0"))
    checks.append(("普通租户四卡保留", n["kpiVisible"] == 4))
    checks.append(("普通租户无场景卡", n["sceneVisible"] == 0))
    checks.append(("普通租户原机器人形象", not n["isPanda"] and "base64" in n["imgSrc"]))
    checks.append(("无页面JS错误", len(result["pageErrors"]) == 0))
    result["checks"] = [{"name": c[0], "pass": bool(c[1]),
                         "detail": c[2] if len(c) > 2 else ""} for c in checks]

    (OUT / "report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    failed = [c for c in result["checks"] if not c["pass"]]
    print("\n===== CHECKS =====")
    for c in result["checks"]:
        print(("PASS " if c["pass"] else "FAIL ") + c["name"])
    if result["pageErrors"]:
        print("PAGE ERRORS:", result["pageErrors"][:5])
    print(f"\nRESULT {'PASS' if not failed else 'FAIL'} ({len(checks)-len(failed)}/{len(checks)})")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
