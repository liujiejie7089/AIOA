package cn.aios.admin.controller;

import cn.aios.admin.entity.ModelConfig;
import cn.aios.admin.service.ModelConfigService;
import cn.aios.admin.service.ModelConfigView;
import cn.aios.common.support.ModelCapability;
import cn.aios.common.exception.BizException;
import cn.aios.common.resp.ApiResponse;
import cn.aios.security.AuthUser;
import cn.aios.security.AuthUserContext;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.math.BigDecimal;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 模型管理（管理端）：新增 / 编辑 / 删除 / 启停 / 连通性校验 / 默认模型。
 * 变更即时生效：保存后推送 agent 热加载，无需重启服务。
 *
 * <p>密钥口径：列表与详情**只返回掩码**。明文只存在于「保存时的请求体」与「推送 agent 的内网链路」。
 */
@RestController
@RequestMapping("/api/v1/admin/models")
public class ModelConfigController {

    private static final BigDecimal TEMP_MIN = new BigDecimal("0");
    private static final BigDecimal TEMP_MAX = new BigDecimal("2");

    private final ModelConfigService service;

    public ModelConfigController(ModelConfigService service) {
        this.service = service;
    }

    private AuthUser requireAdmin() {
        AuthUser user = AuthUserContext.require();
        if (!user.getRoles().contains("ROLE_ADMIN")) {
            throw BizException.forbidden("模型管理仅管理员可访问");
        }
        return user;
    }

    @GetMapping
    public ApiResponse<List<ModelConfigView>> list() {
        requireAdmin();
        return ApiResponse.ok(service.listViews());
    }

    /** 大模型类型预设：新增表单据此自动带出接入地址 / 模型名 / 密钥环境变量名。 */
    @GetMapping("/presets")
    public ApiResponse<Map<String, Object>> presets() {
        requireAdmin();
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("presets", service.presets());
        data.put("keyEncryptionWeak", service.isKeyEncryptionWeak());
        return ApiResponse.ok(data);
    }

    /**
     * 一键拉取厂商模型：用弹窗里现填的地址 / 密钥实时取 `/models`，不落库、不暴露上游原始响应。
     */
    @PostMapping("/discover")
    public ApiResponse<ModelConfigService.DiscoverResult> discover(@RequestBody ModelDiscoverRequest body) {
        requireAdmin();
        if (body == null || body.baseUrl() == null || body.baseUrl().isBlank()) {
            throw BizException.badRequest("API Base URL 不能为空");
        }
        return ApiResponse.ok(service.discoverModels(
                body.providerType(), body.baseUrl(), body.apiKey(), body.apiKeyEnv()));
    }

    /**
     * 按模型名推断能力与本系统适用性（V121）。
     *
     * <p>前端在用户输入 / 选完模型名后调用，避免前后端各写一套推断规则导致标注不一致。
     * 只做本地推断，不联网、不调上游。</p>
     */
    @GetMapping("/capabilities")
    public ApiResponse<ModelConfigService.DiscoveredModel> capabilities(
            @RequestParam String modelName,
            @RequestParam(required = false) String providerKey,
            @RequestParam(required = false) String baseUrl) {
        requireAdmin();
        if (modelName == null || modelName.isBlank()) {
            throw BizException.badRequest("模型名不能为空");
        }
        return ApiResponse.ok(service.inferCapabilities(modelName.trim(), providerKey, baseUrl));
    }

    @PostMapping
    public ApiResponse<ModelConfigView> create(@RequestBody ModelConfig body) {
        AuthUser user = requireAdmin();
        validate(body, true);
        if (service.exists(body.getProviderKey())) {
            throw BizException.badRequest("模型标识已存在：" + body.getProviderKey());
        }
        if (service.defaultKey().equals(body.getProviderKey()) || Boolean.TRUE.equals(body.getIsDefault())) {
            body.setIsDefault(true);
        }
        return ApiResponse.ok(service.upsert(body, user.getUserId()));
    }

