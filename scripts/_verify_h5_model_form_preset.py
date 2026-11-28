# -*- coding: utf-8 -*-
"""用户端 H5「配置自定义模型」表单全预设化真机验收（2026-11-27）。

用户要求：除 API Key 外，所有配置项都改为下拉 / 单选 / 预设选项，不再要求用户自由输入。
管理端 PlatformConfigView 已验收（24/24），本脚本验收 H5 侧 create 表单。

判据来自真实 DOM / 真实接口 / 真实数据库：
  H1 高级参数区块内除勾选项外没有任何文本输入框（配置项全是 select）
  H2 接口地址是下拉，候选 ≥ 3，含「留空 = 用该供应商默认地址」
  H3 模型名是下拉，候选 = 该供应商模型 + 「留空」
  H4 切供应商（Kimi）后地址/模型随之切换，候选里不再有上一家的模型
  H4b 自建/私有部署（custom）仍可手输模型名，切回云厂商又变回纯下拉（原有功能不被砍掉）
  H5 温度 / top_p / max_tokens / 超时 / 重试 五项都是下拉，首项都是「留空 = …」
  H6 真提交：选中的档位确实落库（temperature / max_tokens / timeout / retry）
产物：docs/screenshots/h5-model-form-preset-2026-11-27/
"""
import json
import os
import sys
import time

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx
import pymysql
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "h5-model-form-preset-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
USER = ("zhangsan", "User@123")
CRED_NAME = "预设表单验收-%d" % int(time.time())
FAKE_KEY = "sk-h5-preset-%d" % int(time.time())

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:220]) if detail else ""))


def data(r):
    body = r.json()
    if body.get("code") != 0:
        raise RuntimeError(str(body.get("message") or body)[:200])
    return body.get("data")


def opts_of(pg, sel):
    return pg.eval_on_selector(sel, "e => Array.from(e.options).map(o => [o.value, o.textContent.trim()])")


