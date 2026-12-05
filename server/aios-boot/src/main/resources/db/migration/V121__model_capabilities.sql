-- V121: 模型能力标注 + 本系统适用性（管理端「模型管理」在模型名后标注类型）
--
-- 背景（2026-12-05 用户要求）：后端接取（含「一键拉取厂商模型」）的模型只有一串裸模型名，
-- 用户看不出它是多模态 / 深度思考 / 图片生成，也看不出**能不能在本系统用**。
-- 实测踩过的坑：
--   · 默认模型 dashscope/qwen-plus 不返回 reasoning_content ⇒ 「深度思考」永远没有思维链，
--     只有显式选 deepseek-reasoner 才有（2026-12-05 排查记录）；
--   · 图片生成模型（dall-e / wanx / flux）走的是 /images/generations，不是 chat/completions，
--     配进本系统会**必然 400**，用户只会看到「生成中断」；
--   · embedding / rerank / tts / asr 类模型同理不可用于对话。
-- 所以能力与适用性必须落库、可人工改、并在列表里一眼可见。
--
-- 字段口径：
--   cap_multimodal  1 = 支持图片/文档等多模态输入（vl / vision / omni / gpt-4o / gemini …）
--   cap_reasoning   1 = 返回 reasoning_content（reasoner / r1 / o1 / o3 / qwq / thinking …）
--   cap_image_gen   1 = 图片生成（dall-e / wanx / flux / seedream / imagen …）
--   cap_tool_call   1 = 支持 function calling —— **本系统 agent 循环依赖它**，
--                   0 表示只能单轮问答（联网检索/连接器/表单闸都用不了）
--   system_fit      SUPPORTED   = 可直接用于本系统对话
--                   PARTIAL     = 能对话但部分能力受限（如不支持工具调用 ⇒ 无联网检索）
--                   UNSUPPORTED = 不可用于本系统对话（图片生成 / 向量 / 语音类）
--   fit_note        适用性说明（为什么 PARTIAL / UNSUPPORTED），可直接展示给管理员
--
-- 默认值刻意保守：cap_* 默认 0（未知即不宣称具备），cap_tool_call 默认 1（多数对话模型支持），
-- system_fit 默认 SUPPORTED（存量配置都是已在用的对话模型，不能因为加列把它们标成不可用）。

ALTER TABLE `model_config`
    ADD COLUMN `cap_multimodal` TINYINT(1)  NOT NULL DEFAULT 0 COMMENT '多模态输入（图片/文档）1=支持' AFTER `model_name`,
    ADD COLUMN `cap_reasoning`  TINYINT(1)  NOT NULL DEFAULT 0 COMMENT '深度思考（返回 reasoning_content）1=支持' AFTER `cap_multimodal`,
    ADD COLUMN `cap_image_gen`  TINYINT(1)  NOT NULL DEFAULT 0 COMMENT '图片生成 1=支持' AFTER `cap_reasoning`,
    ADD COLUMN `cap_tool_call`  TINYINT(1)  NOT NULL DEFAULT 1 COMMENT '工具调用 1=支持（本系统 agent 循环依赖）' AFTER `cap_image_gen`,
    ADD COLUMN `system_fit`     VARCHAR(16) NOT NULL DEFAULT 'SUPPORTED' COMMENT '本系统适用性 SUPPORTED/PARTIAL/UNSUPPORTED' AFTER `cap_tool_call`,
    ADD COLUMN `fit_note`       VARCHAR(255) NULL    DEFAULT NULL COMMENT '适用性说明（为何 PARTIAL/UNSUPPORTED）' AFTER `system_fit`;

-- —— 存量数据回填：按模型名推断，与 ModelCapability.infer() 同一套规则 ——
-- 深度思考
UPDATE `model_config` SET `cap_reasoning` = 1
 WHERE LOWER(`model_name`) REGEXP 'reasoner|deepseek-r1|-r1-|qwq|o1|o3|o4|thinking|hunyuan-t1|glm-z1';
-- 多模态
UPDATE `model_config` SET `cap_multimodal` = 1
 WHERE LOWER(`model_name`) REGEXP '(-vl|vl-|vision|omni|gpt-4o|gpt-4\\.1|gpt-5|gemini|yi-vision|qwen-vl|internvl|llava)';
-- 图片生成：这类模型**不能**用于本系统对话（走 /images/generations，不是 chat/completions）
UPDATE `model_config`
   SET `cap_image_gen` = 1, `cap_tool_call` = 0, `system_fit` = 'UNSUPPORTED',
       `fit_note` = '图片生成模型走 /images/generations，不是 chat/completions，配进本系统会必然失败'
 WHERE LOWER(`model_name`) REGEXP '(dall-e|dalle|wanx|flux|seedream|imagen|stable-diffusion|midjourney|sdxl)';
-- 向量 / 重排 / 语音：同样不可用于对话
UPDATE `model_config`
   SET `cap_tool_call` = 0, `system_fit` = 'UNSUPPORTED',
       `fit_note` = '向量/重排/语音类模型不提供对话补全，不能用于本系统问答'
 WHERE LOWER(`model_name`) REGEXP '(embedding|embed-|text-embedding|rerank|reranker|bge-|tts|asr|whisper|speech)';
-- 内部回声模型（演示兜底）：能对话但不支持工具调用
UPDATE `model_config`
   SET `cap_tool_call` = 0, `system_fit` = 'PARTIAL',
       `fit_note` = '演示兜底模型：可对话，但不支持工具调用（无联网检索/连接器）'
 WHERE `provider_key` = 'echo' OR `base_url` LIKE 'internal://%';
