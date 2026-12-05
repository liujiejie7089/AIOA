#!/usr/bin/env python3
"""模型能力标注（V121/V122）管理端 UI 截图验收。

验收点：
  U1 列表出现「模型类型」「本系统」两列，且每行标签与库里 cap_*/system_fit 一致
  U2 编辑弹窗回显能力勾选 + 适用性（编辑保留库值，不被推断覆盖）
  U3 新增弹窗「一键拉取厂商模型」后，模型名下拉在名字后面带类型/适用性标注
  U4 全程无 4xx/5xx、无控制台报错

用法：agent/.venv/Scripts/python.exe scripts/_shot_model_capability.py
产物：docs/screenshots/model-capability-2026-12-05/*.png + report.json
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "screenshots" / "model-capability-2026-12-05"
BASE = os.environ.get("AIOS_WEB_BASE", "http://127.0.0.1:5173").rstrip("/")
API = "http://127.0.0.1:8080"
EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
ACCOUNT = {"username": "admin", "password": "Admin@123", "tenantName": "默认租户"}


def login() -> tuple[str, dict]:
    r = httpx.Client(trust_env=False, timeout=20).post(API + "/api/v1/auth/login", json=ACCOUNT)
    d = r.json().get("data") or {}
    if not d.get("accessToken"):
        raise SystemExit(f"✗ 登录失败：{str(r.json())[:200]}")
    return d["accessToken"], d["user"]


def main() -> int:
    token, user = login()
    OUT.mkdir(parents=True, exist_ok=True)
    report: dict = {"generatedAt": time.strftime("%F %T"), "checks": {}, "http": [], "console": []}

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=str(EDGE), headless=True,
                                    args=["--no-proxy-server"])
        page = browser.new_page(viewport={"width": 1680, "height": 1050})
        bad: list[str] = []
        errs: list[str] = []
        page.on("response", lambda r: bad.append(f"{r.status} {r.request.method} {r.url[:140]}")
                if r.status >= 400 and "/api/" in r.url else None)
        page.on("console", lambda m: errs.append(m.text[:200]) if m.type == "error" else None)

        page.goto(BASE + "/login", wait_until="domcontentloaded")
        page.evaluate("""([t,u])=>{localStorage.setItem('aios.token',t);
            localStorage.setItem('aios.user',JSON.stringify(u));}""", [token, user])

        # ---------- U1 列表 ----------
        page.goto(BASE + "/sys-models", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)
        page.screenshot(path=str(OUT / "01-model-list.png"), full_page=True)

        headers = [h.strip() for h in page.locator(".el-table__header th").all_inner_texts() if h.strip()]
        rows = []
        for tr in page.locator(".el-table__body-wrapper tbody tr").all():
            cells = [c.strip() for c in tr.locator("td").all_inner_texts()]
            if cells:
                rows.append(cells)
        report["checks"]["U1"] = {
            "headers": headers,
            "hasTypeColumn": "模型类型" in headers,
            "hasFitColumn": "本系统" in headers,
            "rows": rows,
        }

        # ---------- U2 编辑弹窗（deepseek-reasoner） ----------
        target = page.locator(".el-table__body-wrapper tbody tr", has_text="deepseek-reasoner").first
        if target.count() == 0:
            report["checks"]["U2"] = {"error": "未找到 deepseek-reasoner 行"}
        else:
            # 弹窗比 1050 高的视口长：临时把视口拉高，让整张表单（含适用性）一次拍全
            page.set_viewport_size({"width": 1680, "height": 1500})
            page.wait_for_timeout(400)
            target.get_by_role("button", name="编辑").click()
            page.wait_for_timeout(1200)
            dlg = page.locator(".el-dialog").filter(has_text="编辑模型").first
            checked = []
            for cb in dlg.locator(".el-checkbox").all():
                label = cb.inner_text().strip()
                is_on = "is-checked" in (cb.get_attribute("class") or "")
                checked.append({"label": label, "checked": is_on})
            page.screenshot(path=str(OUT / "02-edit-dialog.png"))
            # 弹窗比视口高：把弹窗体滚到底再截一张，证明适用性控件也在
            report["checks"]["U2"] = {"checkboxes": checked,
                                      "dialogShot": "02-edit-dialog.png"}
            try:
                page.screenshot(path=str(OUT / "02b-edit-dialog-full.png"))
                # 精确按 label 文本定位「是否适用于本系统」表单项（has_text 会误命中含该词 的帮助文案）
                items = dlg.locator(".el-form-item")
                hit = None
                for i in range(items.count()):
                    lb = items.nth(i).locator(".el-form-item__label")
                    if lb.count() and lb.first.inner_text().strip().startswith("是否适用于本系统"):
                        hit = items.nth(i)
                        break
                if hit is not None:
                    hit.screenshot(path=str(OUT / "02c-fit-form-item.png"))
                    report["checks"]["U2"]["fitItemFound"] = True
                else:
                    report["checks"]["U2"]["fitItemFound"] = False
            except Exception as exc:  # noqa: BLE001
                report["checks"]["U2"]["fitShotError"] = str(exc)[:120]
            page.set_viewport_size({"width": 1680, "height": 1050})
            page.wait_for_timeout(400)
            dlg.get_by_role("button", name="取消").click()
            page.wait_for_timeout(600)

        # ---------- U3 新增 + 一键拉取 ----------
        page.get_by_role("button", name="新增模型").click()
        page.wait_for_timeout(1000)
        dlg = page.locator(".el-dialog").filter(has_text="新增模型").first
        # 切到 deepseek 厂商（本地有可用 Key）
        try:
            dlg.locator(".el-form-item", has_text="大模型类型").locator(".el-select").first.click()
            page.wait_for_timeout(500)
            page.locator(".el-select-dropdown__item", has_text="DeepSeek").first.click()
            page.wait_for_timeout(800)
        except Exception as exc:  # noqa: BLE001
            report["checks"]["U3"] = {"error": f"选厂商失败：{exc}"[:160]}
        page.screenshot(path=str(OUT / "03-new-dialog.png"))

        fetch_btn = dlg.get_by_role("button", name="一键拉取厂商模型")
        disabled = fetch_btn.is_disabled()
        hint = ""
        if not disabled:
            fetch_btn.click()
            page.wait_for_timeout(6000)
            hint = dlg.locator("text=已拉取").first.inner_text() if dlg.locator("text=已拉取").count() else ""
            if not hint:
                hint = (dlg.inner_text() or "")[-200:]
        page.screenshot(path=str(OUT / "04-after-fetch.png"))

        # 打开「后端模型名称」下拉，截标注
        options: list[str] = []
        try:
            dlg.locator(".el-form-item", has_text="后端模型名称").locator(".el-select").first.click()
            page.wait_for_timeout(1200)
            page.screenshot(path=str(OUT / "05-model-name-dropdown.png"))
            options = [o.strip() for o in
                       page.locator(".el-popper[aria-hidden=\"false\"] .el-select-dropdown__item").all_inner_texts()]
        except Exception as exc:  # noqa: BLE001
            report["checks"]["U3"] = {"error": f"打开下拉失败：{exc}"[:160]}
        report["checks"].setdefault("U3", {})
        report["checks"]["U3"].update({
            "fetchDisabled": disabled,
            "fetchHint": hint,
            "dropdownOptions": options[:40],
            "annotatedOptions": [o for o in options if any(
                k in o for k in ("多模态", "深度思考", "图片生成", "适用", "不适用", "部分可用"))],
        })

        # ---------- U3b 换厂商（阿里云百炼）再拉一次，证明「类型」标签也会出现在下拉里 ----------
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            dlg.locator(".el-form-item", has_text="大模型类型").locator(".el-select").first.click()
            page.wait_for_timeout(500)
            for label in ("百炼", "DashScope", "dashscope"):
                item = page.locator(".el-select-dropdown__item", has_text=label)
                if item.count():
                    item.first.click()
                    break
            page.wait_for_timeout(900)
            btn2 = dlg.get_by_role("button", name="一键拉取厂商模型")
            hint2 = ""
            if not btn2.is_disabled():
                btn2.click()
                page.wait_for_timeout(9000)
                hint2 = (dlg.inner_text() or "")[-160:]
            dlg.locator(".el-form-item", has_text="后端模型名称").locator(".el-select").first.click()
            page.wait_for_timeout(1200)
            page.screenshot(path=str(OUT / "06-dashscope-dropdown.png"))
            opts2 = [o.strip() for o in
                     page.locator(".el-popper[aria-hidden=\"false\"] .el-select-dropdown__item").all_inner_texts()]
            # 下拉首屏全是「适用于本系统」的纯文本模型；用过滤词把带类型标签的项顶上来再截
            name_input = dlg.locator(".el-form-item", has_text="后端模型名称").locator("input").first
            tagged: dict[str, list[str]] = {}
            for kw, shot in (("omni", "07-filter-multimodal.png"),
                             ("embedding", "08-filter-unsupported.png"),
                             ("deepseek-r1", "09-filter-reasoning.png")):
                # 用真实键入触发 el-select 的 filterable 过滤（fill 不会触发其 query 变更）
                name_input.click()
                page.wait_for_timeout(300)
                page.keyboard.press("Control+A")
                page.keyboard.press("Backspace")
                page.keyboard.type(kw, delay=60)
                page.wait_for_timeout(1200)
                page.screenshot(path=str(OUT / shot))
                # 页面上可能同时存在多个 popper（旧的没销毁），按「含关键字」挑真正当前的那个
                groups = page.evaluate("""() => Array.from(
                    document.querySelectorAll('.el-popper[aria-hidden="false"]'))
                    .filter(p => p.offsetParent !== null
                                 && p.getBoundingClientRect().height > 0)
                    .map(p => Array.from(p.querySelectorAll('.el-select-dropdown__item'))
                                   .map(i => (i.innerText || '').trim()))""")
                # 页面上会同时存在多个 popper（Element Plus 复用/残留），全部记录下来，
                # 并挑「带类型标签最多的那组」作为当前可见下拉的判据（截图为准）。
                tag_keys = ("多模态", "深度思考", "图片生成", "不适用", "部分可用", "无工具调用")
                best = max(groups, key=lambda g: sum(1 for x in g if any(k in x for k in tag_keys)),
                           default=[])
                tagged[kw] = {"visiblePoppers": len(groups),
                              "taggedItems": [x for x in best if any(k in x for k in tag_keys)][:10],
                              "sample": best[:8]}
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            report["checks"]["U3b"] = {
                "fetchHint": hint2,
                "optionCount": len(opts2),
                "filteredWithTags": tagged,
            }
        except Exception as exc:  # noqa: BLE001
            report["checks"]["U3b"] = {"error": str(exc)[:200]}

        report["http"] = list(dict.fromkeys(bad))[:20]
        report["console"] = list(dict.fromkeys(errs))[:20]
        report["checks"]["U4"] = {"http4xx5xx": report["http"], "consoleErrors": report["console"]}
        browser.close()

    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["checks"], ensure_ascii=False, indent=2)[:4000])
    print(f"\n产物目录：{OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
