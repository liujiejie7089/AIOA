-- V116: 修正词元计量口径（2026-11-27）
-- 背景：此前管理端把单价写死为 0.00012 元/词元（= ¥120/百万），而 DeepSeek 官方
--       Flash 高峰价为「输入未命中 ¥2/百万、输出 ¥8/百万、缓存命中 ¥0.04/百万」，
--       相差约 15~60 倍。价格必须可配置，且命中缓存不能按未命中价计。
-- 设计：单价存「元/百万词元」，按 provider_key + model_name 解析（支持 '*' 通配回退）；
--       记账时把单价快照与金额一并写进 token_ledger，改价不影响历史流水。

CREATE TABLE IF NOT EXISTS model_price (
  id                       BIGINT AUTO_INCREMENT PRIMARY KEY,
  tenant_id                BIGINT       NOT NULL DEFAULT 0 COMMENT '租户隔离：0=平台默认',
  provider_key             VARCHAR(32)  NOT NULL COMMENT 'provider key，如 deepseek；*=通配',
  model_name               VARCHAR(128) NOT NULL DEFAULT '*' COMMENT '模型名；*=该 provider 通配',
  input_price_per_million  DECIMAL(18,6) NOT NULL COMMENT '输入未命中价（元/百万词元）',
  output_price_per_million DECIMAL(18,6) NOT NULL COMMENT '输出价（元/百万词元）',
  cache_hit_price_per_million DECIMAL(18,6) NOT NULL DEFAULT 0 COMMENT '缓存命中输入价（元/百万词元）',
  status                   VARCHAR(20)  NOT NULL DEFAULT 'ENABLED' COMMENT 'ENABLED/DISABLED',
  remark                   VARCHAR(255) NULL COMMENT '价格来源与生效说明',
  created_at               DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at               DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  created_by               BIGINT       NULL,
  UNIQUE KEY uk_model_price (tenant_id, provider_key, model_name)
) ENGINE = InnoDB COMMENT = '模型词元单价（元/百万词元，按高峰价保守计量）';

-- 官方现价（2026-11-27 查证）：Flash 高峰输入未命中 ¥2/百万、输出 ¥8/百万、命中 ¥0.04/百万。
-- 旧模型名 deepseek-chat 仍映射到 Flash 系列，故同价；空闲时段实际更便宜，这里按高峰保守计量。
INSERT INTO model_price
  (tenant_id, provider_key, model_name, input_price_per_million, output_price_per_million,
   cache_hit_price_per_million, status, remark, created_by)
VALUES
  (0, 'deepseek', 'deepseek-chat',  2.000000, 8.000000, 0.040000, 'ENABLED', 'DeepSeek Flash 高峰价（2026-11-27 官方价）', 0),
  (0, 'deepseek', 'deepseek-flash', 2.000000, 8.000000, 0.040000, 'ENABLED', 'DeepSeek Flash 高峰价（2026-11-27 官方价）', 0),
  (0, 'deepseek', '*',              2.000000, 8.000000, 0.040000, 'ENABLED', 'DeepSeek 其他模型保守回退价', 0)
ON DUPLICATE KEY UPDATE status = VALUES(status);

ALTER TABLE token_ledger
  ADD COLUMN cache_hit_tokens INT NOT NULL DEFAULT 0 COMMENT '上游 usage 缓存命中输入词元' AFTER completion_tokens,
  ADD COLUMN cache_miss_tokens INT NOT NULL DEFAULT 0 COMMENT '上游 usage 未命中输入词元' AFTER cache_hit_tokens,
  ADD COLUMN input_price_per_million DECIMAL(18,6) NULL COMMENT '记账时的输入未命中单价快照（元/百万）' AFTER total_tokens,
  ADD COLUMN output_price_per_million DECIMAL(18,6) NULL COMMENT '记账时的输出单价快照（元/百万）' AFTER input_price_per_million,
  ADD COLUMN cache_hit_price_per_million DECIMAL(18,6) NULL COMMENT '记账时的缓存命中单价快照（元/百万）' AFTER output_price_per_million,
  ADD COLUMN amount_yuan DECIMAL(18,6) NULL COMMENT '本笔金额（元），记账时按快照算出' AFTER cache_hit_price_per_million,
  ADD COLUMN price_source VARCHAR(20) NULL COMMENT 'MODEL=命中模型配置 / DEFAULT=代码兜底价' AFTER amount_yuan;

-- 存量流水按新口径补算：没有缓存字段 ⇒ 全部输入按未命中价；金额 = 输入*2 + 输出*8（元/百万）。
-- price_source 标 LEGACY 以便与真机新流水区分；不修改 prompt/completion/total 原值。
UPDATE token_ledger
SET cache_hit_tokens = 0,
    cache_miss_tokens = COALESCE(prompt_tokens, 0),
    input_price_per_million = 2.000000,
    output_price_per_million = 8.000000,
    cache_hit_price_per_million = 0.040000,
    amount_yuan = ROUND((COALESCE(prompt_tokens,0) * 2.0 + COALESCE(completion_tokens,0) * 8.0) / 1000000.0, 6),
    price_source = 'LEGACY'
WHERE amount_yuan IS NULL;
