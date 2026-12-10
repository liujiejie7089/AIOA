package cn.aios.admin.service;

import cn.aios.admin.entity.ModelConfig;
import cn.aios.admin.entity.ModelConfigSnapshot;
import cn.aios.admin.mapper.ModelConfigMapper;
import cn.aios.admin.mapper.ModelConfigSnapshotMapper;
import cn.aios.common.support.ModelCapability;
import cn.aios.admin.support.ModelKeyCodec;
import cn.aios.common.exception.BizException;
import cn.aios.common.http.AgentHttpClient;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.math.BigDecimal;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * 模型配置服务：管理端 CRUD + 变更后向 agent 推送热加载（/internal/v1/models/apply）。
 * 推送失败不影响配置保存（agent 下线场景），agent 恢复后管理端再次保存即可同步。
 *
 * <p>V61「手动添加模型」：新增大模型类型预设、API Key 加密落库、连通性校验、启停闸门。
 */
@Slf4j
@Service
public class ModelConfigService {

    /** 连通性校验超时：足够覆盖一次真实握手，又不至于让管理端按钮一直转圈。 */
    private static final Duration CHECK_TIMEOUT = Duration.ofSeconds(15);

    /**
     * 模型拉取超时：必须显著大于 agent 侧 /models/discover 的 20s（连接 8s）。
     * 2026-12-08 之前两侧同为 15s，agent 还在等厂商回包时 Java 已断，
     * 前端只看到「拉取失败：agent 不可达」—— 用户反复重试也没用。
     */
    private static final Duration DISCOVER_TIMEOUT = Duration.ofSeconds(45);

