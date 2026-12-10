package cn.aios.resource.controller;

import cn.aios.common.resp.ApiResponse;
import cn.aios.security.AuthUserContext;
import lombok.RequiredArgsConstructor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 平台模型目录（2026-11-04）：给用户端「顶部模型选择」列出**后台已启用的模型**。
 *
 * <p>为什么需要单独一个接口：用户端此前只能选自己注册的账号，看不到平台侧配了哪些模型；
 * 而 {@code /api/v1/admin/models} 是管理员专属，不可能让普通用户去读。
 * 这里只回「可展示字段」（不包含 base_url、密钥、环境变量名），
 * 选中后前端把 key 当 {@code model_ref} 随对话下发即可。</p>
 */
@RestController
@RequestMapping("/api/v1/model-catalog")
@RequiredArgsConstructor
public class ModelCatalogController {

    private final JdbcTemplate jdbc;

    @GetMapping
    public ApiResponse<Map<String, Object>> catalog() {
        AuthUserContext.require();
        List<Map<String, Object>> models = jdbc.query(
                "SELECT provider_key, name, model_name, provider_type, is_default, "
                        + "last_check_ok, last_check_at, last_check_latency_ms, "
                        + "cap_reasoning, cap_tool_call, system_fit "
                        + "FROM model_config WHERE enabled = 1 "
                        + "ORDER BY CASE WHEN last_check_ok = 1 THEN 0 ELSE 1 END, "
                        + "is_default DESC, sort ASC, id ASC",
                (rs, i) -> {
                    Map<String, Object> o = new LinkedHashMap<>();
                    o.put("key", rs.getString("provider_key"));
                    o.put("name", rs.getString("name"));
                    o.put("model", rs.getString("model_name"));
                    o.put("providerType", rs.getString("provider_type"));
                    o.put("isDefault", rs.getBoolean("is_default"));

                    // V121 能力列（2026-12-11 用户要求）：用户端据此判断「当前模型能不能开思考」。
                    // 口径与用户自建账号（ModelCredentialService.myAccounts）完全一致 ——
                    // 平台模型读管理员可人工改的 cap_reasoning，自建账号按模型名推断，
                    // 两边都只在「用户显式选了模型」时用于禁用思考开关。
                    o.put("reasoning", rs.getInt("cap_reasoning") == 1);
                    o.put("toolCall", rs.getInt("cap_tool_call") == 1);
                    o.put("systemFit", rs.getString("system_fit"));

                    // V117：NULL = 从未校验，不能当成 false；用户端据此只给真通过的模型贴「已校验」。
                    Object raw = rs.getObject("last_check_ok");
                    Boolean lastCheckOk = raw == null ? null
                            : (raw instanceof Boolean ? (Boolean) raw : ((Number) raw).intValue() == 1);
                    o.put("lastCheckOk", lastCheckOk);
                    o.put("verified", Boolean.TRUE.equals(lastCheckOk));
                    o.put("checkLabel", lastCheckOk == null ? "未校验"
                            : (lastCheckOk ? "已校验" : "校验未通过"));
                    java.sql.Timestamp checkedAt = rs.getTimestamp("last_check_at");
                    o.put("lastCheckAt", checkedAt == null ? null : checkedAt.toLocalDateTime().toString());
                    long latency = rs.getLong("last_check_latency_ms");
                    o.put("lastCheckLatencyMs", rs.wasNull() ? null : latency);
                    return o;
                });
        String defaultKey = "";
        for (Map<String, Object> m : new ArrayList<>(models)) {
            if (Boolean.TRUE.equals(m.get("isDefault"))) {
                defaultKey = String.valueOf(m.get("key"));
                break;
            }
        }
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("models", models);
        data.put("default", defaultKey);
        return ApiResponse.ok(data);
    }
}