    @PutMapping("/{key}")
    public ApiResponse<ModelConfigView> update(@PathVariable String key, @RequestBody ModelConfig body) {
        requireAdmin();
        body.setProviderKey(key);
        validate(body, false);
        return ApiResponse.ok(service.upsert(body, null));
    }

    /** 启停：启用前先做连通性校验，不通过则保持停用并把原因返回给前端。 */
    @PutMapping("/{key}/status")
    public ApiResponse<ModelConfigService.CheckResult> setStatus(@PathVariable String key,
                                                                 @RequestBody StatusRequest body) {
        requireAdmin();
        if (body == null || body.enabled() == null) {
            throw BizException.badRequest("enabled 不能为空");
        }
        return ApiResponse.ok(service.setStatus(key, Boolean.TRUE.equals(body.enabled())));
    }

    /** 只做连通性校验，不改状态。 */
    @PostMapping("/{key}/test")
    public ApiResponse<ModelConfigService.CheckResult> test(@PathVariable String key) {
        requireAdmin();
        return ApiResponse.ok(service.check(key));
    }

    @PutMapping("/{key}/default")
    public ApiResponse<Map<String, Object>> setDefault(@PathVariable String key) {
        requireAdmin();
        service.setDefault(key);
        return ApiResponse.ok(Map.of("providerKey", key, "isDefault", true));
    }

    @DeleteMapping("/{key}")
    public ApiResponse<Map<String, Object>> delete(@PathVariable String key) {
        requireAdmin();
        if (service.defaultKey().equals(key)) {
            throw BizException.badRequest("默认模型不可删除，请先将其他模型设为默认");
        }
        boolean synced = service.delete(key);
        // synced=false：agent 离线，内存里那条还在。但用户端调用已被 Java 侧模型闸门按库拦住，
        // 所以这里只是提示「稍后补推」，不是「删除没生效」。
        return ApiResponse.ok(Map.of("providerKey", key, "deleted", true, "synced", synced));
    }

    /** 配置历史（最近 20 次写操作的快照元信息），回滚入口用。 */
    @GetMapping("/history")
    public ApiResponse<List<Map<String, Object>>> history() {
        requireAdmin();
        return ApiResponse.ok(service.history());
    }

    /** 一键回滚到指定快照：整表替换 + 立即热更新。 */
    @PostMapping("/rollback/{snapshotId}")
    public ApiResponse<Map<String, Object>> rollback(@PathVariable Long snapshotId) {
        AuthUser user = requireAdmin();
        return ApiResponse.ok(service.rollback(snapshotId, user.getUserId()));
    }

    /** 补推：把库里当前配置重新推给 agent（agent 重启后用它恢复，不用重新保存）。 */
    @PostMapping("/sync")
    public ApiResponse<Map<String, Object>> sync() {
        requireAdmin();
        boolean ok = service.push();
        return ApiResponse.ok(Map.of("synced", ok, "total", service.list().size()));
    }