    private static final List<ModelPreset> PRESETS = List.of(
            // 2026-11-04：候选里原来的 MiniMax-Text-01 / MiniMax-M1 / abab6.5s-chat 已被厂商下线
            // （实测 /models 对这三个都回 404 not_found_error），新手照候选填就会在第一次对话里炸。
            // 这里换成本账号 /models 当前真实返回的 9 个模型，并用最新的 MiniMax-M3.1-Flash 作默认。
            new ModelPreset("minimax", "MiniMax", "https://api.minimax.chat/v1", "MiniMax-M3.1-Flash",
                    "MINIMAX_API_KEY", new BigDecimal("0.30"), 200000,
                    List.of("MiniMax-M3.1-Flash", "MiniMax-M3", "MiniMax-M2.7", "MiniMax-M2.7-highspeed",
                            "MiniMax-M2.5", "MiniMax-M2.5-highspeed", "MiniMax-M2.1",
                            "MiniMax-M2.1-highspeed", "MiniMax-M2")),
            new ModelPreset("deepseek", "DeepSeek", "https://api.deepseek.com", "deepseek-chat",
                    "DEEPSEEK_API_KEY", new BigDecimal("0.30"), 65536,
                    List.of("deepseek-chat", "deepseek-reasoner")),
            new ModelPreset("dashscope", "阿里云百炼", "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    "qwen-plus", "DASHSCOPE_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("qwen-plus", "qwen-max", "qwen-turbo", "qwen-long")),
            new ModelPreset("vllm", "vLLM 私有部署", "http://127.0.0.1:8001/v1", "Qwen2.5-7B-Instruct",
                    "VLLM_API_KEY", new BigDecimal("0.30"), 32768,
                    List.of("Qwen2.5-7B-Instruct", "Qwen2.5-14B-Instruct", "Qwen2.5-32B-Instruct")),
            new ModelPreset("ollama", "Ollama 本地", "http://127.0.0.1:11434/v1", "qwen2.5:7b",
                    "OLLAMA_API_KEY", new BigDecimal("0.30"), 32768,
                    List.of("qwen2.5:7b", "qwen2.5:14b", "llama3.1:8b")),
            /* ---- 2026-11-05 扩充：市面上常用的 OpenAI 兼容厂家 ----
               为什么只收「OpenAI 兼容」：agent 侧所有非 echo 的 provider 都走 openai_compatible
               驱动，协议不同的（如 Anthropic 原生 /v1/messages）列进来只会让用户拿到看不懂的 404。
               本地化厂家（方舟/混元/星火/百川/零一/阶跃）与聚合网关（硅基/OpenRouter/Groq）
               都提供兼容端点，故一并列出。与 user-client 的 PROVIDER_CATALOG、
               agent 的 _REGISTRY_SPEC 三处同源，改一处要顺手改另两处。 */
            // 2026-11-27：用户账号 /v1/models 实测只剩 kimi-k3 / kimi-k3.1-pro，
            // 旧的 kimi-k2-0905-preview 与 moonshot-v1-* 候选已不可用，避免新建后第一次调用就 404。
            new ModelPreset("moonshot", "月之暗面 Kimi", "https://api.moonshot.cn/v1", "kimi-k3",
                    "MOONSHOT_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("kimi-k3", "kimi-k3.1-pro")),
            new ModelPreset("zhipu", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-4.6",
                    "ZHIPU_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("glm-4.6", "glm-4-plus", "glm-4-air", "glm-4-flash")),
            new ModelPreset("ark", "火山方舟（豆包）", "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-1.6",
                    "ARK_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("doubao-seed-1.6", "doubao-pro-32k", "doubao-lite-32k")),
            new ModelPreset("hunyuan", "腾讯混元", "https://api.hunyuan.cloud.tencent.com/v1",
                    "hunyuan-turbos-latest", "HUNYUAN_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("hunyuan-turbos-latest", "hunyuan-turbo", "hunyuan-pro")),
            new ModelPreset("spark", "讯飞星火", "https://spark-api-open.xf-yun.com/v1", "4.0Ultra",
                    "SPARK_API_KEY", new BigDecimal("0.30"), 32768,
                    List.of("4.0Ultra", "generalv3.5", "lite")),
            new ModelPreset("baichuan", "百川智能", "https://api.baichuan-ai.com/v1", "Baichuan4-Turbo",
                    "BAICHUAN_API_KEY", new BigDecimal("0.30"), 32768,
                    List.of("Baichuan4-Turbo", "Baichuan4", "Baichuan3-Turbo")),
            new ModelPreset("yi", "零一万物", "https://api.lingyiwanwu.com/v1", "yi-lightning",
                    "YI_API_KEY", new BigDecimal("0.30"), 16384,
                    List.of("yi-lightning", "yi-large", "yi-medium")),
            new ModelPreset("stepfun", "阶跃星辰", "https://api.stepfun.com/v1", "step-2-16k",
                    "STEPFUN_API_KEY", new BigDecimal("0.30"), 32768,
                    List.of("step-2-16k", "step-1-256k", "step-1-8k")),
            new ModelPreset("siliconflow", "硅基流动", "https://api.siliconflow.cn/v1",
                    "deepseek-ai/DeepSeek-V3", "SILICONFLOW_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct",
                            "Pro/Llama-3.3-70B-Instruct")),
            new ModelPreset("openai", "OpenAI", "https://api.openai.com/v1", "gpt-4o-mini",
                    "OPENAI_API_KEY", new BigDecimal("0.30"), 128000,
                    List.of("gpt-4o-mini", "gpt-4o", "gpt-4.1-mini")),
            new ModelPreset("gemini", "Google Gemini",
                    "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.0-flash",
                    "GEMINI_API_KEY", new BigDecimal("0.30"), 1000000,
                    List.of("gemini-2.0-flash", "gemini-1.5-pro", "gemini-1.5-flash")),
            new ModelPreset("openrouter", "OpenRouter（多模型聚合）", "https://openrouter.ai/api/v1",
                    "openai/gpt-4o-mini", "OPENROUTER_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("openai/gpt-4o-mini", "anthropic/claude-3.5-sonnet",
                            "google/gemini-2.0-flash-001")),
            new ModelPreset("groq", "Groq（低延迟）", "https://api.groq.com/openai/v1",
                    "llama-3.3-70b-versatile", "GROQ_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("llama-3.3-70b-versatile", "llama-3.1-8b-instant")),
            new ModelPreset("mistral", "Mistral", "https://api.mistral.ai/v1", "mistral-large-latest",
                    "MISTRAL_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("mistral-large-latest", "mistral-small-latest")),
            new ModelPreset("xai", "xAI Grok", "https://api.x.ai/v1", "grok-2-latest",
                    "XAI_API_KEY", new BigDecimal("0.30"), 131072,
                    List.of("grok-2-latest", "grok-beta")),
            // 2026-11-04：「回声（演示兜底）」已按运营要求下线，不再作为可新增的模型类型。
            // agent 侧仍保留 echo 作为**进程内最后兜底**（模型缺 Key / 全部不可用时不至于整条会话失败），
            // 但它不再出现在管理端列表、用户端平台模型下拉与新增类型预设里。
            new ModelPreset("custom", "自定义（OpenAI 兼容）", "", "", "", new BigDecimal("0.30"), 0,
                    List.of()));

    /** 快照保留条数：够回溯最近若干次改动，又不会把表撑大。 */
    private static final int SNAPSHOT_KEEP = 30;

    private final ModelConfigMapper mapper;
    private final ModelConfigSnapshotMapper snapshotMapper;
    private final ObjectMapper objectMapper;
    private final ModelKeyCodec keyCodec;
    /** 服务间令牌：agent 的 `/internal/v1/*` 已强制校验（2026-10-18），无票直接 401。 */
    private final cn.aios.security.ServiceTokenProvider serviceTokenProvider;
    private final HttpClient httpClient = AgentHttpClient.agentBuilder()
            .connectTimeout(Duration.ofSeconds(5))
            .build();

    @Value("${aios.agent.base-url:http://127.0.0.1:8000}")
    private String agentBaseUrl;

    /**
     * M6（full-audit-2026-12-07）：回滚必须用**编程式事务**划边界。
     *
     * <p>不能把 {@code @Transactional} 挂在同类私有/protected 方法上再自调用——
     * Spring AOP 只拦截「跨 bean 的 public 调用」，自调用会绕过代理，事务注解形同虚设。
     * 这里用 setter 注入而非构造器注入，是为了不破坏现有直接 new 本服务的单元测试。
     */
    private TransactionTemplate rollbackTx;

    @Autowired
    public void setTransactionManager(PlatformTransactionManager transactionManager) {
        this.rollbackTx = new TransactionTemplate(transactionManager);
    }

    public ModelConfigService(ModelConfigMapper mapper, ModelConfigSnapshotMapper snapshotMapper,
                              ObjectMapper objectMapper, ModelKeyCodec keyCodec,
                              cn.aios.security.ServiceTokenProvider serviceTokenProvider) {
        this.mapper = mapper;
        this.snapshotMapper = snapshotMapper;
        this.objectMapper = objectMapper;
        this.keyCodec = keyCodec;
        this.serviceTokenProvider = serviceTokenProvider;
    }

    /** 调 agent 内部端点的统一鉴权头（单一口径，不要在各处手写）。 */
    private String serviceAuthHeader() {
        return "Bearer " + serviceTokenProvider.generate(cn.aios.security.ServiceTokenProvider.SVC_SERVER);
    }

    // ---------- 读取 ----------

    public List<ModelConfig> list() {
        // V117：校验通过的排前面（null 在 DESC 下排最后），其余仍按默认/手排顺序。
        // 管理端与用户端同一口径，避免「管理端看着已验，用户端还埋在下面」。
        return mapper.selectList(new LambdaQueryWrapper<ModelConfig>()
                .orderByDesc(ModelConfig::getLastCheckOk)
                .orderByDesc(ModelConfig::getIsDefault)
                .orderByAsc(ModelConfig::getSort));
    }

    /** 列表给前端：只回掩码，不带明文 Key；agent 侧「是否已配置」整列表只问一次。 */
    public List<ModelConfigView> listViews() {
        Set<String> configured = agentConfiguredKeys();
        return list().stream().map(c -> toView(c, configured)).toList();
    }

    public List<ModelPreset> presets() {
        return PRESETS;
    }

    /** 新增前判重：create 与 update 共用 upsert，若不拦住会把别人的模型静默覆盖。 */
    public boolean exists(String providerKey) {
        return mapper.selectCount(new LambdaQueryWrapper<ModelConfig>()
                .eq(ModelConfig::getProviderKey, providerKey)) > 0;
    }

    public String defaultKey() {
        ModelConfig d = mapper.selectOne(new LambdaQueryWrapper<ModelConfig>()
                .eq(ModelConfig::getIsDefault, true)
                .last("limit 1"));
        return d == null ? ModelConfig.DEFAULT_KEY : d.getProviderKey();
    }

    private ModelConfigView toView(ModelConfig cfg) {
        return toView(cfg, SYNCED_STATE);
    }

    private ModelConfigView toView(ModelConfig cfg, String syncState) {
        return toView(cfg, agentConfiguredKeys(), syncState);
    }

    private ModelConfigView toView(ModelConfig cfg, Set<String> agentConfigured, String syncState) {
        String plain = decryptOrNull(cfg);
        if (plain != null && !plain.isBlank()) {
            return ModelConfigView.of(cfg, plain, ModelConfigView.SOURCE_DB, syncState);
        }
        String envKey = readEnvKey(cfg.getApiKeyEnv());
        if (!envKey.isBlank()) {
            return ModelConfigView.of(cfg, envKey, ModelConfigView.SOURCE_ENV, syncState);
        }
        if (agentConfigured.contains(cfg.getProviderKey())) {
            return ModelConfigView.of(cfg, null, ModelConfigView.SOURCE_ENV, syncState);
        }
        return ModelConfigView.of(cfg, null, ModelConfigView.SOURCE_NONE, syncState);
    }

    private static final String SYNCED_STATE = ModelConfigView.SYNCED;

    /**
     * 密钥来源判定以**运行时**为准：管理端填写 > 本进程环境变量 > agent 侧已加载的同名环境变量。
     * 最后一条很关键 —— 服务端容器常常没有供应商 Key，但 agent 有，此时显示「未配置」是错的。
     */
    private ModelConfigView toView(ModelConfig cfg, Set<String> agentConfigured) {
        return toView(cfg, agentConfigured, SYNCED_STATE);
    }

    /** 问 agent 哪些 provider 已经拿到 Key（密钥只回「是否配置」，不回值）。 */
    private Set<String> agentConfiguredKeys() {
        Set<String> out = new LinkedHashSet<>();
        for (JsonNode node : agentProviderStates().values()) {
            if ("yes".equalsIgnoreCase(node.path("api_key_configured").asText(""))) {
                out.add(node.path("key").asText(""));
            }
        }
        return out;
    }

    /**
     * 拉 agent 当前**内存里真正生效**的 provider 状态（key → 节点）。
     *
     * <p>agent 的 {@code /internal/v1/models} 本来就回显了 model / base_url / enabled /
     * stream_enabled 等全部生效值（2026-11-04 起，为的是让管理端确认「热更新真的进了内存」），
     * 但 Java 侧一直只取 key 用 —— 于是 {@link #ensureAgentSynced()} 只能发现「agent 少了
     * 某个模型」，**模型名/接入地址被改掉它完全检测不到**。</p>
     *
     * <p>2026-12-05 现场：库里把 model_name 从 {@code deepseek-v4.1-flash} 改成上游支持的
     * {@code deepseek-v4-pro}，60 秒兜底一次都没推（key 集合没变），agent 继续按旧模型名
     * 请求 ⇒ chat/completions 恒 400，用户看到「分析已完成，但本次生成中断」。</p>
     *
     * <p>取不到（agent 离线 / 非 200）时返回空 Map：调用方按「agent 一条都没有」处理，
     * 会走一次补推，与旧行为一致。</p>
     */
    private Map<String, JsonNode> agentProviderStates() {
        try {
            HttpRequest request = HttpRequest.newBuilder()
                    .uri(URI.create(agentBaseUrl + "/internal/v1/models"))
                    .header("Authorization", serviceAuthHeader())
                    .timeout(Duration.ofSeconds(3))
                    .GET()
                    .build();
            HttpResponse<String> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() != 200) {
                return Map.of();
            }
            JsonNode providers = objectMapper.readTree(resp.body()).path("providers");
            Map<String, JsonNode> out = new LinkedHashMap<>();
            for (JsonNode node : providers) {
                String key = node.path("key").asText("");
                if (!key.isBlank()) {
                    out.put(key.toLowerCase(java.util.Locale.ROOT), node);
                }
            }
            return out;
        } catch (Exception e) {
            return Map.of();
        }
    }

    /** 库里的值与 agent 生效值是否一致（null 与空串视为相同）。 */
    private static boolean sameValue(String lib, String agent) {
        return java.util.Objects.equals(lib == null ? "" : lib.trim(),
                agent == null ? "" : agent.trim());
    }

    private static String readEnvKey(String envName) {
        if (envName == null || envName.isBlank()) {
            return "";
        }
        String v = System.getenv(envName);
        return v == null ? "" : v.trim();
    }

    /** 实际生效的 Key：管理端填写的优先，其次环境变量。 */
    private String effectiveKey(ModelConfig cfg) {
        String plain = decryptOrNull(cfg);
        if (plain != null && !plain.isBlank()) {
            return plain;
        }
        return readEnvKey(cfg.getApiKeyEnv());
    }

    /**
     * 解密 Key，**失败不抛**：返回 null 由调用方按「未配置」处理。
     *
     * <p>为什么不能让异常冒泡（2026-11-29 生产事故）：库里的密文是用旧
     * {@code AIOS_GITEE_TOKEN_ENC_KEY} 加密的，部署时该密钥被换掉后
     * {@code ModelKeyCodec.decrypt} 抛 {@code AEADBadTagException: Tag mismatch}，
     * 经 {@code listViews()} 的 stream 一路冒到 Controller ⇒
     * <b>GET /admin/models 直接 500</b>，管理端「模型管理」显示「暂无模型配置」，
     * 管理员连页面都打不开、没法重新填 Key；同一份配置推 agent 时也会整批失败。</p>
     *
     * <p>一行坏数据不该拖垮整个配置面：这里降级为「该行 Key 不可用」，
     * 其余行照常展示/推送，管理员可在页面上逐行重填。失败详情只进日志。</p>
     */
    private String decryptOrNull(ModelConfig cfg) {
        try {
            return keyCodec.decrypt(cfg.getApiKey());
        } catch (IllegalStateException e) {
            log.warn("模型 {} 的 API Key 解密失败（加密密钥与落库时不一致）：{}；"
                            + "该行按未配置处理，请在管理端重新填写 Key",
                    cfg.getProviderKey(), e.getMessage());
            return null;
        }
    }

    // ---------- 写入 ----------

    public ModelConfigView upsert(ModelConfig cfg, Long operatorId) {
        LocalDateTime now = LocalDateTime.now();
        ModelConfig existing = mapper.selectOne(new LambdaQueryWrapper<ModelConfig>()
                .eq(ModelConfig::getProviderKey, cfg.getProviderKey()));

        // 前端回传的是掩码（列表里只有掩码），掩码原样带回意味着「不修改密钥」。
        String submitted = cfg.getApiKey();
        if (isMaskedValue(submitted)) {
            cfg.setApiKey(existing == null ? null : existing.getApiKey());
        } else {
            cfg.setApiKey(keyCodec.encrypt(submitted));
        }
        // 未填的参数补默认值：库里不留 NULL，两端读到的结构才一致
        applyParamDefaults(cfg, existing);
        // 能力标注与适用性：新建按模型名推断，编辑时保留库里已有的（管理员可能手工改过）
        applyCapabilityDefaults(cfg, existing);
        // 校验结果是服务端的实测事实，不能让管理端回传的旧对象覆盖（也不该因改参数而丢失）。
        if (existing != null) {
            cfg.setLastCheckOk(existing.getLastCheckOk());
            cfg.setLastCheckAt(existing.getLastCheckAt());
            cfg.setLastCheckLatencyMs(existing.getLastCheckLatencyMs());
            cfg.setLastCheckMessage(existing.getLastCheckMessage());
        }

        // 写库前先快照：这是「一键回滚到上一版」的数据来源，也是审计痕迹
        snapshot("SAVE", operatorId);

        if (existing == null) {
            cfg.setCreatedAt(now);
            cfg.setCreatedBy(operatorId);
            if (cfg.getSort() == null) {
                cfg.setSort(100);
            }
            if (isBlank(cfg.getProviderType())) {
                ModelPreset preset = presetOf(cfg.getProviderKey());
                cfg.setProviderType(preset != null ? preset.type() : "custom");
            }
            mapper.insert(cfg);
        } else {
            cfg.setId(existing.getId());
            cfg.setUpdatedAt(now);
            cfg.setCreatedAt(existing.getCreatedAt());
            cfg.setCreatedBy(existing.getCreatedBy());
            if (isBlank(cfg.getProviderType())) {
                cfg.setProviderType(isBlank(existing.getProviderType()) ? "custom" : existing.getProviderType());
            }
            mapper.updateById(cfg);
        }
        if (Boolean.TRUE.equals(cfg.getIsDefault())) {
            clearOthers(cfg.getProviderKey());
        }
        boolean synced = push();
        return toView(cfg, synced ? ModelConfigView.SYNCED : ModelConfigView.PENDING);
    }

    /**
     * 参数默认值（两端同口径，见 docs/72 §2）：
     * 温度 0.30 / 上下文 0 / 输出上限 0（不下发）/ 惩罚 0 / 超时 120s / 重试 3 / 流式开。
     *
     * <p>为什么在服务端补而不是只靠 SQL 默认值：前端提交的是整个对象，
     * 显式传 null 会盖掉列默认值；且编辑老行时希望「没填就是默认」而非「保留旧值」，
     * 因为表单里这些输入框始终有值。</p>
     */
    private void applyParamDefaults(ModelConfig cfg, ModelConfig existing) {
        if (cfg.getTemperature() == null) {
            cfg.setTemperature(existing != null && existing.getTemperature() != null
                    ? existing.getTemperature() : new BigDecimal("0.30"));
        }
        if (cfg.getMaxContext() == null) {
            cfg.setMaxContext(existing != null && existing.getMaxContext() != null ? existing.getMaxContext() : 0);
        }
        if (cfg.getMaxTokens() == null) {
            cfg.setMaxTokens(0);
        }
        if (cfg.getPresencePenalty() == null) {
            cfg.setPresencePenalty(BigDecimal.ZERO);
        }
        if (cfg.getFrequencyPenalty() == null) {
            cfg.setFrequencyPenalty(BigDecimal.ZERO);
        }
        if (cfg.getTimeoutSeconds() == null) {
            cfg.setTimeoutSeconds(120);
        }
        if (cfg.getRetryAttempts() == null) {
            cfg.setRetryAttempts(3);
        }
        if (cfg.getStreamEnabled() == null) {
            cfg.setStreamEnabled(true);
        }
        if (cfg.getTopP() != null && cfg.getTopP().compareTo(BigDecimal.ZERO) == 0) {
            // 0 与「不填」同义：不下发 top_p，避免网关把 top_p=0 当非法参数
            cfg.setTopP(null);
        }
    }

    /**
     * 能力标注与适用性补齐（V121）。
     *
     * <p><b>编辑时保留旧值</b>：管理员手工改过的标注不能被模型名推断覆盖 —— 推断只是
     * 「大概率对」的默认值（例如自建网关的模型名可能完全不含 vl/reasoner 字样）。
     * <b>新建时按模型名推断</b>：让「一键拉取」回来的模型一落地就带标注。</p>
     *
     * <p>systemFit 非法值一律回落 SUPPORTED，避免脏值把一个能用的模型标成不可用。</p>
     */
    private void applyCapabilityDefaults(ModelConfig cfg, ModelConfig existing) {
        ModelCapability.Inferred inferred = ModelCapability.infer(
                cfg.getModelName(), cfg.getProviderKey(), cfg.getBaseUrl());

        if (cfg.getCapMultimodal() == null) {
            cfg.setCapMultimodal(existing != null && existing.getCapMultimodal() != null
                    ? existing.getCapMultimodal() : inferred.multimodal());
        }
        if (cfg.getCapReasoning() == null) {
            cfg.setCapReasoning(existing != null && existing.getCapReasoning() != null
                    ? existing.getCapReasoning() : inferred.reasoning());
        }
        if (cfg.getCapImageGen() == null) {
            cfg.setCapImageGen(existing != null && existing.getCapImageGen() != null
                    ? existing.getCapImageGen() : inferred.imageGen());
        }
        if (cfg.getCapToolCall() == null) {
            cfg.setCapToolCall(existing != null && existing.getCapToolCall() != null
                    ? existing.getCapToolCall() : inferred.toolCall());
        }
        if (isBlank(cfg.getSystemFit()) || !ModelCapability.FIT_VALUES.contains(cfg.getSystemFit())) {
            cfg.setSystemFit(existing != null && !isBlank(existing.getSystemFit())
                    && ModelCapability.FIT_VALUES.contains(existing.getSystemFit())
                    ? existing.getSystemFit() : inferred.systemFit());
        }
        if (cfg.getFitNote() == null) {
            // 空串与 null 同义：管理员主动清空说明时不要被推断值填回来
            cfg.setFitNote(existing != null ? existing.getFitNote() : inferred.fitNote());
        }
        cfg.setFitNote(clip(cfg.getFitNote(), 255));
    }

    /**
     * 掩码判定：列表只返回掩码，管理员打开编辑再保存时如果没动密钥，回传的就是掩码，
     * 此时必须保持库里的密文不变，否则会把真实密钥覆盖成 "****"。
     */
    private static boolean isMaskedValue(String v) {
        return v != null && v.contains("****");
    }

    /**
     * 删除模型。
     *
     * <p>返回「是否已同步到 agent」：以前 push() 的结果被丢弃，agent 离线时管理员看到
     * 「删除成功」，但 agent 内存里那条 provider 还在（用户端带着旧 model_ref 仍能调）。
     * 现在把结果回执给前端；即便同步失败，Java 侧的模型闸门（RunService#requirePlatformModelUsable）
     * 也会按库拦住调用，所以「删了就调不了」这件事不再依赖 agent 同步成功。</p>
     */
    public boolean delete(String providerKey) {
        snapshot("DELETE", null);
        mapper.delete(new LambdaQueryWrapper<ModelConfig>().eq(ModelConfig::getProviderKey, providerKey));
        return push();
    }

    public void setDefault(String providerKey) {
        ModelConfig target = mapper.selectOne(new LambdaQueryWrapper<ModelConfig>()
                .eq(ModelConfig::getProviderKey, providerKey));
        if (target == null) {
            throw BizException.notFound("模型不存在：" + providerKey);
        }
        snapshot("DEFAULT", null);
        clearOthers(providerKey);
        ModelConfig patch = new ModelConfig();
        patch.setId(target.getId());
        patch.setIsDefault(true);
        patch.setUpdatedAt(LocalDateTime.now());
        mapper.updateById(patch);
        push();
    }

    /**
     * 启停：启用前先做连通性校验，不通过则**保持原状态**并抛出明确原因；
     * 停用不校验（避免因为供应商临时故障而无法停用）。
     */
    public CheckResult setStatus(String providerKey, boolean enabled) {
        ModelConfig cfg = require(providerKey);
        if (!enabled) {
            setEnabled(cfg, false);
            return new CheckResult(providerKey, true, "已停用（停用不做连通性校验）", 0L);
        }
        CheckResult result = check(providerKey);
        if (!result.ok()) {
            throw BizException.badRequest("启用失败，模型仍保持停用：" + result.message());
        }
        setEnabled(cfg, true);
        return new CheckResult(providerKey, true, "已启用（连通性校验通过，耗时 " + result.latencyMs() + "ms）",
                result.latencyMs());
    }

    private void setEnabled(ModelConfig cfg, boolean enabled) {
        snapshot("STATUS", null);
        ModelConfig patch = new ModelConfig();
        patch.setId(cfg.getId());
        patch.setEnabled(enabled);
        patch.setUpdatedAt(LocalDateTime.now());
        mapper.updateById(patch);
        cfg.setEnabled(enabled);
        push();
    }

    // ---------- 连通性校验 ----------

    /**
     * 连通性校验：**委托 agent 执行**（POST /internal/v1/models/check）。
     *
     * 为什么不在这里直接打供应商：服务端容器通常没有供应商 Key（Key 配在 agent 侧），
     * 由本进程直接探测会把「本进程没配 Key」误报成「模型连不通」。
     * 校验前先 push 一次，确保 agent 用的是最新配置（含刚填写的 Key）。
     */
    public CheckResult check(String providerKey) {
        ModelConfig cfg = require(providerKey);
        CheckResult result;
        if (isInternal(cfg)) {
            result = new CheckResult(providerKey, true, "回声模型为本地兜底实现，无需联网校验", 0L);
        } else {
            push();
            long start = System.currentTimeMillis();
            try {
                String body = "{\"key\":" + quote(providerKey) + "}";
                HttpRequest request = HttpRequest.newBuilder()
                        .uri(URI.create(agentBaseUrl + "/internal/v1/models/check"))
                        .header("Authorization", serviceAuthHeader())
                        .header("Content-Type", "application/json")
                        .timeout(CHECK_TIMEOUT)
                        .POST(HttpRequest.BodyPublishers.ofString(body))
                        .build();
                HttpResponse<String> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
                long cost = System.currentTimeMillis() - start;
                if (resp.statusCode() != 200) {
                    result = new CheckResult(providerKey, false,
                            "连通性校验失败：agent 返回 HTTP " + resp.statusCode(), cost);
                } else {
                    JsonNode data = objectMapper.readTree(resp.body());
                    boolean ok = data.path("ok").asBoolean(false);
                    long latency = data.path("latency_ms").asLong(cost);
                    String message = data.path("message").asText("");
                    result = new CheckResult(providerKey, ok, message, latency);
                }
            } catch (Exception e) {
                result = new CheckResult(providerKey, false,
                        "连通性校验未执行：agent 不可达（" + agentBaseUrl + "）——" + nullToEmpty(e.getMessage()),
                        System.currentTimeMillis() - start);
            }
        }
        persistCheck(cfg, result);
        return result;
    }

    /**
     * 一键拉取厂商模型列表：和 check 一样委托 agent，因为密钥只在 agent 侧可用。
     * 入参是弹窗里尚未落库的地址/密钥，不写任何配置、不落审计；只回模型 ID 与用户可读提示。
     */
    public DiscoverResult discoverModels(String providerType, String baseUrl, String apiKey, String apiKeyEnv) {
        String base = nullToEmpty(baseUrl).trim();
        if (!base.startsWith("http://") && !base.startsWith("https://")) {
            return new DiscoverResult(false, List.of(), "仅支持 http/https 接入地址");
        }
        String body = "{" +
                "\"providerType\":" + quote(nullToEmpty(providerType)) +
                ",\"providerKey\":" + quote(nullToEmpty(providerType)) +
                ",\"baseUrl\":" + quote(base) +
                ",\"apiKey\":" + quote(nullToEmpty(apiKey)) +
                ",\"apiKeyEnv\":" + quote(nullToEmpty(apiKeyEnv)) + "}";
        long start = System.currentTimeMillis();
        try {
            HttpRequest request = HttpRequest.newBuilder()
                    .uri(URI.create(agentBaseUrl + "/internal/v1/models/discover"))
                    .header("Authorization", serviceAuthHeader())
                    .header("Content-Type", "application/json")
                    .timeout(DISCOVER_TIMEOUT)
                    .POST(HttpRequest.BodyPublishers.ofString(body))
                    .build();
            HttpResponse<String> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            long cost = System.currentTimeMillis() - start;
            if (resp.statusCode() != 200) {
                return new DiscoverResult(false, List.of(),
                        "拉取失败：agent 返回 HTTP " + resp.statusCode() + "（" + cost + "ms）");
            }
            JsonNode data = objectMapper.readTree(resp.body());
            List<String> models = new ArrayList<>();
            data.path("models").forEach(n -> {
                String id = n.asText("").trim();
                if (!id.isEmpty() && !models.contains(id)) models.add(id);
            });
            // V121：拉回来的模型要带能力标注与本系统适用性，否则用户只看到一串裸模型名，
            // 配了图片生成 / 向量模型进对话链路只会得到「生成中断」。
            List<DiscoveredModel> details = models.stream()
                    .map(id -> DiscoveredModel.of(id, providerType, base))
                    .toList();
            return new DiscoverResult(data.path("ok").asBoolean(false), models,
                    data.path("message").asText(""), cost, details);
        } catch (java.net.http.HttpTimeoutException e) {
            log.warn("model discover timeout: base={} agent={}", base, agentBaseUrl);
            return new DiscoverResult(false, List.of(),
                    "拉取超时：agent 在 45 秒内未返回模型列表，请稍后重试；也可直接在下方手填模型名",
                    System.currentTimeMillis() - start);
        } catch (java.net.ConnectException e) {
            log.warn("model discover agent unreachable: base={} agent={}", base, agentBaseUrl);
            return new DiscoverResult(false, List.of(),
                    "拉取失败：agent 服务不可达（" + agentBaseUrl + "），请确认后端 agent 已启动",
                    System.currentTimeMillis() - start);
        } catch (Exception e) {
            log.warn("model discover failed: base={} exc={}", base, e.getMessage());
            return new DiscoverResult(false, List.of(),
                    "拉取失败：请求 agent 时出错（" + nullToEmpty(e.getMessage())
                            + "），可直接在下方手填模型名",
                    System.currentTimeMillis() - start);
        }
    }

    /** 按模型名推断能力与适用性（V121）；前端输入模型名后调用，规则只在服务端一份。 */
    public DiscoveredModel inferCapabilities(String modelName, String providerKey, String baseUrl) {
        return DiscoveredModel.of(modelName, providerKey, baseUrl);
    }

    /**
     * 厂商模型拉取结果：ok=false 时 message 是可直接展示给用户的失败原因。
     *
     * <p>{@code models} 保留为纯字符串列表（老前端只认这个）；{@code details} 是 V121 新增的
     * 带能力标注的结构，前端下拉据此在模型名后面显示「深度思考 / 多模态 / 图片生成 / 不适用」。</p>
     */
    public record DiscoverResult(boolean ok, List<String> models, String message, long latencyMs,
                                 List<DiscoveredModel> details) {
        public DiscoverResult(boolean ok, List<String> models, String message) {
            this(ok, models, message, 0L, List.of());
        }

        public DiscoverResult(boolean ok, List<String> models, String message, long latencyMs) {
            this(ok, models, message, latencyMs, List.of());
        }
    }

    /**
     * 拉取到的单个模型 + 能力标注 + 本系统适用性（V121）。
     *
     * <p>{@code tags} 是可直接展示的中文标签（如「深度思考」「多模态」「图片生成」）；
     * {@code fitLabel} 是适用性中文（「适用于本系统」「部分可用」「不适用于本系统」）。</p>
     */
    public record DiscoveredModel(
            String modelName,
            boolean capMultimodal,
            boolean capReasoning,
            boolean capImageGen,
            boolean capToolCall,
            String systemFit,
            String fitNote,
            List<String> tags,
            String fitLabel
    ) {
        public static DiscoveredModel of(String modelName, String providerType, String baseUrl) {
            ModelCapability.Inferred c = ModelCapability.infer(modelName, providerType, baseUrl);
            return new DiscoveredModel(modelName, c.multimodal(), c.reasoning(), c.imageGen(),
                    c.toolCall(), c.systemFit(), c.fitNote(), tagsOf(c), fitLabelOf(c.systemFit()));
        }

        /** 能力标签：只标「具备」的能力；纯文本对话模型返回空列表（前端就不显示标签）。 */
        public static List<String> tagsOf(ModelCapability.Inferred c) {
            List<String> tags = new ArrayList<>();
            if (c.multimodal()) {
                tags.add("多模态");
            }
            if (c.reasoning()) {
                tags.add("深度思考");
            }
            if (c.imageGen()) {
                tags.add("图片生成");
            }
            if (!c.toolCall()) {
                // 反向标注：不支持工具调用意味着本系统的联网检索 / 连接器 / 表单闸都用不了
                tags.add("无工具调用");
            }
            return List.copyOf(tags);
        }

        public static String fitLabelOf(String systemFit) {
            if (ModelCapability.FIT_UNSUPPORTED.equals(systemFit)) {
                return "不适用于本系统";
            }
            if (ModelCapability.FIT_PARTIAL.equals(systemFit)) {
                return "部分可用";
            }
            return "适用于本系统";
        }
    }

    /**
     * V117：把校验结果落到 model_config，作为用户端「已校验模型置顶」的唯一依据。
     * 只更新校验列，不动密钥/参数/启停状态；快照不记校验（高频操作，避免污染配置历史）。
     */
    private void persistCheck(ModelConfig cfg, CheckResult result) {
        LocalDateTime now = LocalDateTime.now();
        ModelConfig patch = new ModelConfig();
        patch.setId(cfg.getId());
        patch.setLastCheckOk(result.ok());
        patch.setLastCheckAt(now);
        patch.setLastCheckLatencyMs(result.latencyMs());
        patch.setLastCheckMessage(clip(result.message(), 512));
        patch.setUpdatedAt(now);
        mapper.updateById(patch);

        cfg.setLastCheckOk(result.ok());
        cfg.setLastCheckAt(now);
        cfg.setLastCheckLatencyMs(result.latencyMs());
        cfg.setLastCheckMessage(patch.getLastCheckMessage());
    }

    private static String clip(String s, int max) {
        if (s == null) {
            return null;
        }
        return s.length() <= max ? s : s.substring(0, max);
    }

    private static boolean isInternal(ModelConfig cfg) {
        String base = cfg.getBaseUrl() == null ? "" : cfg.getBaseUrl();
        return "echo".equals(cfg.getProviderKey()) || base.startsWith("internal://");
    }

    // ---------- 推送 agent ----------

    private void clearOthers(String keepKey) {
        mapper.update(null, new LambdaUpdateWrapper<ModelConfig>()
                .ne(ModelConfig::getProviderKey, keepKey)
                .set(ModelConfig::getIsDefault, false));
    }

    private ModelConfig require(String providerKey) {
        ModelConfig cfg = mapper.selectOne(new LambdaQueryWrapper<ModelConfig>()
                .eq(ModelConfig::getProviderKey, providerKey));
        if (cfg == null) {
            throw BizException.notFound("模型不存在：" + providerKey);
        }
        return cfg;
    }

    /**
     * 把当前配置全量推给 agent 热加载。
     *
     * <p>返回「是否真的同步成功」：以前失败只打 WARN，前端看到保存成功却不知道
     * agent 还在用旧配置（docs/72 §4 一致性）。现在保存在库 + 推送两条腿分开记账，
     * 未同步成功的记录在列表里显示 PENDING，可再次保存或调 /sync 补推。
     */
    /**
     * 按需补推（agent 重启自愈）。
     *
     * <p>2026-11-28 现场：agent 重启后内存注册表退回内置 echo + .env，管理端库里
     * 「已校验」的 deepseek-reasoner 仍在，但请求里点名它会被判成 unknown model_ref
     * 回落默认模型 ⇒ 思考模式永远等不到 think.delta。原来只能靠人去管理端点「补推」，
     * 用户不会知道要这么做。这里由定时任务兜底。</p>
     *
     * <p><b>2026-12-05 修正判据</b>：原来只比「agent 有没有这个 provider_key」，所以
     * <b>模型名 / 接入地址被改掉时一次都不会推</b>（key 集合没变）—— 库里把
     * {@code deepseek-v4.1-flash} 改成上游支持的 {@code deepseek-v4-pro} 后，agent 仍按
     * 旧模型名请求 ⇒ 恒 400，界面报「模型服务本次没有返回结果」。现在逐条比对
     * model / base_url / enabled / stream_enabled，任一不一致即补推。</p>
     *
     * <p>API Key 无法比对（agent 只回「是否已配置」），但改密钥走的是管理端保存路径，
     * 保存时本来就会立刻推一次，不依赖这个兜底。</p>
     */
    public boolean ensureAgentSynced() {
        Map<String, JsonNode> agent = agentProviderStates();
        List<String> drifts = new java.util.ArrayList<>();
        for (ModelConfig c : list()) {
            // 与旧判据同口径：只管「已启用 + 库里有 Key」的模型，没 Key 的推过去也没用。
            if (!Boolean.TRUE.equals(c.getEnabled())
                    || c.getApiKey() == null || c.getApiKey().isBlank()) {
                continue;
            }
            String key = c.getProviderKey() == null ? ""
                    : c.getProviderKey().toLowerCase(java.util.Locale.ROOT);
            JsonNode node = agent.get(key);
            if (node == null) {
                drifts.add(c.getProviderKey() + "（agent 未注册）");
                continue;
            }
            if (!sameValue(c.getModelName(), node.path("model").asText(""))) {
                drifts.add(c.getProviderKey() + " model 库=" + c.getModelName()
                        + " agent=" + node.path("model").asText(""));
            }
            if (!sameValue(c.getBaseUrl(), node.path("base_url").asText(""))) {
                drifts.add(c.getProviderKey() + " baseUrl 库=" + c.getBaseUrl()
                        + " agent=" + node.path("base_url").asText(""));
            }
            boolean agentEnabled = node.path("enabled").asBoolean(true);
            if (agentEnabled != Boolean.TRUE.equals(c.getEnabled())) {
                drifts.add(c.getProviderKey() + " enabled 库=" + c.getEnabled()
                        + " agent=" + agentEnabled);
            }
            boolean libStream = c.getStreamEnabled() == null || c.getStreamEnabled();
            if (node.path("stream_enabled").asBoolean(true) != libStream) {
                drifts.add(c.getProviderKey() + " streamEnabled 库=" + libStream
                        + " agent=" + node.path("stream_enabled").asBoolean(true));
            }
        }
        if (drifts.isEmpty()) {
            return false;  // 没变化，不打扰
        }
        log.warn("agent 模型注册表与库不一致（{} 条），自动补推：{}", drifts.size(), drifts);
        return push();
    }

    /**
     * 构造下发给 agent 的全量模型配置（含明文 Key，仅在内网服务间链路上出现）。
     *
     * 为什么要单独抽出来：agent 重启后**不会主动来要**配置，只能等 Java 推。
     * 2026-12-05 真机实测：agent 22:27:11 启动，Java 22:27:34 才推 —— 这 23 秒窗口里
     * 的所有请求都跑在 agent/.env 的默认值上（DEEPSEEK_MODEL=deepseek-chat），
     * 于是「深度思考」拿不到 reasoning_content、管理端配的模型名不生效。
     * 现在 agent 启动时会主动拉一次（GET /internal/models/agent-payload），走的就是这个方法。
     *
     * @return null 表示本次不可下发（有 Key 解密失败）—— 调用方必须**整次作废**，
     *         因为 agent 侧 apply 是全量替换，少给一条等于让 agent 删掉它。
     */
    public Map<String, Object> agentPayload() {
        List<ModelConfig> all = list();
        // ⚠ 解密失败的行**不能只是跳过**（2026-12-05 审查发现）：agent 的 apply 是
        // **全量替换**，跳过的行在 agent 眼里等于「这条没了」⇒ agent 会把它当删除处理，
        // 连带清掉内存里可能仍可用的旧 Key。注释里写的「跳过则 agent 保留现状」与
        // 实际行为相反 —— 管理员改一个模型的 Key，会让另一个密钥解不开的模型从 agent 消失。
        //
        // 这里改为**整次推送作废**：宁可这次不同步（列表显示 PENDING、可用 /sync 重试），
        // 也不能静默删掉 agent 里的模型。管理员重填 Key 后再推即自愈。
        List<String> undecryptable = new java.util.ArrayList<>();
        List<Map<String, Object>> models = all.stream().map(m -> {
            String plainKey;
            try {
                plainKey = keyCodec.decrypt(m.getApiKey());
            } catch (IllegalStateException e) {
                undecryptable.add(m.getProviderKey() + "（" + e.getMessage() + "）");
                return null;
            }
            if (plainKey == null || plainKey.isBlank()) {
                plainKey = readEnvKey(m.getApiKeyEnv());
            }
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("key", m.getProviderKey());
            o.put("providerType", m.getProviderType());
            o.put("baseUrl", m.getBaseUrl());
            o.put("model", m.getModelName());
            o.put("apiKeyEnv", m.getApiKeyEnv());
            // 明文仅在内网推送链路上出现（127.0.0.1:8000），不落盘、不回前端
            o.put("apiKey", plainKey);
            o.put("temperature", m.getTemperature() == null ? null : m.getTemperature().doubleValue());
            o.put("maxContext", m.getMaxContext() == null ? 0 : m.getMaxContext());
            o.put("topP", m.getTopP() == null ? null : m.getTopP().doubleValue());
            o.put("maxTokens", m.getMaxTokens() == null ? 0 : m.getMaxTokens());
            o.put("presencePenalty", m.getPresencePenalty() == null ? 0 : m.getPresencePenalty().doubleValue());
            o.put("frequencyPenalty", m.getFrequencyPenalty() == null ? 0 : m.getFrequencyPenalty().doubleValue());
            o.put("timeoutSeconds", m.getTimeoutSeconds() == null ? 120 : m.getTimeoutSeconds());
            o.put("retryAttempts", m.getRetryAttempts() == null ? 3 : m.getRetryAttempts());
            o.put("streamEnabled", m.getStreamEnabled() == null || m.getStreamEnabled());
            o.put("enabled", Boolean.TRUE.equals(m.getEnabled()));
            o.put("isDefault", Boolean.TRUE.equals(m.getIsDefault()));
            // ★ 2026-12-09：把「连通性校验通过」与排序下发下去，agent 才能在某个模型
            //   真的不可用（余额耗尽/鉴权失效/下线）时**自动切到已校验的其他模型**，
            //   而不是只能回落到默认那一个 —— 默认那个也可能一起挂。
            //   不传的话 agent 只有 enabled 可用，而 enabled 只代表「管理员没停用」，
            //   不代表「现在打得通」。
            o.put("verified", Boolean.TRUE.equals(m.getLastCheckOk()));
            o.put("sort", m.getSort() == null ? 0 : m.getSort());
            return o;
        }).filter(java.util.Objects::nonNull).toList();
        if (!undecryptable.isEmpty()) {
            log.error("模型配置本次不下发：{} 个模型的 API Key 解密失败（密钥被更换或密文损坏），"
                            + "下发会导致 agent 侧删除这些模型。管理员重填 Key 后再保存/补推即恢复：{}",
                    undecryptable.size(), undecryptable);
            return null;
        }
        return Map.of("models", models, "default", defaultKey());
    }

    public boolean push() {
        try {
            Map<String, Object> payload = agentPayload();
            if (payload == null) {
                return false;
            }
            List<Map<String, Object>> models = (List<Map<String, Object>>) payload.get("models");
            String body = objectMapper.writeValueAsString(payload);
            HttpRequest request = HttpRequest.newBuilder()
                    .uri(URI.create(agentBaseUrl + "/internal/v1/models/apply"))
                    .header("Authorization", serviceAuthHeader())
                    .header("Content-Type", "application/json")
                    .timeout(Duration.ofSeconds(5))
                    .POST(HttpRequest.BodyPublishers.ofString(body))
                    .build();
            HttpResponse<String> resp = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
            boolean ok = resp.statusCode() == 200;
            if (ok) {
                // agent 会逐条校验：被拒的条目意味着「它仍在用旧值」，不能报成同步成功
                JsonNode rejected = objectMapper.readTree(resp.body()).path("rejected");
                if (rejected.isArray() && !rejected.isEmpty()) {
                    log.warn("agent 拒绝了 {} 条模型配置：{}", rejected.size(), rejected);
                    return false;
                }
            }
            log.info("model config pushed to agent: {} entries, agent status={}", models.size(), resp.statusCode());
            return ok;
        } catch (Exception e) {
            log.warn("push model config to agent failed (agent offline?): {}", e.getMessage());
            return false;
        }
    }

    // ---------- 快照 / 历史 / 回滚 ----------

    /** 写一份当前全量快照（写操作前调用）。快照失败不影响主流程，但会留下告警。 */
    private void snapshot(String reason, Long operatorId) {
        try {
            List<ModelConfig> all = mapper.selectList(null);
            ModelConfigSnapshot snap = new ModelConfigSnapshot();
            snap.setReason(reason);
            snap.setTotal(all.size());
            snap.setSnapshotJson(objectMapper.writeValueAsString(all));
            snap.setOperatorId(operatorId);
            snap.setCreatedAt(LocalDateTime.now());
            snapshotMapper.insert(snap);
            pruneSnapshots();
        } catch (Exception e) {
            log.warn("模型配置快照写入失败（不影响保存）：{}", e.getMessage());
        }
    }

    private void pruneSnapshots() {
        Long total = snapshotMapper.selectCount(null);
        if (total == null || total <= SNAPSHOT_KEEP) {
            return;
        }
        List<ModelConfigSnapshot> old = snapshotMapper.selectList(
                new LambdaQueryWrapper<ModelConfigSnapshot>()
                        .orderByAsc(ModelConfigSnapshot::getId)
                        .last("limit " + (int) (total - SNAPSHOT_KEEP)));
        for (ModelConfigSnapshot s : old) {
            snapshotMapper.deleteById(s.getId());
        }
    }

    /** 配置历史（列表只回元信息，不回快照正文）。 */
    public List<Map<String, Object>> history() {
        return snapshotMapper.selectList(new LambdaQueryWrapper<ModelConfigSnapshot>()
                        .orderByDesc(ModelConfigSnapshot::getId)
                        .last("limit 20"))
                .stream().map(s -> {
                    Map<String, Object> o = new LinkedHashMap<>();
                    o.put("id", s.getId());
                    o.put("reason", s.getReason());
                    o.put("total", s.getTotal());
                    o.put("operatorId", s.getOperatorId());
                    o.put("createdAt", s.getCreatedAt());
                    return o;
                }).toList();
    }

    /**
     * 回滚到指定快照：先给「当前状态」也留一份快照（回滚本身可撤销），
     * 再用快照内容整体替换 model_config，事务提交后才推送 agent 热更新。
     *
     * <p>M6（full-audit-2026-12-07）：旧实现在事务内 push —— apply 成功但事务随后提交失败时，
     * agent 已切到回滚后配置、DB 仍停在回滚前，制造库-内存漂移。现在 DB 变更用
     * {@link TransactionTemplate} 包住且完整提交后才推送；任一步失败整体回滚，
     * 库里不会停在半新半旧的状态。推送失败不回滚数据库（配置已是运营要的那份），
     * 返回 synced=false 让前端提示补推。
     */
    public Map<String, Object> rollback(Long snapshotId, Long operatorId) {
        // 事务完整提交之后才推送；push 失败不再回滚数据库，只回 synced=false 让前端提示补推。
        int restored = rollbackTx.execute(status -> rollbackInTransaction(snapshotId, operatorId));
        boolean synced = push();
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("snapshotId", snapshotId);
        out.put("restored", restored);
        out.put("synced", synced);
        out.put("total", list().size());
        log.info("model config rolled back to snapshot {} ({} rows, synced={})", snapshotId, restored, synced);
        return out;
    }

    /** 仅做数据库回滚（由外层 TransactionTemplate 提供事务边界），推送在 commit 之后。 */
    private int rollbackInTransaction(Long snapshotId, Long operatorId) {
        ModelConfigSnapshot snap = snapshotMapper.selectById(snapshotId);
        if (snap == null) {
            throw BizException.notFound("快照不存在：" + snapshotId);
        }
        List<ModelConfig> rows;
        try {
            rows = objectMapper.readValue(snap.getSnapshotJson(),
                    new com.fasterxml.jackson.core.type.TypeReference<List<ModelConfig>>() { });
        } catch (Exception e) {
            throw BizException.badRequest("快照内容无法解析：" + e.getMessage());
        }
        snapshot("ROLLBACK", operatorId);
        mapper.delete(new LambdaQueryWrapper<ModelConfig>());
        for (ModelConfig row : rows) {
            row.setId(null);   // 重新分配主键，避免与当前行 id 冲突
            mapper.insert(row);
        }
        return rows.size();
    }

    private static String quote(String s) {
        return "\"" + String.valueOf(s).replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    private static String nullToEmpty(String s) {
        return s == null ? "" : s;
    }

    private static boolean isBlank(String s) {
        return s == null || s.isBlank();
    }

    /** 连通性校验结果：ok=false 时 message 是给用户看的明确原因。 */
    public record CheckResult(String providerKey, boolean ok, String message, long latencyMs) {
    }

    /**
     * 新增模型的类型预设：选中后自动带出接入地址/模型名/密钥环境变量名。
     *
     * <p>{@code models} 是该供应商的常用模型名候选（2026-11-04）：厂家发布新模型时，
     * 运营只需在下拉里换成新名字即可调用，不用改代码、不用重启。
     */
    public record ModelPreset(String type, String label, String baseUrl, String defaultModel,
                              String apiKeyEnv, BigDecimal temperature, Integer maxContext,
                              List<String> models) {
    }

    /** 密钥保护强度提示：未配置专用加密键时前端给出告警。 */
    public boolean isKeyEncryptionWeak() {
        return keyCodec.isUsingFallback();
    }

    /** 供校验前预览：把预设按 type 索引，供控制器回填缺省值。 */
    public ModelPreset presetOf(String type) {
        String t = type == null ? "" : type.toLowerCase(Locale.ROOT);
        return PRESETS.stream().filter(p -> p.type().equals(t)).findFirst().orElse(null);
    }
}
