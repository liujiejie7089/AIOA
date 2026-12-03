#!/usr/bin/env python3
"""在本地库重建「四川非遗」租户（tenant_id=5），含机构/部门/用户，便于测试。

按用户 2026-12-03 要求重建：
  · 租户：四川非遗（tenant_id=5, code=SC-FEIYI）
  · 机构：四川省非物质文化遗产保护中心（INSTITUTION）
  · 部门：保护部（挂在该机构下）
  · 用户：scfy / 000000（租户管理员 + 机构管理员 + 机构成员）
  · scfy 连接器：平台白名单 + 租户级接入（RESTRICTED 双层闸门）
  · 额度：租户资源池 + 用户 token 额度

设计要点：
  1) 幂等：每条数据 INSERT 前先查存在性，重复运行不重复插入、不覆盖用户改过的数据。
  2) 事务：全成功或全回滚。
  3) 机构/成员/账号齐全，管理端租户列表的「机构/成员/账号」统计能对上（见 TenantController.list）。
  4) 用户 scfy 是机构管理员（org_member.is_org_admin=1 + org_institution.admin_user_id），
     有租户管理员角色，能进管理端做租户级操作。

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
USERNAME = "scfy"
PASSWORD = "000000"
NICKNAME = "四川非遗管理员"
INST_NAME = "四川省非物质文化遗产保护中心"
INST_CODE = "SC-FEIYI-HERITAGE"
DEPT_NAME = "保护部"
DEPT_CODE = "SC-FEIYI-PROTECT"
# 角色：3=租户管理员, 4=企业管理员(机构管理员), 6=机构成员（全局角色，tenant_id=0）
ROLE_IDS = [3, 4, 6]
QUOTA_TOKENS = 10_000_000


def next_id(cur, table: str) -> int:
    cur.execute(f"SELECT IFNULL(MAX(id),0)+1 AS n FROM {table}")
    return int(cur.fetchone()["n"])


def main() -> None:
    conn = pymysql.connect(**DB)
    pw_hash = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=10)).decode()
    now = datetime.now()
    done, skipped = [], []

    try:
        with conn.cursor() as cur:
            # ---------- 1. 租户 ----------
            cur.execute("SELECT id FROM sys_tenant WHERE tenant_id=%s AND deleted_at IS NULL", (TENANT_ID,))
            if cur.fetchone():
                skipped.append("sys_tenant: tenant_id=5 已存在")
            else:
                cur.execute("""INSERT INTO sys_tenant
                    (id, tenant_id, code, name, status, created_at, updated_at, created_by)
                    VALUES (NULL, %s, %s, %s, %s, %s, %s, 0)""",
                    (TENANT_ID, "SC-FEIYI", "四川非遗", "ENABLED", now, now))
                done.append("sys_tenant: tenant_id=5 四川非遗")

            # ---------- 2. 用户 scfy ----------
            cur.execute("SELECT id FROM sys_user WHERE username=%s AND deleted_at IS NULL", (USERNAME,))
            row = cur.fetchone()
            if row:
                uid = row["id"]
                skipped.append(f"sys_user: {USERNAME} 已存在(id={uid})")
            else:
                uid = next_id(cur, "sys_user")
                cur.execute("""INSERT INTO sys_user
                    (id, tenant_id, username, password_hash, nickname, status, auth_type,
                     created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 0)""",
                    (uid, TENANT_ID, USERNAME, pw_hash, NICKNAME, "ENABLED", "local", now, now))
                done.append(f"sys_user: {USERNAME}/{PASSWORD} (id={uid})")

            # ---------- 3. 角色 ----------
            for rid in ROLE_IDS:
                cur.execute("""SELECT id FROM sys_user_role
                    WHERE user_id=%s AND role_id=%s AND deleted_at IS NULL""", (uid, rid))
                if cur.fetchone():
                    skipped.append(f"sys_user_role: user={uid} role={rid} 已存在")
                    continue
                cur.execute("""INSERT INTO sys_user_role
                    (tenant_id, user_id, role_id, created_at, created_by)
                    VALUES (0, %s, %s, %s, 0)""", (uid, rid, now))
                done.append(f"sys_user_role: user={uid} role={rid}")

            # ---------- 4. 机构 ----------
            cur.execute("""SELECT id FROM org_institution
                WHERE tenant_id=%s AND code=%s AND deleted_at IS NULL""", (TENANT_ID, INST_CODE))
            row = cur.fetchone()
            if row:
                inst_id = row["id"]
                skipped.append(f"org_institution: {INST_NAME} 已存在(id={inst_id})")
            else:
                inst_id = next_id(cur, "org_institution")
                # alive 是从 deleted_at 生成的 VIRTUAL 列，不能显式插入
                cur.execute("""INSERT INTO org_institution
                    (id, tenant_id, name, code, org_type, status, admin_user_id, admin_name,
                     onboard_step, created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0)""",
                    (inst_id, TENANT_ID, INST_NAME, INST_CODE, "INSTITUTION", "ACTIVE",
                     uid, NICKNAME, 0, now, now))
                done.append(f"org_institution: {INST_NAME}(id={inst_id}, INSTITUTION)")

            # ---------- 5. 部门 ----------
            cur.execute("""SELECT id FROM org_department
                WHERE tenant_id=%s AND institution_id=%s AND name=%s AND deleted_at IS NULL""",
                (TENANT_ID, inst_id, DEPT_NAME))
            row = cur.fetchone()
            if row:
                dept_id = row["id"]
                skipped.append(f"org_department: {DEPT_NAME} 已存在(id={dept_id})")
            else:
                dept_id = next_id(cur, "org_department")
                cur.execute("""INSERT INTO org_department
                    (id, tenant_id, institution_id, parent_id, name, code, level, path,
                     leader_user_id, leader_name, sort, status, created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, 0, %s, %s, 1, %s, %s, %s, 1, %s, %s, %s, 0)""",
                    (dept_id, TENANT_ID, inst_id, DEPT_NAME, DEPT_CODE,
                     f"/{dept_id}/", uid, NICKNAME, "ACTIVE", now, now))
                done.append(f"org_department: {DEPT_NAME}(id={dept_id})")

            # ---------- 6. 成员（org_member）----------
            cur.execute("""SELECT id FROM org_member
                WHERE tenant_id=%s AND user_id=%s AND deleted_at IS NULL""", (TENANT_ID, uid))
            row = cur.fetchone()
            if row:
                member_id = row["id"]
                skipped.append(f"org_member: user={uid} 已存在(id={member_id})")
            else:
                member_id = next_id(cur, "org_member")
                cur.execute("""INSERT INTO org_member
                    (id, tenant_id, institution_id, department_id, user_id, name,
                     is_primary, is_org_admin, status, joined_at, created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, %s, %s, %s, 1, 1, %s, CURDATE(), %s, %s, 0)""",
                    (member_id, TENANT_ID, inst_id, dept_id, uid, NICKNAME, "ACTIVE", now, now))
                done.append(f"org_member: user={uid} (id={member_id}, 机构管理员)")

            # ---------- 7. 成员-账号关联（org_member_account）----------
            cur.execute("""SELECT id FROM org_member_account
                WHERE tenant_id=%s AND user_id=%s AND deleted_at IS NULL""", (TENANT_ID, uid))
            if cur.fetchone():
                skipped.append(f"org_member_account: user={uid} 已存在")
            else:
                cur.execute("""INSERT INTO org_member_account
                    (tenant_id, member_id, user_id, is_primary, created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, 1, %s, %s, 0)""",
                    (TENANT_ID, member_id, uid, now, now))
                done.append(f"org_member_account: user={uid}")

            # ---------- 8. 平台白名单（RESTRICTED 第一层）----------
            cur.execute("""SELECT id, enabled FROM connector_allowed_tenant
                WHERE connector_code='scfy' AND tenant_id=%s""", (TENANT_ID,))
            w = cur.fetchone()
            if w and w["enabled"] == 1:
                skipped.append("connector_allowed_tenant: scfy+5 已启用")
            elif w:
                cur.execute("UPDATE connector_allowed_tenant SET enabled=1, updated_at=%s WHERE id=%s",
                            (now, w["id"]))
                done.append("connector_allowed_tenant: scfy+5 重新启用")
            else:
                cur.execute("""INSERT INTO connector_allowed_tenant
                    (connector_code, tenant_id, enabled, remark, created_by, created_at, updated_at,
                     grant_mode, reason)
                    VALUES ('scfy', %s, 1, %s, 0, %s, %s, 'PLATFORM', '本地重建四川非遗租户')""",
                    (TENANT_ID, "四川非遗租户专用（本地重建）", now, now))
                done.append("connector_allowed_tenant: scfy+5 已建")

            # ---------- 9. 租户级接入（RESTRICTED 第二层）----------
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

            # ---------- 10. 用户 token 额度 ----------
            cur.execute("""SELECT id FROM tenant_quota
                WHERE tenant_id=%s AND user_id=%s AND deleted_at IS NULL""", (TENANT_ID, uid))
            if cur.fetchone():
                skipped.append(f"tenant_quota: tenant=5 user={uid} 已存在")
            else:
                cur.execute("""INSERT INTO tenant_quota
                    (tenant_id, user_id, quota_tokens, used_tokens, free_tokens,
                     created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, 0, 0, %s, %s, %s)""",
                    (TENANT_ID, uid, QUOTA_TOKENS, now, now, uid))
                done.append(f"tenant_quota: user={uid} 额度 {QUOTA_TOKENS:,} tokens")

            # ---------- 11. 租户资源池（管理端列表「资源池」列）----------
            cur.execute("""SELECT id FROM tenant_resource_pool
                WHERE tenant_id=%s AND deleted_at IS NULL""", (TENANT_ID,))
            if cur.fetchone():
                skipped.append("tenant_resource_pool: tenant=5 已存在")
            else:
                period = now.strftime("%Y-%m")
                cur.execute("""INSERT INTO tenant_resource_pool
                    (tenant_id, period, token_total, token_used, expert_seats, expert_used,
                     skill_seats, skill_used, warn_threshold, unit_price, status,
                     created_at, updated_at, created_by)
                    VALUES (%s, %s, %s, 0, 8, 0, 12, 0, 20, 0.000120, %s, %s, %s, 0)""",
                    (TENANT_ID, period, QUOTA_TOKENS, "ACTIVE", now, now))
                done.append(f"tenant_resource_pool: tenant=5 资源池 {QUOTA_TOKENS:,} tokens")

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
    print(f"\n登录：{USERNAME} / {PASSWORD}  (tenant_id={TENANT_ID})")
    print(f"机构：{INST_NAME}  部门：{DEPT_NAME}")


if __name__ == "__main__":
    main()