    private void validate(ModelConfig body, boolean creating) {
        if (isBlank(body.getProviderKey())) {
            throw BizException.badRequest("模型标识不能为空");
        }
        if (!body.getProviderKey().matches("[A-Za-z0-9_-]+")) {
            throw BizException.badRequest("模型标识只能包含字母、数字、下划线和连字符");
        }
        if (isBlank(body.getName())) {
            throw BizException.badRequest("模型名称不能为空");
        }
        if (isBlank(body.getBaseUrl())) {
            throw BizException.badRequest("API Base URL 不能为空");
        }
        String base = body.getBaseUrl().trim();
        if (!base.startsWith("http://") && !base.startsWith("https://") && !base.startsWith("internal://")) {
            throw BizException.badRequest("API Base URL 需以 http://、https:// 或 internal:// 开头");
        }
        body.setBaseUrl(base);
        if (isBlank(body.getModelName())) {
            throw BizException.badRequest("模型名不能为空");
        }
        body.setModelName(body.getModelName().trim());
        // API Key 与环境变量名至少有一个，否则 agent 侧无从取 Key。
        // 编辑时 key 是掩码（含 ****），同样视为「已配置」。
        if (creating && isBlank(body.getApiKey()) && isBlank(body.getApiKeyEnv())) {
            throw BizException.badRequest("请填写 API Key 或密钥环境变量名（至少一项）");
        }
        if (isBlank(body.getApiKeyEnv())) {
            // 只填了 Key：保留一个占位环境变量名，agent 侧 effective key 仍优先取库里的明文。
            body.setApiKeyEnv("API_KEY_PLACEHOLDER");
        }
        BigDecimal temp = body.getTemperature();
        if (temp != null && (temp.compareTo(TEMP_MIN) < 0 || temp.compareTo(TEMP_MAX) > 0)) {
            throw BizException.badRequest("温度需介于 0 与 2 之间");
        }
        // 以下范围与 agent 侧 PARAM_RANGES、用户端账号校验**三处同源**（docs/72 §2）
        BigDecimal topP = body.getTopP();
        if (topP != null && (topP.compareTo(BigDecimal.ZERO) < 0 || topP.compareTo(BigDecimal.ONE) > 0)) {
            throw BizException.badRequest("top_p 需介于 0 与 1 之间（0 表示不下发，沿用供应商默认）");
        }
        Integer maxTokens = body.getMaxTokens();
        if (maxTokens != null && (maxTokens < 0 || maxTokens > 65536)) {
            throw BizException.badRequest("单次输出上限需介于 0 与 65536 之间（0 表示不下发）");
        }
        BigDecimal pp = body.getPresencePenalty();
        if (pp != null && (pp.compareTo(new BigDecimal("-2")) < 0 || pp.compareTo(new BigDecimal("2")) > 0)) {
            throw BizException.badRequest("话题新颖度惩罚需介于 -2 与 2 之间");
        }
        BigDecimal fp = body.getFrequencyPenalty();
        if (fp != null && (fp.compareTo(new BigDecimal("-2")) < 0 || fp.compareTo(new BigDecimal("2")) > 0)) {
            throw BizException.badRequest("词频惩罚需介于 -2 与 2 之间");
        }
        Integer maxContext = body.getMaxContext();
        if (maxContext != null && (maxContext < 0 || maxContext > 1048576)) {
            throw BizException.badRequest("最大上下文长度需介于 0 与 1048576 之间（0 表示不限制）");
        }
        Integer timeout = body.getTimeoutSeconds();
        if (timeout != null && (timeout < 5 || timeout > 600)) {
            throw BizException.badRequest("请求超时需介于 5 与 600 秒之间");
        }
        Integer retry = body.getRetryAttempts();
        if (retry != null && (retry < 1 || retry > 5)) {
            throw BizException.badRequest("重试次数需介于 1 与 5 之间（含首次尝试）");
        }
        // V121：适用性只接受三个枚举值。非法值直接 400，而不是静默回落 ——
        // 静默回落会让管理员以为「保存成功且标成不适用」，实际库里是另一个值。
        String fit = body.getSystemFit();
        if (fit != null && !fit.isBlank() && !ModelCapability.FIT_VALUES.contains(fit)) {
            throw BizException.badRequest("本系统适用性只能是 SUPPORTED / PARTIAL / UNSUPPORTED");
        }
        if (body.getFitNote() != null && body.getFitNote().length() > 255) {
            throw BizException.badRequest("适用性说明不能超过 255 字");
        }
    }

    private static boolean isBlank(String s) {
        return s == null || s.isBlank();
    }

    /** 启停请求体。 */
    public record StatusRequest(Boolean enabled) {
    }

    /** 一键拉取请求体：弹窗里尚未保存的地址/密钥，不落库。 */
    public record ModelDiscoverRequest(String providerType, String baseUrl, String apiKey, String apiKeyEnv) {
    }
}
