package cn.aios.common.support;

import java.util.List;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * 模型能力标注 + 本系统适用性推断（V121，2026-12-05 用户要求）。
 *
 * <p><b>为什么需要</b>：管理端「一键拉取厂商模型」拿回来的只是一串裸模型名，用户看不出
 * 它是多模态 / 深度思考 / 图片生成，也看不出<b>能不能在本系统用</b>。实测踩过的坑：
 * <ul>
 *   <li>默认模型 {@code dashscope/qwen-plus} 不返回 {@code reasoning_content} ⇒
 *       「深度思考」永远没有思维链，只有显式选 {@code deepseek-reasoner} 才有；</li>
 *   <li>图片生成模型走 {@code /images/generations} 而不是 {@code chat/completions}，
 *       配进本系统会<b>必然 400</b>，用户只看到「生成中断」；</li>
 *   <li>embedding / rerank / tts / asr 同理不可用于对话。</li>
 * </ul>
 *
 * <p><b>口径</b>：推断只按模型名（大小写不敏感）做，<b>不联网、不调上游</b> —— 拉取列表时
 * 不能为每个模型多打一次请求。结果是「大概率对」的默认值，管理员可在表单里手工改。
 * 未知模型一律按「不具备」处理（保守方向：宁可少标一项能力，也不要让用户以为能用）。
 *
 * <p><b>2026-12-11 从 {@code aios-admin} 下沉到 {@code aios-common}</b>：用户端
 * 「选了不能思考的模型，思考开关要禁用并提示」需要同一套判据给<b>用户自建账号</b>用
 * （{@code aios-resource} 不依赖 {@code aios-admin}）。复制一份会立刻变成第二份真相
 * 并漂移，所以移动而不是拷贝。
 */
public final class ModelCapability {

    /** 可直接用于本系统对话。 */
    public static final String FIT_SUPPORTED = "SUPPORTED";

    /** 能对话但部分能力受限（如不支持工具调用 ⇒ 无联网检索 / 连接器）。 */
    public static final String FIT_PARTIAL = "PARTIAL";

    /** 不可用于本系统对话（图片生成 / 向量 / 语音类）。 */
    public static final String FIT_UNSUPPORTED = "UNSUPPORTED";

    public static final List<String> FIT_VALUES = List.of(FIT_SUPPORTED, FIT_PARTIAL, FIT_UNSUPPORTED);

    private static final Pattern REASONING = Pattern.compile(
            "reasoner|deepseek-r1|-r1-|qwq|\\bo1\\b|\\bo3\\b|\\bo4\\b|thinking|hunyuan-t1|glm-z1",
            Pattern.CASE_INSENSITIVE);

    private static final Pattern MULTIMODAL = Pattern.compile(
            "-vl|vl-|vision|omni|gpt-4o|gpt-4\\.1|gpt-5|gemini|yi-vision|qwen-vl|internvl|llava",
            Pattern.CASE_INSENSITIVE);

    private static final Pattern IMAGE_GEN = Pattern.compile(
            "dall-e|dalle|wanx|flux|seedream|imagen|stable-diffusion|midjourney|sdxl",
            Pattern.CASE_INSENSITIVE);

    private static final Pattern NON_CHAT = Pattern.compile(
            "embedding|embed-|text-embedding|rerank|reranker|bge-|tts|asr|whisper|speech",
            Pattern.CASE_INSENSITIVE);

    private ModelCapability() {
    }

    /**
     * 按模型名推断能力与适用性。
     *
     * @param modelName    请求体 model 名（如 {@code deepseek-reasoner}）
     * @param providerKey  模型标识（{@code echo} / {@code internal://} 视为演示兜底）
     * @param baseUrl      接入地址（用于识别内部回声模型）
     */
    public static Inferred infer(String modelName, String providerKey, String baseUrl) {
        String name = modelName == null ? "" : modelName.trim();
        boolean internal = "echo".equalsIgnoreCase(providerKey)
                || (baseUrl != null && baseUrl.startsWith("internal://"));
        // 能力线索要看 **模型名 + 模型标识**：
        // 实测存在「标识带能力、模型名不带」的配法 —— provider_key=deepseek-reasoner 配的
        // model_name 是 deepseek-v4-pro（上游只认这个名字），只按 model_name 匹配会把它
        // 标成「无深度思考」，而它实测是有 reasoning_content 的（chunks=175/91/689）。
        String hint = name + " " + (providerKey == null ? "" : providerKey.trim());
        boolean reasoning = REASONING.matcher(hint).find();
        boolean multimodal = MULTIMODAL.matcher(hint).find();
        boolean imageGen = IMAGE_GEN.matcher(hint).find();
        boolean nonChat = NON_CHAT.matcher(hint).find();

        // 图片生成 / 向量 / 语音：都不是对话补全模型，本系统用不了
        if (imageGen || nonChat) {
            String note = imageGen
                    ? "图片生成模型走 /images/generations，不是 chat/completions，配进本系统会必然失败"
                    : "向量/重排/语音类模型不提供对话补全，不能用于本系统问答";
            return new Inferred(multimodal, false, imageGen, false, FIT_UNSUPPORTED, note);
        }
        if (internal) {
            return new Inferred(false, false, false, false, FIT_PARTIAL,
                    "演示兜底模型：可对话，但不支持工具调用（无联网检索/连接器）");
        }
        // 未知模型不宣称具备任何能力，但默认可对话、默认支持工具调用（多数对话模型支持）
        return new Inferred(multimodal, reasoning, false, true, FIT_SUPPORTED, null);
    }

    /** 推断结果：能力三项 + 工具调用 + 适用性 + 说明。 */
    public record Inferred(
            boolean multimodal,
            boolean reasoning,
            boolean imageGen,
            boolean toolCall,
            String systemFit,
            String fitNote
    ) {
    }
}
