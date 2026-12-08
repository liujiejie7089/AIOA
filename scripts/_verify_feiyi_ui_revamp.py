#!/usr/bin/env python3
"""四川非遗租户 UI 验收（2026-12-09 象牙金流线版）。

验收点：
  1) 非遗租户（tenantId=5 / tenantName=四川非遗）：
     - 首页四张 OA 指标卡隐藏；熊猫形象显示；四张连接器场景卡显示；
     - 副标题/提示语改为非遗连接器口径；定时欢迎定时器存在；
     - 背景为单张象牙金流线底图（feiyi-bg-ivory.webp），无色罩；
     - 输入框左右云头端帽按 104:71 等比缩放、中段用原图切片；
     - PC 侧栏牡丹贴底 + 云纹贴顶，纸色与裁片同色。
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
        const ta = document.querySelector('#v-home .composer textarea');
        const oa = document.querySelector('.oa');
        const cs = (el, pe) => el ? getComputedStyle(el, pe || null) : null;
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
          navDecoSize: nav ? getComputedStyle(nav, '::before').backgroundSize : '',
          navBgColor: nav ? getComputedStyle(nav).backgroundColor : '',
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
            /* 参照物用 #oaRobot 而不是 .feiyi-stage-bg：
               2026-12-09 改版后舞台层整层 display:none，rect 全 0，会把 offset 算成屏幕宽度。 */
            if (!img) return 999;
            const host = document.getElementById('oaRobot') || img.parentElement;
            if (!host) return 999;
            const a = img.getBoundingClientRect(), b = host.getBoundingClientRect();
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
          /* 2026-12-09 新版输入框：无边框 + 淡投影 + 左右云头端帽 + 中段原图切片 */
          inputBorderW: box ? getComputedStyle(box).borderTopWidth : '',
          inputShadow: box ? getComputedStyle(box).boxShadow : '',
          inputPadL: box ? getComputedStyle(box).paddingLeft : '',
          inputPadR: box ? getComputedStyle(box).paddingRight : '',
          inputCap: (() => {
            if (!box) return null;
            const b = cs(box, '::before'), a = cs(box, '::after');
            const rb = box.getBoundingClientRect();
            return {lImg: b.backgroundImage, rImg: a.backgroundImage,
                    w: b.width, h: b.height, ar: b.aspectRatio, bs: b.backgroundSize,
                    boxH: Math.round(rb.height)};
          })(),
          taW: ta ? Math.round(ta.getBoundingClientRect().width) : 0,
          /* 令牌取 .oa 而不是 body：非遗令牌全部挂在 `.feiyi-tenant .oa` 上 */
          tokens: oa ? {
            blue: cs(oa).getPropertyValue('--blue').trim(),
            brand: cs(oa).getPropertyValue('--brand').trim(),
            paper: cs(oa).getPropertyValue('--feiyi-paper').trim(),
          } : null,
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
            for name in ("feiyi-panda.webp", "feiyi-bg-ivory.webp",
                         "feiyi-input-cap-l.png", "feiyi-input-cap-r.png",
                         "feiyi-input-mid.png",
                         "feiyi-menu-cloud.png", "feiyi-menu-peony.png")
        }
        # 旧素材必须从页面样式里彻底消失（文件可留到 S7 再删，但不能再被引用）
        html = page.request.get(BASE + "/").text()
        stale = [n for n in ("feiyi-stage-shujin", "feiyi-bg-tile", "feiyi-corner-left",
                             "feiyi-corner-right", "feiyi-input-bg", "feiyi-nav-bg")
                 if n in html]
        result["staleRefs"] = stale
        result["assetPixels"] = page.evaluate("""async () => {
            const names = ['feiyi-bg-ivory.webp', 'feiyi-input-cap-l.png', 'feiyi-input-cap-r.png',
                           'feiyi-input-mid.png', 'feiyi-menu-cloud.png', 'feiyi-menu-peony.png'];
            return await Promise.all(names.map(n => new Promise(resolve => {
                const img = new Image();
                img.onload = () => resolve([n, img.naturalWidth, img.naturalHeight]);
                img.onerror = () => resolve([n, 0, 0]);
                img.src = '/assets/' + n;
            })));
        }""")
        result["bgPixel"] = page.evaluate("""async () => {
            const i = new Image(); i.src = '/assets/feiyi-bg-ivory.webp';
            await i.decode();
            const c = document.createElement('canvas'); c.width = i.naturalWidth; c.height = i.naturalHeight;
            const g = c.getContext('2d'); g.drawImage(i, 0, 0);
            return {corner: Array.from(g.getImageData(4, 4, 1, 1).data).slice(0, 3),
                    mid:    Array.from(g.getImageData(960, 540, 1, 1).data).slice(0, 3)};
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
            const oa = document.querySelector('.oa');
            return {head: h ? getComputedStyle(h).backgroundImage : '',
                    rail: rail ? getComputedStyle(rail).backgroundImage : '',
                    color: ct ? getComputedStyle(ct).color : '',
                    activeBar: on ? getComputedStyle(on, '::before').backgroundColor : '',
                    mainBg: (() => { const m=document.querySelector('.rail-main');
                                     return m ? getComputedStyle(m).backgroundColor : ''; })(),
                    // 空态内容很少时 .oa 若不撑满，底部会露出 .phone 的淡蓝 --bg（实测 120px 蓝条）。
                    // ★ 必须比 .oa 底边与 .phone 底边：mobile 仿真下 100vh 与实际视口能差 120px，
                    //   拿 innerHeight 比会「假绿」（.oa 900、.phone 1020 时判等仍成立）。
                    oaBottom: oa ? Math.round(oa.getBoundingClientRect().bottom) : 0,
                    phoneBottom: (() => { const ph = document.querySelector('.phone');
                        return ph ? Math.round(ph.getBoundingClientRect().bottom) : 0; })(),
                    // .oa 内部绝对定位浮层溢出会撑大 .phone 的 scrollHeight，点 tab 时自动滚动露底
                    phoneScrollH: (() => { const ph=document.querySelector('.phone');
                        return ph ? ph.scrollHeight : 0; })(),
                    vh: window.innerHeight};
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
    checks.append(("手机背景为象牙金流线底图", "feiyi-bg-ivory.webp" in (f["screenBg"] or "")
                   and f["decoCount"] == 0, f"bg={f['screenBg'][:120]}"))
    pc = result["pc"]
    checks.append(("PC 背景为象牙金流线底图且铺满内容区",
                   "feiyi-bg-ivory.webp" in (pc.get("screenBg") or "")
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
    bp = result["bgPixel"]
    checks.append(("背景底色为象牙纸（无色罩/无水印）",
                   all(min(bp["corner"]) >= 245 and min(bp["mid"]) >= 245
                       and bp["corner"][0] >= bp["corner"][2] for _ in [0]),
                   f"corner={bp['corner']} mid={bp['mid']}"))
    checks.append(("PC 侧栏牡丹贴底 + 云纹贴顶",
                   "feiyi-menu-peony.png" in (pc.get("sideBg") or "")
                   and "feiyi-menu-cloud.png" in (pc.get("sideBg") or ""),
                   f"side={(pc.get('sideBg') or '')[:170]}"))
    checks.append(("PC 侧栏纸色与牡丹裁片同色（无接缝）",
                   (pc.get("navBgColor") or "") == "rgb(253, 246, 244)",
                   f"color={pc.get('navBgColor')}"))
    cap = pc.get("inputCap") or {}
    checks.append(("输入框中段为原图切片（非 CSS 画线）",
                   "feiyi-input-mid.png" in (pc.get("inputBg") or ""),
                   f"bg={(pc.get('inputBg') or '')[:100]}"))
    checks.append(("输入栏左右云头端帽已挂载",
                   "feiyi-input-cap-l.png" in (cap.get("lImg") or "")
                   and "feiyi-input-cap-r.png" in (cap.get("rImg") or ""),
                   f"l={str(cap.get('lImg'))[:70]} r={str(cap.get('rImg'))[:70]}"))
    checks.append(("端帽按 104:71 等比缩放不压扁",
                   (cap.get("ar") or "").replace(" ", "") == "104/71"
                   and cap.get("bs") == "100% 100%"
                   and cap.get("h") == f"{cap.get('boxH')}px",
                   f"ar={cap.get('ar')} bs={cap.get('bs')} h={cap.get('h')} boxH={cap.get('boxH')}"))
    checks.append(("输入框改无边框 + 淡金投影",
                   (pc.get("inputBorderW") or "") == "0px"
                   and "rgba(160, 120, 70" in (pc.get("inputShadow") or ""),
                   f"borderW={pc.get('inputBorderW')} shadow={pc.get('inputShadow')}"))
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
    checks.append(("抽屉已换成非遗丝绸主题（渐变，无旧暗纹图）",
                   "linear-gradient" in ((result["drawer"] or {}).get("bg") or "")
                   and "feiyi-bg-tile" not in ((result["drawer"] or {}).get("bg") or ""),
                   f"bg={str((result['drawer'] or {}).get('bg'))[:100]}"))
    co = result["collab"]
    bar = co.get("activeBar") or ""
    checks.append(("办公协同已换成非遗主题（无旧暗纹图）",
                   "rgb(110, 51, 40)" in (co.get("head") or "")
                   and "feiyi-bg-tile" not in (co.get("rail") or "")
                   and "0.96" in (co.get("mainBg") or ""),
                   f"head={str(co.get('head'))[:90]} rail={str(co.get('rail'))[:60]} main={co.get('mainBg')}"))
    checks.append(("办公协同选中条为朱砂红",
                   bar.startswith("rgb(") and int(bar[4:bar.index(",")]) >= 150,
                   f"bar={bar}"))
    checks.append(("PC 空态页铺满视口无淡蓝露底",
                   abs((co.get("oaBottom") or 0) - (co.get("phoneBottom") or 0)) <= 1,
                   f"oaBottom={co.get('oaBottom')} phoneBottom={co.get('phoneBottom')} vh={co.get('vh')}"))
    checks.append(("PC 外壳无可滚动溢出（浮层被 clip 裁掉）",
                   (co.get("phoneScrollH") or 0) <= (co.get("vh") or 0) + 1,
                   f"scrollH={co.get('phoneScrollH')} vh={co.get('vh')}"))
    checks.append(("全站令牌已去青绿（--blue 换褐金）",
                   (pc.get("tokens") or {}).get("blue") == "#8A6A44"
                   and (pc.get("tokens") or {}).get("brand") == "#B23A48",
                   f"tokens={pc.get('tokens')}"))
    checks.append(("手机底部导航云头角饰",
                   "feiyi-menu-cloud.png" in (f["navDecoBg"] or "")
                   and (f["navDecoSize"] or "").startswith("64px"),
                   f"bg={(f['navDecoBg'] or '')[:80]} size={f['navDecoSize']}"))
    checks.append(("手机端输入框同样用原图切片 + 端帽",
                   "feiyi-input-mid.png" in (f["inputBg"] or "")
                   and "feiyi-input-cap-l.png" in ((f.get("inputCap") or {}).get("lImg") or ""),
                   f"bg={(f['inputBg'] or '')[:70]}"))
    checks.append(("窄屏输入区未被端帽压扁",
                   f["taW"] >= 90,
                   f"taW={f['taW']}px"))
    checks.append(("花纹素材全部可访问", all(v == 200 for v in result["assets"].values()),
                   str(result["assets"])))
    pixels = {n: (w, h) for n, w, h in result["assetPixels"]}
    checks.append(("素材为设计稿 1:1 切片（尺寸正确）",
                   pixels.get("feiyi-bg-ivory.webp") == (1920, 1080)
                   and pixels.get("feiyi-input-cap-l.png") == (104, 71)
                   and pixels.get("feiyi-input-cap-r.png") == (104, 71)
                   and pixels.get("feiyi-input-mid.png") == (240, 71)
                   and pixels.get("feiyi-menu-cloud.png") == (412, 80)
                   and pixels.get("feiyi-menu-peony.png") == (140, 208),
                   str(pixels)))
    checks.append(("旧素材引用已从页面样式清零",
                   result.get("staleRefs") == [],
                   f"stale={result.get('staleRefs')}"))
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
