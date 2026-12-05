# -*- coding: utf-8 -*-
"""管理端「新增模型」表单真机验收（2026-11-27 全预设版 + 2026-12-05 放开模型名/一键拉取）。

2026-11-27 用户要求：除 API Key 外，所有配置项都改为下拉 / 单选 / 预设选项，
模型名要给出市面常用候选。
2026-12-05 用户要求：后端模型名称必须允许输入任意模型名（不再只能选预设），
并新增「一键拉取厂商模型」用当前地址/密钥实时取 /models 合并为候选。

判据全部来自真实 DOM / 真实接口 / 真实数据库：
  A1 模型标识 / 名称 / Base URL / 环境变量名 都是下拉（combobox），不是输入框
  A2 后端模型名候选 ≥ 8 个（市面常用），且随厂商变化
  A3 温度 / top_p / max_tokens / 超时 是下拉；重试 / 流式 / 启用 是单选
  A4 弹窗内除 API Key 外，没有独立文本框（文本输入只来自下拉内部）
  A4b 下拉内手输文本不生效：选中值不变，关掉下拉即清空
  B1 默认厂商带出 Base URL / 模型名 / 标识 / 名称 / 环境变量名
  B2 切换厂商同步更新 Base URL / 环境变量 / 模型候选
  B3 切到火山方舟（豆包）：地址、ARK 环境变量、豆包候选齐备
  B4 切换厂商清空上一厂商 API Key
  C1 保存后新行出现
  C2 接口只回掩码且来源=DB
  C3 数据库里是 ENC1 密文且不含明文
  C4 重复标识新增被拒绝
  D1/D2 所有厂商都允许手输任意模型名
  E1 一键拉取厂商模型后，返回的模型并入候选
产物：docs/screenshots/add-model-form-2026-11-27/
"""
import json
import os
import re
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
OUT = os.path.join(ROOT, "docs", "screenshots", "add-model-form-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
WEB = "http://localhost:5173"
PLAIN_KEY = "sk-ui-verify-%d" % int(time.time())
TARGET_KEY = "zhipu"

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:220]) if detail else ""))


def data(r):
    body = r.json()
    if body.get("code") != 0:
        raise RuntimeError(str(body.get("message") or body)[:200])
    return body.get("data")


