-- ============================================================================
-- V119 非遗（scfy）连接器收紧为 RESTRICTED：平台白名单 + 租户接入 双层门控
--
-- 背景：V115 把 scfy 从 OPEN 改成 TENANT，但「租户层」判据只问
--   connector_tenant_access.enabled，而存量平移时把所有 ENABLED 租户都置成了 enabled=1
--   （tenant 0,2,56..62）。结果是任何租户管理员进「连接器配置」把开关打开，
--   就能调用非遗 69 个工具 —— 非遗能力本应只对 tenant 5（四川非遗）开放。
--
-- 本迁移做三件事，全部可回滚：
--   1) 新建 connector_allowed_tenant 平台白名单表（数据驱动，不硬编码 code/tenant）。
--      只放一行：scfy + tenant 5。RESTRICTED 连接器必须先命中本表，再看租户接入。
--   2) scfy 的 access_mode 由 TENANT 改为 RESTRICTED。
--      TENANT = 租户自己启用即可；RESTRICTED = 平台白名单 AND 租户启用，
--      两者都走 ConnectorTenantAccessService 的同一套判据，不新增第二套开关源。
--   3) 存量清理：把 scfy 下「不在白名单」的租户接入行软删（enabled=0 + deleted_at），
--      保留行以便审计与回滚，不物理删。这样现网非非遗租户立即失去调用权。
--
-- 判据链（改后，全部复用 ConnectorTenantAccessService.decide / tenantReady）：
--   manifest 可见性  -> McpRegistryService.manifest()
--   用户端 configReady -> ConnectorCatalogService.configReadyInternal()
--   hub 每次 tools/call -> mcp-hub scfy/server.py::_authorize() 回调 check 端点
--   三处共用同一判据，杜绝「看得到但调不动 / 调得动但看不到」漂移。
--
-- 回滚：
--   UPDATE connector_def SET access_mode='TENANT' WHERE tenant_id=0 AND code='scfy';
--   恢复被软删的行：UPDATE connector_tenant_access SET enabled=1, deleted_at=NULL
--     WHERE connector_code='scfy' AND tenant_id IN (0,2,56,57,58,59,60,61,62);
--   DROP TABLE connector_allowed_tenant;
-- ============================================================================

-- 1) 平台白名单表（平台级，数据驱动）。enabled=0 即「平台停用该租户的接入资格」。
CREATE TABLE IF NOT EXISTS connector_allowed_tenant (
  id             BIGINT NOT NULL AUTO_INCREMENT,
  connector_code VARCHAR(64) NOT NULL COMMENT '连接器 code（connector_def.code）',
  tenant_id      BIGINT NOT NULL COMMENT '被允许接入的租户 ID（生产四川非遗 = 5）',
  enabled        TINYINT(1) NOT NULL DEFAULT 1 COMMENT '1=允许该租户接入此连接器',
  remark         VARCHAR(255),
  created_by     BIGINT,
  created_at     DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at     DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  UNIQUE KEY uk_allowed_tenant (connector_code, tenant_id),
  KEY idx_allowed_code (connector_code, enabled)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- 2) 白名单种子：仅四川非遗租户。ON DUPLICATE KEY 保证重跑幂等。
--    生产库 tenant_id=5 由 scfy_admin 所属租户提供；本地库暂无该租户时，
--    这行仍是「只有 5 可接入」的权威声明，不影响其它租户被拒绝。
INSERT INTO connector_allowed_tenant (connector_code, tenant_id, enabled, remark, created_by)
VALUES ('scfy', 5, 1, '四川非遗租户专用（生产 tenant_id=5 / scfy_admin）', 0)
ON DUPLICATE KEY UPDATE enabled = 1, remark = VALUES(remark), updated_at = NOW(6);

-- 3) scfy 接入模式 TENANT -> RESTRICTED（幂等：已是 RESTRICTED 则不动）。
UPDATE connector_def
   SET access_mode = 'RESTRICTED', updated_at = NOW(6)
 WHERE tenant_id = 0
   AND code = 'scfy'
   AND access_mode <> 'RESTRICTED';

-- 4) 存量清理：scfy 下所有「不在平台白名单」的租户接入行一律停用 + 软删。
--    用 LEFT JOIN ... IS NULL 而非 NOT IN 子查询，避免 NULL 语义与 MySQL 半连接坑。
--    注意：软删行会占用 uk_tenant_access(tenant_id, connector_code) 唯一键（见 pitfalls 80），
--    将来若要把某租户加回白名单，须走 reviveAndUpdate 裸 SQL 复活，不能直接 INSERT。
UPDATE connector_tenant_access a
  LEFT JOIN connector_allowed_tenant w
    ON w.connector_code = a.connector_code
   AND w.tenant_id = a.tenant_id
   AND w.enabled = 1
   SET a.enabled = 0,
       a.deleted_at = NOW(6),
       a.updated_at = NOW(6)
 WHERE a.connector_code = 'scfy'
   AND a.deleted_at IS NULL
   AND w.id IS NULL;

-- 5) 平台白名单模式下的逃生开关默认值放在 application.yml（aios.connector.allow-all-tenants，
--    由环境变量 AIOS_CONNECTOR_ALLOW_ALL_TENANTS 注入，默认 false）。StartupCheckRunner 对
--    非 dev profile 打开该开关 fail-closed（拒绝启动）。
