-- V118: 三级用户层级「普通观众 / 普通员工 / 管理员」（2026-11-27）
--
-- 背景：需求要求把用户权限收敛成三个层级。现状已有 6 个角色
--   ROLE_ADMIN / ROLE_TENANT_ADMIN / ROLE_ORG_ADMIN（= 管理员）
--   ROLE_DEPT_LEADER / ROLE_MEMBER / ROLE_USER        （= 普通员工）
-- 缺的是**只读**层级，故只新增一个角色 ROLE_VIEWER，存量账号零影响
-- （改现有角色的语义等于给 370+ 用户集体换权限，那是不可接受的）。
--
-- 层级推导**只在代码里做一次**：PermissionCatalog#accessLevel
--   isAdmin          -> ADMIN
--   有任一员工角色    -> STAFF（更高层级优先，避免「转岗后忘收观众角色」导致降权）
--   仅 ROLE_VIEWER   -> VIEWER
-- 前端拿 /auth/me 的 accessLevel 做入口显隐，后端用 isViewer 兜底拦截。

INSERT INTO sys_role (tenant_id, role_code, name, type, data_scope, created_at, created_by)
SELECT 0, 'ROLE_VIEWER', '普通观众', 'BUSINESS', 'SELF', NOW(6), 0
WHERE NOT EXISTS (SELECT 1 FROM sys_role WHERE role_code = 'ROLE_VIEWER');

-- 观众**不绑任何权限点**：它靠 PermissionCatalog 的 READERS 集合拿到只读类权限
-- （对话 / 检索 / 用数字员工 / 看项目与文档），写类权限码不在其中。
-- 不建 sys_role_permission 行是刻意的：一旦有人往这个角色上挂权限点，
-- 「只读」语义就无声消失了，而共享同一套 GRANTS 的角色也会被连带影响。
