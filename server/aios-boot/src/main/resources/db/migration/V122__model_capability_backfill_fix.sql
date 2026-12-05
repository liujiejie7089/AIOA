-- V122: 修正 V121 的能力回填 —— 能力线索要看「模型名 + 模型标识」
--
-- 背景（2026-12-05 实测）：V121 只按 `model_name` 匹配，于是
--   provider_key = 'deepseek-reasoner' / model_name = 'deepseek-v4-pro'
-- 这一行被标成「无深度思考」—— 而它实测**是有** reasoning_content 的
-- （chunks=175/91/689，2026-12-05 思维链排查记录）。原因是上游只认 deepseek-v4-pro
-- 这个名字，管理员把能力信息放在了标识里。
--
-- 这里把标识也纳入匹配重跑一遍回填（与 ModelCapability.infer() 修正后的口径一致）。
-- 只补「从无到有」，不覆盖管理员可能已手工改过的值：条件里带 `= 0`。

UPDATE `model_config` SET `cap_reasoning` = 1
 WHERE `cap_reasoning` = 0
   AND LOWER(CONCAT(`model_name`, ' ', `provider_key`)) REGEXP 'reasoner|deepseek-r1|-r1-|qwq|o1|o3|o4|thinking|hunyuan-t1|glm-z1';

UPDATE `model_config` SET `cap_multimodal` = 1
 WHERE `cap_multimodal` = 0
   AND LOWER(CONCAT(`model_name`, ' ', `provider_key`)) REGEXP '(-vl|vl-|vision|omni|gpt-4o|gpt-4\\.1|gpt-5|gemini|yi-vision|qwen-vl|internvl|llava)';
