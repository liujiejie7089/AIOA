-- V117: 记录模型最近一次连通性校验结果（2026-11-27）
-- 背景：管理端「校验」按钮此前只把结果弹给当前页面，重启/换人后即丢失；用户端模型目录
--       只知道模型是否 enabled，无法区分「后端实测可用」与「只配了但没验过」。
-- 设计：校验通过/失败都落 model_config；用户端只列 enabled 模型，但把 last_check_ok=1
--       的模型排在前面并标「已校验」。last_check_ok 为 NULL 表示从未校验，不伪造通过状态。

ALTER TABLE model_config
  ADD COLUMN last_check_ok TINYINT(1) NULL COMMENT '最近一次连通性校验是否通过；NULL=从未校验' AFTER sort,
  ADD COLUMN last_check_at DATETIME(6) NULL COMMENT '最近一次连通性校验时间' AFTER last_check_ok,
  ADD COLUMN last_check_latency_ms BIGINT NULL COMMENT '最近一次校验耗时（毫秒，上游口径）' AFTER last_check_at,
  ADD COLUMN last_check_message VARCHAR(512) NULL COMMENT '最近一次校验结果说明' AFTER last_check_latency_ms,
  ADD INDEX idx_model_config_check (last_check_ok, enabled, is_default, sort);
