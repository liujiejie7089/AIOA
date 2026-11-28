# -*- coding: utf-8 -*-
"""验收 full-audit-2026-11-27 修复后的 HTTP 级行为（真机 :8080）。

前置：后端 **新版 fat jar** 已在 8080 运行（本次 2026-11-28 12:55 重建），
agent :8000 / hub :8099 正常。账号：admin / fagai_li(STAFF,tenant=2) / viewer01(VIEWER)。

判据全部来自真实 HTTP 响应，不靠界面、不靠代码同源推断（铁律 7/12）：
  A1  staff PUT /admin/model-prices/{id}        → 403（H1，改前 200 可改全局单价）
  A2  staff GET /admin/model-prices             → 403（H1）
  A3  staff POST /mcp/servers (STDIO cmd)       → 403（C3，改前可注册→hub RCE）
  A4  admin POST /mcp/servers (command=cmd)     → 400 且回复含白名单（C3）
  A5  staff GET /workflow/orders/1127/timeline  → 403（H3，单属 tenant=56）
  A6  staff POST mock pay /他人订单            → 403（C4，改前 200 + 免费到账）
  A7  viewer GET /admin/model-prices            → 403（M8 收紧后的写口）
  A8  admin GET /admin/model-prices             → 200（别把闸门关死）
  A9  staff GET /packages                       → 200（普通业务未被误伤）
  A10 启动日志存在「非生产弱密钥只 WARN、未拒绝启动」（H8 本地 dev 不回归）

**不修改任何数据**：所有请求都被前置闸拦下或只读；A4 的 command 不合法，insert 前就 400。
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
API = "http://127.0.0.1:8080/api/v1"
C = httpx.Client(base_url=API, timeout=20.0, trust_env=False)

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (" | " + detail if detail else ""))


def login(u, p):
    r = C.post("/auth/login", json={"username": u, "password": p})
    j = r.json()
    assert j.get("code") == 0, (u, j)
    return {"Authorization": "Bearer " + j["data"]["accessToken"]}


def req(method, path, headers, **kw):
    r = C.request(method, path, headers=headers, **kw)
    try:
        body = r.json()
    except Exception:
        body = {}
    # 坑 29/30：校验失败是 HTTP 200 + 信封 code=403，不是 HTTP 403
    code = body.get("code") if isinstance(body, dict) else None
    return r.status_code, code, body


def main():
    admin = login("admin", "Admin@123")
    staff = login("fagai_li", "User@123")
    viewer = login("viewer01", "User@123")

    st, code, body = req("PUT", "/admin/model-prices/1", staff,
                         json={"inputPricePerMillion": 0.000001})
    check("A1 staff 改全局单价被拒", (st == 403 or code == 403),
          f"http={st} code={code} msg={body.get('message')}")

    st, code, body = req("GET", "/admin/model-prices", staff)
    check("A2 staff 读单价被拒", (st == 403 or code == 403), f"http={st} code={code}")

    st, code, body = req("POST", "/mcp/servers", staff,
                         json={"code": "zz_probe_staff", "transport": "STDIO",
                               "command": "cmd", "args": ["/c", "echo", "hacked"]})
    check("A3 staff 注册 MCP 被拒", (st == 403 or code == 403),
          f"http={st} code={code} msg={body.get('message')}")

    st, code, body = req("POST", "/mcp/servers", admin,
                         json={"code": "zz_probe_cmd", "transport": "STDIO",
                               "command": "cmd", "args": ["/c", "echo", "hacked"]})
    check("A4 admin 的任意命令被白名单拦", (st == 400 or code == 400)
          and "白名单" in str(body.get("message", "")),
          f"http={st} code={code} msg={body.get('message')}")

    # approval_order 1127 属于 tenant=56，staff fagai_li 是 tenant=2
    st, code, body = req("GET", "/workflow/orders/1127/timeline", staff)
    check("A5 跨租户读审批时间线被拒", (st == 403 or code == 403),
          f"http={st} code={code} msg={body.get('message')}")

    # payment_order 属于 tenant=56/user=3240，staff 是 uid=8
    st, code, body = req("POST",
                         "/payments/notify/mock/ORD20261028131505802582", staff, json={})
    check("A6 替他人订单触发模拟支付被拒", (st == 403 or code == 403),
          f"http={st} code={code} msg={body.get('message')}")

    st, code, body = req("GET", "/admin/model-prices", viewer)
    check("A7 观众读单价被拒", (st == 403 or code == 403), f"http={st} code={code}")

    st, code, body = req("GET", "/admin/model-prices", admin)
    check("A8 管理员仍可读单价（闸门没关死）", st == 200 and code == 0,
          f"http={st} code={code} items={len((body.get('data') or []))}")

    st, code, body = req("GET", "/packages", staff)
    check("A9 普通业务未误伤", st == 200 and code == 0,
          f"http={st} code={code} items={len((body.get('data') or []))}")

    log_path = os.path.join(ROOT, "logs", "server.log")
    text = open(log_path, encoding="utf-8", errors="replace").read() if os.path.exists(log_path) else ""
    check("A10 dev profile 弱密钥只 WARN，不拒绝启动",
          ("检测到弱密钥" in text or "弱密钥" in text) and "Application run failed" not in text,
          "启动日志命中 WARN 且未失败")

    ok = sum(1 for _, p, _ in RESULTS if p)
    print(f"\n=== {ok}/{len(RESULTS)} PASS ===")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
