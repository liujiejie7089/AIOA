# -*- coding: utf-8 -*-
"""V117 真机验收：后端校验通过的模型在用户端置顶、可查看、可直接调用。

判据全部来自真实接口 / 真实 H5 DOM / 真实 SSE，不用假数据：
  A1 管理端点「校验」后，校验结果落库（last_check_ok / last_check_at 非空）
  A2 管理端列表按已校验优先排序
  B1 用户端 /model-catalog 只列 enabled 模型，且已校验全部排在未校验之前
  B2 H5 模型浮层首组是「已校验平台模型」，目标模型行带「已校验」且排第一
  B3 点击该行后 localStorage.aios_model 与顶栏 chip 都切到目标模型
  C1 用界面选中的 model_ref 真发一轮 run，SSE run.started.model 是该模型的真实 modelName

产物：docs/screenshots/verified-model-first-2026-11-27/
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
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs", "screenshots", "verified-model-first-2026-11-27")
API = "http://127.0.0.1:8080/api/v1"
BASE = "http://127.0.0.1:5181"
ADMIN = ("admin", "Admin@123")
# 真调用要用有额度的普通用户：admin 在本机日常回归里今日免费额度常已用完，
# 用它跑 C 段会误报成「选中模型不可调用」（实际是 QUOTA_EXCEEDED）。
USER = ("zhangsan", "User@123")

results = []


def chk(name, cond, detail=""):
    results.append(bool(cond))
    print(("PASS" if cond else "FAIL") + " | " + name + ((" | " + str(detail)[:220]) if detail else ""))


def data(r):
    body = r.json()
    if body.get("code") != 0:
        raise RuntimeError(str(body.get("message") or body)[:200])
    return body.get("data")


def frames_of(raw):
    out, ev, buf = [], "", []
    for line in re.split(r"\r?\n", raw):
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            buf.append(line[5:].lstrip())
        elif line.startswith(":"):
            continue
        elif line == "":
            if ev:
                out.append((ev, "\n".join(buf)))
            ev, buf = "", []
    if ev:
        out.append((ev, "\n".join(buf)))
    return out


def main():
    os.makedirs(OUT, exist_ok=True)
    s = httpx.Client(timeout=60, trust_env=False, follow_redirects=True)
    login = s.post(API + "/auth/login", json={"username": ADMIN[0], "password": ADMIN[1]})
    tok = data(login)["accessToken"]
    h = {"Authorization": "Bearer " + tok}
    ulogin = s.post(API + "/auth/login", json={"username": USER[0], "password": USER[1]})
    utok = data(ulogin)["accessToken"]
    uh = {"Authorization": "Bearer " + utok}

    # ---------- A. 管理端：校验并落库 ----------
    admin_models = data(s.get(API + "/admin/models", headers=h))
    enabled = [m for m in admin_models if m.get("enabled")]
    # 先验真实外网模型；只用已启用模型，避免把「停用但能连通」混进用户端目录。
    candidates = [m for m in enabled if m.get("providerKey") == "deepseek"] + \
                 [m for m in enabled if m.get("providerKey") != "deepseek"]
    picked = None
    for m in candidates[:3]:
        key = m.get("providerKey")
        try:
            res = data(s.post(API + "/admin/models/%s/test" % key, headers=h, json={}))
        except Exception as e:
            print("[warn] 校验 %s 失败：%s" % (key, str(e)[:160]))
            continue
        if res.get("ok"):
            picked = m
            print("[picked] 后端实测通过：%s (%s)" % (key, res.get("message", "")[:120]))
            break
    chk("A0 至少有一个启用模型通过后端校验", picked is not None,
        "候选=%s" % [m.get("providerKey") for m in candidates[:3]])
    if not picked:
        sys.exit(1)

    key = str(picked["providerKey"])
    after = {m.get("providerKey"): m for m in data(s.get(API + "/admin/models", headers=h))}
    row = after.get(key, {})
    chk("A1 校验结果落库（last_check_ok / last_check_at）",
        row.get("lastCheckOk") is True and bool(row.get("lastCheckAt")),
        {"lastCheckOk": row.get("lastCheckOk"), "lastCheckAt": row.get("lastCheckAt"),
         "latencyMs": row.get("lastCheckLatencyMs")})

    flags = [1 if m.get("lastCheckOk") is True else 0 for m in data(s.get(API + "/admin/models", headers=h))]
    chk("A2 管理端列表已校验优先", flags == sorted(flags, reverse=True), flags)

    # ---------- B. 用户端：目录与 H5 展示 ----------
    catalog = data(s.get(API + "/model-catalog", headers=uh))
    models = catalog.get("models") or []
    flags_c = [1 if m.get("verified") else 0 for m in models]
    chk("B1 用户端目录已校验模型排在所有未校验之前",
        bool(models) and flags_c == sorted(flags_c, reverse=True),
        [(m.get("key"), m.get("checkLabel")) for m in models])
    picked_cat = next((m for m in models if str(m.get("key")) == key), None)
    chk("B1b 目标模型在用户端目录中且标记已校验",
        picked_cat is not None and picked_cat.get("verified") is True,
        picked_cat)

    session = json.dumps({"token": utok, "user": data(ulogin).get("user") or {}}, ensure_ascii=False)
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="msedge", headless=True)
        ctx = b.new_context(viewport={"width": 480, "height": 960}, device_scale_factor=2)
        ctx.add_init_script("localStorage.setItem('aios_session', %s)" % json.dumps(session))
        ctx.add_init_script("localStorage.setItem('aios_mode','oa');")
        ctx.add_init_script("localStorage.removeItem('aios_model');localStorage.removeItem('aios_cred');")
        pg = ctx.new_page()
        pg.goto(BASE + "/index.html", wait_until="domcontentloaded")
        pg.wait_for_selector("#oaModelChip", timeout=30_000)
        pg.wait_for_timeout(1200)
        pg.locator("#oaModelChip").click()
        pg.wait_for_selector("#oaModelSheetBody .mod-row[data-mkey]", timeout=30_000)
        pg.wait_for_timeout(800)

        groups = [x.strip() for x in pg.locator("#oaModelSheetBody .mod-grp").all_inner_texts()]
        chk("B2 H5 首组为「已校验平台模型」", bool(groups) and groups[0] == "已校验平台模型", groups)
        target = pg.locator('#oaModelSheetBody .mod-row[data-mkey="%s"]' % key)
        chk("B2b 目标模型行在浮层内可见", target.count() == 1 and target.is_visible(),
            "count=%s" % target.count())
        chk("B2c 目标模型行带「已校验」标记", "已校验" in target.inner_text(), target.inner_text()[:120])
        first_key = pg.locator("#oaModelSheetBody .mod-row[data-mkey]").first.get_attribute("data-mkey")
        chk("B2d 目标模型位于平台模型列表首位", str(first_key) == key, first_key)
        pg.screenshot(path=os.path.join(OUT, "model-sheet-verified-first.png"))

        target.click()
        pg.wait_for_timeout(600)
        saved = pg.evaluate("() => localStorage.getItem('aios_model')")
        chip = pg.locator("#oaModelChipText").inner_text().strip()
        chk("B3 点击后本地选择与顶栏 chip 均切到目标模型",
            bool(saved) and json.loads(saved).get("key") == key and chip == str(picked_cat.get("name") or key),
            {"saved": saved, "chip": chip})
        pg.screenshot(path=os.path.join(OUT, "model-selected.png"))
        pg.close(); ctx.close(); b.close()

    # ---------- C. 真调用：用界面选中的 model_ref 发一轮 ----------
    conv = data(s.post(API + "/conversations", headers=uh,
                       json={"title": "V117 已校验模型直调", "source": "aios-client"}))
    cid = conv.get("id")
    run = data(s.post(API + "/conversations/%s/runs" % cid, headers=uh,
                      json={"text": "请只回复：模型已接通", "context": {}, "model_ref": key, "kb_on": False}))
    rid = run.get("runId") or run.get("id")
    chk("C0 指定已校验模型发 run 成功", bool(rid), {"runId": rid, "model_ref": key})
    if rid:
        with s.stream("GET", API + "/runs/%s/events" % rid, headers=uh,
                      timeout=(15, 180)) as resp:
            raw = resp.read().decode("utf-8", "replace")
        seen_model = ""
        for ev, payload in frames_of(raw):
            if ev == "run.started" or "run.started" in payload:
                try:
                    obj = json.loads(payload)
                except Exception:
                    continue
                seen_model = obj.get("model") or (obj.get("data") or {}).get("model") or ""
                break
        expected = str(picked.get("modelName") or "")
        chk("C1 SSE run.started.model 命中所选模型的真实 modelName",
            bool(seen_model) and seen_model == expected,
            {"seen": seen_model, "expected": expected})

    print("\n== %d/%d PASS ==" % (sum(results), len(results)))
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