def main():
    os.makedirs(OUT, exist_ok=True)
    s = httpx.Client(timeout=60, trust_env=False, follow_redirects=True)
    login = s.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]})
    tok = data(login)["accessToken"]
    user = data(login).get("user") or {}
    uh = {"Authorization": "Bearer " + tok}
    session = json.dumps({"token": tok, "user": user}, ensure_ascii=False)

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        pg = ctx.new_page()
        # 本机不通 Google Fonts：不拦掉截图会卡在 waiting for fonts（与功能无关）
        pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaModelChip", timeout=30_000)
        pg.wait_for_timeout(1200)
        pg.locator("#oaModelChip").click()
        pg.wait_for_selector("#oaModelSheetBody", timeout=30_000)
        pg.wait_for_timeout(900)
        pg.locator("#oaModelNew").click()
        pg.wait_for_selector("#mfProvider", timeout=15_000)
        pg.wait_for_timeout(500)

        # 展开「高级参数」，否则里面的字段不在可交互状态
        pg.eval_on_selector("details.mod-adv", "e => e.open = true")
        pg.wait_for_timeout(400)
        pg.screenshot(path=os.path.join(OUT, "form-top.png"))

        # ---------- H1 高级参数内没有自由输入框 ----------
        free = pg.evaluate("""() => Array.from(
            document.querySelectorAll('#oaModelSheetBody .mod-adv-body input')
        ).filter(e => ['checkbox','radio'].indexOf(e.type) < 0).map(e => ({type: e.type, id: e.id}))""")
        chk("H1 高级参数内除勾选项外没有文本输入框", free == [], free)

        # ---------- H2 / H3 地址与模型名是下拉 ----------
        base_opts = opts_of(pg, "#mfBase")
        chk("H2 接口地址是下拉且含「留空」与自建网关候选",
            len(base_opts) >= 3 and base_opts[0][0] == "" and "留空" in base_opts[0][1]
            and any("127.0.0.1" in v for v, _ in base_opts),
            {"n": len(base_opts), "first": base_opts[:3]})

        prov0 = pg.eval_on_selector("#mfProvider", "e => e.value")
        model_opts = opts_of(pg, "#mfModel")
        chk("H3 模型名是下拉且候选来自当前供应商",
            model_opts[0][0] == "" and len(model_opts) >= 2, {"provider": prov0, "opts": model_opts})

        # ---------- H4 切供应商联动 ----------
        pg.select_option("#mfProvider", "moonshot")
        pg.wait_for_timeout(500)
        base_after = pg.eval_on_selector("#mfBase", "e => e.value")
        model_after = pg.eval_on_selector("#mfModel", "e => e.value")
        model_list = opts_of(pg, "#mfModel")
        chk("H4 切到 Kimi 后地址/模型跟着换，且不再出现上一家的模型",
            base_after == "https://api.moonshot.cn/v1" and model_after == "kimi-k3"
            and not any("deepseek" in v for v, _ in model_list),
            {"base": base_after, "model": model_after, "opts": model_list[:4]})
        pg.screenshot(path=os.path.join(OUT, "form-moonshot.png"))

        # ---------- H4b 私有部署仍可手输模型名（「保持原有功能不变」的例外，必须验证） ----------
        pg.select_option("#mfProvider", "custom")
        pg.wait_for_timeout(500)
        custom_tag = pg.eval_on_selector("#mfModel", "e => e.tagName.toLowerCase()")
        custom_list = pg.eval_on_selector("#mfModel", "e => e.getAttribute('list') || ''")
        n_datalist = pg.evaluate("() => (document.querySelectorAll('#mfModelList option') || []).length")
        pg.fill("#mfModel", "my-finetune-v3")
        typed_val = pg.eval_on_selector("#mfModel", "e => e.value")
        pg.select_option("#mfProvider", "deepseek")
        pg.wait_for_timeout(500)
        back_tag = pg.eval_on_selector("#mfModel", "e => e.tagName.toLowerCase()")
        chk("H4b 自建/私有部署仍可手输模型名，云厂商仍是纯下拉",
            custom_tag == "input" and custom_list == "mfModelList" and n_datalist >= 3
            and typed_val == "my-finetune-v3" and back_tag == "select",
            {"customTag": custom_tag, "list": custom_list, "datalist": n_datalist,
             "typed": typed_val, "backToCloud": back_tag})
        pg.screenshot(path=os.path.join(OUT, "form-custom-free-model.png"))

        # ---------- H5 五个调优项都是下拉 ----------
        need = {"#mfTemp": "温度", "#mfTopP": "top_p", "#mfMaxTok": "max_tokens",
                "#mfTimeout": "超时", "#mfRetry": "重试"}
        bad = {}
        for sel in need:
            tag = pg.eval_on_selector(sel, "e => e.tagName.toLowerCase()")
            first = opts_of(pg, sel)[0]
            if tag != "select" or first[0] != "" or "留空" not in first[1]:
                bad[sel] = {"tag": tag, "first": first}
        chk("H5 温度 / top_p / max_tokens / 超时 / 重试 都是下拉且首项为「留空」", bad == {}, bad)

        # ---------- H6 真提交，验证档位真的落库 ----------
        pg.select_option("#mfProvider", "deepseek")
        pg.wait_for_timeout(400)
        pg.fill("#mfName", CRED_NAME)
        pg.fill("#mfKey", FAKE_KEY)
        pg.select_option("#mfTemp", "0.7")
        pg.select_option("#mfTopP", "0.9")
        pg.select_option("#mfMaxTok", "2048")
        pg.select_option("#mfTimeout", "60")
        pg.select_option("#mfRetry", "3")
        pg.wait_for_timeout(200)
        pg.screenshot(path=os.path.join(OUT, "form-filled.png"))
        pg.locator("#mfSave").click()
        pg.wait_for_timeout(2500)
        pg.screenshot(path=os.path.join(OUT, "after-save.png"))

        db = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="",
                             database="aios", charset="utf8mb4")
        try:
            with db.cursor() as cur:
                cur.execute("""SELECT provider_key, base_url, model_name, temperature, top_p,
                                      max_tokens, timeout_seconds, retry_attempts, api_key_cipher, deleted_at
                               FROM model_credential WHERE name=%s ORDER BY id DESC LIMIT 1""", (CRED_NAME,))
                row = cur.fetchone()
        finally:
            db.close()
        chk("H6 提交成功且档位按选择落库",
            bool(row) and row[0] == "deepseek" and row[1] == "https://api.deepseek.com"
            and row[2] == "deepseek-chat" and str(row[3]) == "0.70" and str(row[4]) == "0.900"
            and row[5] == 2048 and row[6] == 60 and row[7] == 3 and row[9] is None,
            row[:8] if row else None)
        chk("H6b 密钥加密落库（既不空也不是明文）",
            bool(row) and bool(row[8]) and FAKE_KEY not in str(row[8]), str(row[8])[:14] if row else None)

        # 现场恢复：删掉这条验收凭据
        creds = data(s.get(API + "/model-credentials", headers=uh)) or {}
        items = (creds.get("mine") or []) + (creds.get("company") or [])
        hit = next((c for c in items if c.get("name") == CRED_NAME), None)
        if hit:
            s.delete(API + "/model-credentials/%s" % hit.get("id"), headers=uh)
        print("[cleanup] 已删除验收凭据：%s" % (hit or {}).get("id"))

        pg.close(); ctx.close(); b.close()

    print("\n== %d/%d PASS ==" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
