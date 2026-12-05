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
    page.wait_for_timeout(1500)


def probe(page) -> dict:
    return page.evaluate("""() => {
        // 真可见：父容器 display:none 时 getClientRects() 为空
        const vis = el => !!el && el.getClientRects().length > 0;
        const img = document.getElementById('oaRobotImg');
        const kpis = Array.from(document.querySelectorAll('#v-home .kpi-float'));
        const scenes = Array.from(document.querySelectorAll('#oaFeiyiScenes .feiyi-scene'));
        const ripple = document.querySelector('#oaRobot .panda-ripple');
        const plate = document.querySelector('#v-home .panda-nameplate');
        const chips = Array.from(document.querySelectorAll('#oaFeiyiChips .feiyi-chip'));
        const deco = document.querySelectorAll('.feiyi-stage-bg .fy-deco');
        const tabs = Array.from(document.querySelectorAll('#oaTabs .tab'));
        const title = document.getElementById('oaHomeTitle');
        const box = document.querySelector('#v-home .composer .box');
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
          plateVisible: vis(plate),
          plateText: plate ? plate.innerText.replace(/\\s+/g, ' ').trim() : '',
          chipCount: chips.length,
          chipVisible: chips.filter(vis).length,
          chipLabels: chips.filter(vis).map(c => c.innerText.replace(/\\s+/g,'').trim()),
          decoCount: deco.length,
          decoVisible: Array.from(deco).filter(vis).length,
          titleFont: title ? getComputedStyle(title).fontFamily : '',
          titleFill: title ? getComputedStyle(title).webkitTextFillColor : '',
          inputBorder: box ? getComputedStyle(box).borderTopColor : '',
          tabLabels: tabs.map(t => t.innerText.replace(/\\s+/g,'').trim()),
          tabOnLabel: (tabs.find(t => t.classList.contains('on')) || {}).innerText?.trim() || '',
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
        shot(page, "01", "feiyi-home", "四川非遗租户首页：熊猫 + 场景卡 + 无四卡")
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
    checks.append(("熊猫身份题签显示", f["plateVisible"] and "四川非遗" in (f["plateText"] or "")))
    expect_chips = ["查非遗", "找传承人", "看手工作坊", "了解生态保护"]
    checks.append(("四个蜀锦胶囊按钮文案正确", f["chipCount"] == 4 and f["chipVisible"] == 4
                   and f["chipLabels"] == expect_chips,
                   f"labels={f['chipLabels']}"))
    checks.append(("标题定制宋体+朱砂渐变字", "Songti" in (f["titleFont"] or "")
                   and "rgba(0, 0, 0, 0)" in (f["titleFill"] or ""),
                   f"font={f['titleFont']} fill={f['titleFill']}"))
    checks.append(("蜀锦装饰层（云纹/竹叶/芙蓉）", f["decoCount"] == 6 and f["decoVisible"] == 6,
                   f"deco={f['decoVisible']}/{f['decoCount']}"))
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
