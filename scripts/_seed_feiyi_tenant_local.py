#!/usr/bin/env python3
"""把生产环境的「四川非遗」租户（tenant_id=5 / scfy_admin）复刻到本地库，方便测试。

幂等：已存在则跳过（不覆盖、不重复插入）。事务：全成功或全回滚。
数据依据：用户提供的生产个人信息页截图（租户 四川非遗 ID 5、用户 scfy_admin
ID 42、昵称 刘德兰、角色 租户管理员、未加入机构、额度 1 万元）+ 本地库 tenant 56
（已授权 scfy）的接入行模板。

做的事：
  1. sys_tenant            tenant_id=5, name=四川非遗, code=SC-FEIYI, ENABLED
  2. sys_user              id=42, scfy_admin, 昵称 刘德兰, password=User@123
  3. sys_user_role         role 3(租户管理员) + role 6(机构成员), tenant_id=0
  4. connector_tenant_access  tenant 5 + scfy, enabled=1（平台白名单行已由 V119 种子存在）
  5. tenant_quota          tenant 5 / user 42, 额度 1 万元等值 token（1000万）

用法：
  C:/Users/刘尖尖/AppData/Local/Programs/Python/Python312/python.exe scripts/_seed_feiyi_tenant_local.py
"""
from __future__ import annotations

import bcrypt
import pymysql
from datetime import datetime

DB = dict(host="127.0.0.1", port=3306, user="root", password="", database="aios",
          charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor)

TENANT_ID = 5
USER_ID = 42
USERNAME = "scfy_admin"
NICKNAME = "刘德兰"
PASSWORD = "User@123"
ROLE_IDS = [3, 6]           # 3=租户管理员, 6=机构成员（全局角色，tenant_id=0）
QUOTA_TOKENS = 10_000_000   # 1 万元额度（按 1000 token/元 折算的展示值，够测试用）


def main() -> None:
    conn = pymysql.connect(**DB)
    pw_hash = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=10)).decode()
    now = datetime.now()
    done, skipped = [], []

    try:
        with conn.cursor() as cur:
            # 幂等前置检查
            cur.execute("SELECT id FROM sys_tenant WHERE tenant_id=%s AND deleted_at IS NULL", (TENANT_ID,))
            tenant_exists = cur.fetchone()
            cur.execute("SELECT id FROM sys_user WHERE username=%s AND deleted_at IS NULL", (USERNAME,))
            user_exists = cur.fetchone()

            # 1. 租户
            if tenant_exists:
                skipped.append("sys_tenant: tenant_id=5 已存在")
            else:
                cur.execute("""INSERT INTO sys_tenant
                    (id, tenant_id, code, name, status, created_at, updated_at, created_by)
                    VALUES (NULL, %s, %s, %s, %s, %s, %s, %s)""",
                    (TENANT_ID, "SC-FEIYI", "四川非遗", "ENABLED", now, now, 0))
                done.append("sys_tenant: tenant_id=5 四川非遗")

            # 2. 用户（用显式 id=42 对齐生产截图）
            if user_exists:
                skipped.append(f"sys_user: {USERNAME} 已存在(id={user_exists['id']})")
                uid = user_exists["id"]
            else:
                cur.execute("""INSERT INTO sys_user
                    (id, tenant_id, username, password_hash, nickname, status, auth_type,
                     created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (USER_ID, TENANT_ID, USERNAME, pw_hash, NICKNAME, "ENABLED", "local", now, now, 0))
                uid = USER_ID
                done.append(f"sys_user: {USERNAME}(id={USER_ID}, 密码 {PASSWORD})")

            # 3. 角色关联（tenant_id=0 全局角色）
            for rid in ROLE_IDS:
                cur.execute("""SELECT id FROM sys_user_role
                    WHERE user_id=%s AND role_id=%s AND deleted_at IS NULL""", (uid, rid))
                if cur.fetchone():
                    skipped.append(f"sys_user_role: user={uid} role={rid} 已存在")
                    continue
                cur.execute("""INSERT INTO sys_user_role
                    (tenant_id, user_id, role_id, created_at, created_by)
                    VALUES (0, %s, %s, %s, %s)""", (uid, rid, now, 0))
                done.append(f"sys_user_role: user={uid} role={rid}")

            # 4. 平台白名单检查（V119 种子，应已存在）
            cur.execute("""SELECT id, enabled FROM connector_allowed_tenant
                WHERE connector_code='scfy' AND tenant_id=%s""", (TENANT_ID,))
            w = cur.fetchone()
            if w and w["enabled"] == 1:
                skipped.append("connector_allowed_tenant: scfy+5 平台白名单已启用")
            elif w:
                cur.execute("UPDATE connector_allowed_tenant SET enabled=1, updated_at=%s WHERE id=%s",
                            (now, w["id"]))
                done.append("connector_allowed_tenant: scfy+5 平台白名单已重新启用")
            else:
                cur.execute("""INSERT INTO connector_allowed_tenant
                    (connector_code, tenant_id, enabled, remark, created_by, created_at, updated_at,
                     grant_mode, reason)
                    VALUES ('scfy', %s, 1, %s, 0, %s, %s, 'PLATFORM', '本地复刻生产四川非遗租户')""",
                    (TENANT_ID, "本地测试：四川非遗租户专用", now, now))
                done.append("connector_allowed_tenant: scfy+5 平台白名单已建")

            # 5. 租户级接入（RESTRICTED 第二层闸门）
            cur.execute("""SELECT id FROM connector_tenant_access
                WHERE tenant_id=%s AND connector_code='scfy' AND deleted_at IS NULL""", (TENANT_ID,))
            a = cur.fetchone()
            if a:
                cur.execute("""UPDATE connector_tenant_access
                    SET enabled=1, deleted_at=NULL, updated_by=0, updated_at=%s WHERE id=%s""",
                    (now, a["id"]))
                done.append("connector_tenant_access: scfy+5 已启用（复活软删行）")
            else:
                cur.execute("""INSERT INTO connector_tenant_access
                    (tenant_id, connector_code, enabled, scope_institutions, config_json,
                     enabled_by, enabled_at, created_by, updated_by, created_at, updated_at)
                    VALUES (%s, 'scfy', 1, NULL, NULL, 0, %s, 0, 0, %s, %s)""",
                    (TENANT_ID, now, now, now))
                done.append("connector_tenant_access: scfy+5 已建并启用")

            # 6. 额度（登录/对话额度预检要用）
            cur.execute("SELECT id FROM tenant_quota WHERE tenant_id=%s AND user_id=%s AND deleted_at IS NULL",
                        (TENANT_ID, uid))
            q = cur.fetchone()
            if q:
                skipped.append(f"tenant_quota: tenant=5 user={uid} 已存在")
            else:
                cur.execute("""INSERT INTO tenant_quota
                    (tenant_id, user_id, quota_tokens, used_tokens, free_tokens,
                     created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, 0, 0, %s, %s, %s)""",
                    (TENANT_ID, uid, QUOTA_TOKENS, now, now, uid))
                done.append(f"tenant_quota: tenant=5 user={uid} 额度 {QUOTA_TOKENS:,} tokens")

        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print("=== DONE ===")
    for x in done:
        print("  +", x)
    print("=== SKIPPED ===")
    for x in skipped:
        print("  =", x)
    print(f"\n登录：{USERNAME} / {PASSWORD}  (tenant_id={TENANT_ID}, user_id={USER_ID})")


if __name__ == "__main__":
    main()