def main():
    os.makedirs(OUT, exist_ok=True)
    s = httpx.Client(timeout=60, trust_env=False, follow_redirects=True)
    login = s.post(API + "/auth/login", json={"username": "admin", "password": "Admin@123"})
    tok = data(login)["accessToken"]
    user = data(login).get("user") or {}
    h = {"Authorization": "Bearer " + tok}

    # 现场还原：上一次失败可能留下同标识，先删掉
    try:
        s.delete(API + "/admin/models/" + TARGET_KEY, headers=h)
    except Exception:
        pass

    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 1440, "height": 1000})
        ctx.add_init_script("localStorage.setItem('aios.token', %s)" % json.dumps(tok))
        ctx.add_init_script("localStorage.setItem('aios.user', %s)" % json.dumps(json.dumps(user, ensure_ascii=False)))
        pg = ctx.new_page()
        pg.route("**/fonts.googleapis.com/**", lambda r: r.abort())
        pg.route("**/fonts.gstatic.com/**", lambda r: r.abort())
        pg.goto(WEB + "/sys-models", wait_until="domcontentloaded")
        pg.wait_for_selector("text=模型管理", timeout=30_000)
        pg.wait_for_timeout(2500)

        # 必须**锚定开头**：「模型名称」是「后端模型名称（请求体 model）」的子串，
        # 不锚定会同时命中两个 el-select（strict mode violation）。
        def _name_re(label):
            return re.compile(r"^\*?\s*" + re.escape(label))

        def combobox(label):
            # Element Plus 给必填项的可访问名加了「*」前缀，用正则兼容
            return pg.get_by_role("combobox", name=_name_re(label))

        def textbox(label):
            return pg.get_by_role("textbox", name=_name_re(label))

        def select_wrapper(label):
            # readonly input 被 placeholder 层盖住，点 wrapper 才是真实用户操作
            return combobox(label).locator("xpath=ancestor::div[contains(@class,'el-select__wrapper')][1]")

        def select_text(label):
            return select_wrapper(label).inner_text().strip()

        def pick(label, option_text):
            select_wrapper(label).click()
            pg.wait_for_timeout(350)
            pg.locator(".el-select-dropdown:visible .el-select-dropdown__item") \
                .filter(has_text=option_text).first.click()
            pg.wait_for_timeout(500)

        def options_of(label):
            select_wrapper(label).click()
            pg.wait_for_timeout(350)
            opts = [x.strip() for x in
                    pg.locator(".el-select-dropdown:visible .el-select-dropdown__item").all_inner_texts()]
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(250)
            return opts

        pg.get_by_role("button", name="新增模型").click()
        pg.wait_for_selector(".el-dialog:visible", timeout=10_000)
        pg.wait_for_timeout(600)

        # ---------- A. 全预设形态 ----------
        chk("A1 模型标识是下拉（不再是输入框）", combobox("模型标识（唯一）").count() > 0,
            "combobox=" + str(combobox("模型标识（唯一）").count()))
        chk("A1b 模型名称 / Base URL / 环境变量名 都是下拉",
            combobox("模型名称").count() > 0
            and combobox("API Base URL").count() > 0
            and combobox("密钥环境变量名").count() > 0,
            [combobox("模型名称").count(), combobox("API Base URL").count(),
             combobox("密钥环境变量名").count()])

        model_opts = options_of("后端模型名称（请求体 model）")
        chk("A2 后端模型名候选 ≥ 8（市面常用）", len(model_opts) >= 8,
            "n=%d %s" % (len(model_opts), model_opts[:6]))

        # A3：数值项是下拉、布尔项是单选
        for lab in ["温度 temperature（越低越确定）", "核采样 top_p（不下发 = 沿用供应商默认）",
                    "单次输出上限 max_tokens", "请求超时（秒）",
                    "最大上下文长度（token）", "话题新颖度惩罚 presence_penalty（-2~2）"]:
            chk("A3 下拉：" + lab.split("（")[0], combobox(lab).count() > 0,
                "combobox=" + str(combobox(lab).count()))
        radios = pg.locator(".el-dialog .el-radio-group").count()
        chk("A3b 重试 / 流式 / 启用 是单选框", radios >= 3, "radio-group=" + str(radios))

        # A4：除 API Key 外没有独立的文本框。
        # 注意：**不能用 `readonly` 属性判定**。Element Plus 2.14 的 el-select 内部
        # `<input class="el-select__input">` 既没有 readonly 属性、readOnly 属性也是 false
        # （2026-11-27 现场 dump 确认），拿属性判定会把 6 个下拉全误报成自由输入框。
        # 正确的判据是**来源**：文本输入只允许来自下拉内部（值受选项约束），
        # 唯一独立文本框是 API Key（password）。
        free = []
        inputs = pg.locator(".el-dialog input")
        for i in range(inputs.count()):
            el = inputs.nth(i)
            typ = (el.get_attribute("type") or "text").lower()
            if typ in ("password", "radio", "checkbox", "hidden"):
                continue
            # 位于 el-select 内部 = 下拉控件自身，用户改不了值（A4b 用行为验证）
            in_select = el.evaluate(
                "e => !!e.closest('.el-select') && e.classList.contains('el-select__input')")
            if in_select:
                continue
            free.append({"type": typ, "cls": el.get_attribute("class"),
                         "placeholder": el.get_attribute("placeholder")})
        chk("A4 弹窗内除 API Key 外没有独立文本框（文本输入只来自下拉）", not free, free)

        # A4b：行为验证 —— 在下拉里手输文本，选中值不能被改写（这才是「不能自由输入」的实证）
        def shown(label_kw):
            return pg.evaluate("""(kw) => {
                const items = Array.from(document.querySelectorAll('.el-dialog .el-form-item'));
                const it = items.find(x => (x.querySelector('.el-form-item__label')?.innerText || '').includes(kw));
                if (!it) return null;
                const t = it.querySelector('.el-select__selected-item:not(.el-select__input-wrapper)');
                return (t?.innerText || '').trim();
            }""", label_kw)

        before_val = shown("模型标识")
        box = combobox("模型标识（唯一）")
        box.click()
        pg.wait_for_timeout(250)
        pg.keyboard.type("hack-free-text")
        pg.wait_for_timeout(250)
        typed_shown = box.input_value()
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(400)
        cleared = box.input_value()
        after_val = shown("模型标识")
        chk("A4b 下拉内手输文本不生效（选中值不变，关掉即清空）",
            after_val == before_val and cleared == "",
            {"typed": typed_shown, "before": before_val, "after": after_val, "cleared": cleared})

        # ---------- B. 厂商联动 ----------
        chk("B1 默认厂商带出 Base URL / 模型名 / 标识 / 名称 / 环境变量名",
            select_text("API Base URL") == "https://api.minimax.chat/v1"
            and select_text("后端模型名称（请求体 model）") == "MiniMax-M3.1-Flash"
            and "minimax" in select_text("模型标识（唯一）")
            and select_text("模型名称") == "MiniMax"
            and select_text("密钥环境变量名") == "MINIMAX_API_KEY",
            [select_text("API Base URL"), select_text("后端模型名称（请求体 model）"),
             select_text("模型标识（唯一）"), select_text("模型名称"), select_text("密钥环境变量名")])

        textbox("API Key").fill("sk-should-be-cleared")
        pick("大模型类型", "DeepSeek")
        chk("B2 切换厂商更新 Base URL / 环境变量 / 模型名",
            select_text("API Base URL") == "https://api.deepseek.com"
            and select_text("密钥环境变量名") == "DEEPSEEK_API_KEY"
            and select_text("后端模型名称（请求体 model）") == "deepseek-chat",
            [select_text("API Base URL"), select_text("密钥环境变量名"),
             select_text("后端模型名称（请求体 model）")])
        ds_opts = options_of("后端模型名称（请求体 model）")
        chk("B2b 模型候选随厂商切换（DeepSeek 不再出现 MiniMax）",
            "deepseek-chat" in ds_opts and "deepseek-reasoner" in ds_opts
            and not any("MiniMax" in o for o in ds_opts), ds_opts[:8])
        chk("B4 切换厂商清空上一厂商 API Key", textbox("API Key").input_value() == "",
            textbox("API Key").input_value())

        # B3：豆包（火山方舟）
        pick("大模型类型", "火山方舟")
        ark_opts = options_of("后端模型名称（请求体 model）")
        chk("B3 切到火山方舟：地址 / ARK 环境变量 / 豆包候选齐备",
            select_text("API Base URL") == "https://ark.cn-beijing.volces.com/api/v3"
            and select_text("密钥环境变量名") == "ARK_API_KEY"
            and any("doubao" in o.lower() for o in ark_opts),
            {"base": select_text("API Base URL"), "env": select_text("密钥环境变量名"),
             "n": len(ark_opts), "first": ark_opts[:5]})
        chk("B3b 豆包候选含平台真实模型名（doubao-seed-2-1-*）",
            any("doubao-seed-2-1" in o for o in ark_opts), ark_opts[:6])

        # ---------- C. 真保存（选了智谱，避免动已有配置） ----------
        pick("大模型类型", "智谱 GLM")
        pg.wait_for_timeout(400)
        textbox("API Key").fill(PLAIN_KEY)
        pg.screenshot(path=os.path.join(OUT, "add-model-form-filled.png"))
        pg.get_by_role("button", name="保存", exact=True).click()
        pg.wait_for_timeout(2000)
        chk("C1 保存成功后新增模型行出现", pg.get_by_text("智谱 GLM").count() > 0, "key=" + TARGET_KEY)
        pg.screenshot(path=os.path.join(OUT, "add-model-row.png"), full_page=True)

        rows = data(s.get(API + "/admin/models", headers=h))
        created = next((m for m in rows if m.get("providerKey") == TARGET_KEY), None)
        chk("C2 接口回执 Key 来源=DB 且只回掩码",
            created is not None and created.get("apiKeySource") == "DB"
            and "****" in str(created.get("apiKeyMasked") or ""), created)
        chk("C2b 接口响应不含明文 API Key", PLAIN_KEY not in json.dumps(rows, ensure_ascii=False))

        db = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="",
                             database="aios", charset="utf8mb4")
        try:
            with db.cursor() as cur:
                cur.execute("SELECT api_key, base_url, model_name FROM model_config WHERE provider_key=%s",
                            (TARGET_KEY,))
                row = cur.fetchone()
        finally:
            db.close()
        chk("C3 API Key 以 ENC1 密文落库且不含明文",
            bool(row) and str(row[0]).startswith("ENC1:") and PLAIN_KEY not in str(row[0]),
            {"cipherPrefix": str(row[0])[:12] if row else None})
        chk("C3b Base URL / 模型名一并落库",
            bool(row) and row[1] == "https://open.bigmodel.cn/api/paas/v4" and row[2] == "glm-4.6", row)

        dup = s.post(API + "/admin/models", headers=h, json={
            "providerKey": TARGET_KEY, "name": "重复", "providerType": "zhipu",
            "baseUrl": "https://open.bigmodel.cn/api/paas/v4", "modelName": "glm-4.6",
            "apiKeyEnv": "ZHIPU_API_KEY", "apiKey": "",
        })
        body = dup.json()
        chk("C4 重复标识新增被拒绝（不静默覆盖已有模型）",
            body.get("code") != 0 and "已存在" in str(body.get("message") or ""),
            {"code": body.get("code"), "message": body.get("message")})

        # 清理测试模型，恢复现场
        s.delete(API + "/admin/models/" + TARGET_KEY, headers=h)

        # ---------- D. 所有厂商都允许手输模型名 ----------
        # 2026-12-05 用户要求：后端模型名称不能只能从预设里选，管理员要能输入任意模型名。
        pg.get_by_role("button", name="新增模型").click()
        pg.wait_for_selector(".el-dialog:visible", timeout=10_000)
        pg.wait_for_timeout(600)

        pick("大模型类型", "自定义（OpenAI 兼容）")
        pg.wait_for_timeout(500)
        custom_ok = False
        try:
            wrapper = select_wrapper("后端模型名称（请求体 model）")
            wrapper.click()
            pg.wait_for_timeout(300)
            pg.keyboard.type("my-finetune-v3")
            pg.wait_for_timeout(400)
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(400)
            custom_ok = select_text("后端模型名称（请求体 model）") == "my-finetune-v3"
        except Exception as e:
            custom_ok = "err: " + str(e)[:80]
        chk("D1 自建/私有部署可手输模型名", custom_ok is True, custom_ok)

        pick("大模型类型", "智谱 GLM")
        pg.wait_for_timeout(500)
        cloud_ok = False
        try:
            wrapper = select_wrapper("后端模型名称（请求体 model）")
            wrapper.click()
            pg.wait_for_timeout(300)
            pg.keyboard.type("my-zhipu-private-model")
            pg.wait_for_timeout(400)
            pg.keyboard.press("Enter")
            pg.wait_for_timeout(400)
            cloud_ok = select_text("后端模型名称（请求体 model）") == "my-zhipu-private-model"
        except Exception as e:
            cloud_ok = "err: " + str(e)[:80]
        chk("D2 云厂商也可手输任意模型名（不再只能选预设）",
            cloud_ok is True, cloud_ok)

        # ---------- E. 一键拉取厂商模型 ----------
        pg.route("**/api/v1/admin/models/discover", lambda r: r.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"code": 0, "message": "ok", "data": {
                "ok": True, "models": ["glm-4.6", "glm-4.7-private", "my-zhipu-private-model"],
                "message": "已拉取 3 个模型"}}, ensure_ascii=False)))
        textbox("API Key").fill("sk-for-discovery")
        pg.get_by_role("button", name="一键拉取厂商模型").click()
        pg.wait_for_timeout(1200)
        hint = pg.locator(".el-dialog").inner_text()
        fetched_opts = options_of("后端模型名称（请求体 model）")
        chk("E1 一键拉取把厂商返回的模型并入候选", "已拉取 3 个模型" in hint
            and "glm-4.7-private" in fetched_opts,
            {"hint": [x for x in hint.splitlines() if "拉取" in x][:3],
             "hasPrivate": "glm-4.7-private" in fetched_opts})
        pg.screenshot(path=os.path.join(OUT, "model-fetch-candidates.png"))
        pg.unroute("**/api/v1/admin/models/discover")
        pg.get_by_role("button", name="取消").click()
        pg.wait_for_timeout(500)
        b.close(); ctx.close()

    print("\n== %d/%d PASS ==" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
