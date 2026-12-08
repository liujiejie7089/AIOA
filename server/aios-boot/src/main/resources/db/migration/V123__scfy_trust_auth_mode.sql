-- V123 四川非遗（scfy）认证模式：API_KEY → TRUST（2026-12-08）
--
-- 背景：V113 建种子时照抄 qq_mail 模板把 auth_mode 写成 'API_KEY'，但 scfy 的
-- /show/* 接口**免登录**、config_keys='[]'、没有任何应用/用户凭据。后果：
--   · 前端 detail 返回 mode=API_KEY ⇒ openConnector 走「填凭据」弹层；
--   · 用户点「连接并验证」提交空表单 ⇒ 后端 connectWithCredential 校验
--     auth_mode != CREDENTIAL ⇒ 报「该连接器不支持凭据连接方式」（2026-12-08 现场截图）；
--   · 关闭再打开时同样被拽进这条错误路径，虽然数据源本身完全可用。
--
-- 修法：用独立的 TRUST 模式把「无凭据」与「有应用凭据」分开：
--   · 前端据 mode=TRUST 直接调 /connect/trust，不弹表单；
--   · 后端直接置 CONNECTED 并自动信任内置 MCP；
--   · usableForAgent 认 TRUST + CONNECTED，不再误走 API_KEY 的 configReady 分支。
--
-- 幂等：已是 TRUST 则不动。回滚：UPDATE ... SET auth_mode='API_KEY' WHERE code='scfy'。
UPDATE connector_def
   SET auth_mode = 'TRUST', updated_at = NOW(6)
 WHERE tenant_id = 0
   AND code = 'scfy'
   AND auth_mode <> 'TRUST';
