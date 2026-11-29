-- ============================================================================
-- V120 非遗（scfy）平台级调用与租户分配（docs/106）
--
-- 背景：V119 把非遗收紧成 RESTRICTED（平台白名单 + 租户启用），只有 tenant 5
--   可用。平台管理员自己核查数据、以及把专项能力分配给其它租户时，只能手工改库，
--   既没有管理入口，也没有「谁在什么时候授权了谁」的记录。
--
-- 本迁移只做加法，可回滚：
--   1) connector_def 增平台直调开关（默认 0，只有 scfy 置 1）。平台放行仍须
--      Java 侧 ROLE_ADMIN 角色判据同时成立，光有开关不放行。
--   2) connector_allowed_tenant 增分配治理字段（不新建第二套白名单表，避免
--      两个授权源漂移）。既有 scfy+5 行取默认值，行为不变。
--   3) 新表 connector_access_grant_log 记每次授权变更（含 before/after）。
--   4) mcp_tool_audit 增 caller_scope / effective_tenant_id，区分平台调用与
--      租户调用，历史行默认 TENANT。
--
-- 判据落点：ConnectorTenantAccessService.decide()（唯一入口），hub 每次 tools/call
--   回调 /api/v1/mcp/access/scfy/check，不缓存判定。
--
-- 回滚（保留审计数据）：
--   UPDATE connector_def SET platform_call_enabled = 0 WHERE code = 'scfy';
--   UPDATE connector_allowed_tenant SET enabled = 0 WHERE connector_code = 'scfy'
--     AND tenant_id <> 5;
--   DROP TABLE connector_access_grant_log;
--   若要彻底回退可 DROP 新增列；建议保留列与审计表以便追溯。
--
-- 注意：本文件任何位置（含注释）都不要写 Spring 占位符语法，Flyway 会解析并报错。
-- ============================================================================

-- 1) 平台直调总开关
ALTER TABLE connector_def
  ADD COLUMN platform_call_enabled TINYINT(1) NOT NULL DEFAULT 0
    COMMENT '平台管理员是否可直调本连接器（仍须 ROLE_ADMIN 角色判据）',
  ADD COLUMN platform_call_by BIGINT NULL,
  ADD COLUMN platform_call_at DATETIME(6) NULL;

UPDATE connector_def
   SET platform_call_enabled = 1, platform_call_by = 0, platform_call_at = NOW(6),
       updated_at = NOW(6)
 WHERE tenant_id = 0 AND code = 'scfy';

-- 2) 白名单表扩展为分配记录。enabled 仍是唯一生效判据，新字段只做治理与追溯。
ALTER TABLE connector_allowed_tenant
  ADD COLUMN grant_mode VARCHAR(24) NOT NULL DEFAULT 'ELIGIBILITY_ONLY'
    COMMENT 'ELIGIBILITY_ONLY=仅授权资格；PROVISIONED=平台代租户启用',
  ADD COLUMN reason VARCHAR(255),
  ADD COLUMN assigned_by BIGINT,
  ADD COLUMN assigned_at DATETIME(6),
  ADD COLUMN revoked_by BIGINT,
  ADD COLUMN revoked_at DATETIME(6);

UPDATE connector_allowed_tenant
   SET assigned_by = 0, assigned_at = NOW(6),
       reason = 'V120 迁移：存量平台白名单平移为分配记录'
 WHERE connector_code = 'scfy' AND enabled = 1;

-- 3) 授权变更审计（与工具调用审计分工：这里记「谁给了权限」）
CREATE TABLE IF NOT EXISTS connector_access_grant_log (
  id                BIGINT NOT NULL AUTO_INCREMENT,
  connector_code    VARCHAR(64) NOT NULL,
  tenant_id         BIGINT NOT NULL,
  action            VARCHAR(32) NOT NULL COMMENT 'GRANT/REVOKE/ENABLE/DISABLE/PLATFORM_CALL_ON/OFF',
  actor_id          BIGINT,
  actor_tenant_id   BIGINT,
  reason            VARCHAR(255),
  before_json       TEXT,
  after_json        TEXT,
  created_at        DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  KEY idx_grant_log_code_tenant (connector_code, tenant_id),
  KEY idx_grant_log_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 4) 工具调用审计的调用面标记
ALTER TABLE mcp_tool_audit
  ADD COLUMN caller_scope VARCHAR(16) NOT NULL DEFAULT 'TENANT',
  ADD COLUMN effective_tenant_id BIGINT NULL;
