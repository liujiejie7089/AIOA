package cn.aios.resource.connector.controller;

import cn.aios.common.resp.ApiResponse;
import cn.aios.resource.connector.service.ConnectorGrantService;
import cn.aios.resource.connector.service.ConnectorTenantAccessService;
import cn.aios.security.AuthUser;
import cn.aios.security.AuthUserContext;
import lombok.RequiredArgsConstructor;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import java.util.List;
import java.util.Map;

/**
 * 平台管理员「把连接器指定给租户使用」（V120 / docs/106）。
 *
 * <pre>
 *   GET    /api/v1/admin/connector-grant/connectors                  可分配连接器清单
 *   GET    /api/v1/admin/connector-grant/{code}/assignments          已分配租户
 *   PUT    /api/v1/admin/connector-grant/{code}/assignments/{tid}    分配（幂等，复活撤销行）
 *   DELETE /api/v1/admin/connector-grant/{code}/assignments/{tid}    撤销（双写立即失效）
 *   POST   /api/v1/admin/connector-grant/{code}/assignments/{tid}/provision  分配并代启用
 *   GET    /api/v1/admin/connector-grant/{code}/platform-call         平台直调开关
 *   PUT    /api/v1/admin/connector-grant/{code}/platform-call         切换平台直调开关
 *   GET    /api/v1/admin/connector-grant/{code}/grant-log             授权变更审计
 *   GET    /api/v1/admin/connector-grant/{code}/tool-audit             工具调用审计
 * </pre>
 *
 * <p>所有端点在 service 层统一走 {@code ConnectorTenantAccessService.requirePlatform}
 * （JWT 角色判据），不在 Controller 里另写一套。参数校验失败按全仓口径回 HTTP 200 +
 * 信封 code=400，由 {@code BizException.badRequest} 转换。</p>
 */
@RestController
@RequestMapping("/api/v1/admin/connector-grant")
@RequiredArgsConstructor
public class ConnectorGrantController {

    private final ConnectorGrantService grantService;
    private final ConnectorTenantAccessService accessService;

    @GetMapping("/connectors")
    public ApiResponse<List<Map<String, Object>>> connectors() {
        AuthUser actor = AuthUserContext.require();
        // 只读清单也要求平台身份：普通租户不该枚举平台授权面
        checkPlatform(actor);
        return ApiResponse.ok(grantService.assignableConnectors());
    }

    @GetMapping("/{code}/assignments")
    public ApiResponse<List<Map<String, Object>>> assignments(@PathVariable String code) {
        checkPlatform(AuthUserContext.require());
        return ApiResponse.ok(grantService.listAssignments(code));
    }

    @PutMapping("/{code}/assignments/{tenantId}")
    public ApiResponse<Map<String, Object>> grant(@PathVariable String code,
                                                  @PathVariable Long tenantId,
                                                  @RequestBody(required = false) GrantBody body) {
        AuthUser actor = AuthUserContext.require();
        GrantBody b = body == null ? new GrantBody(null, null) : body;
        return ApiResponse.ok(grantService.grant(actor, code, tenantId, b.grantMode(), b.reason()));
    }

    @DeleteMapping("/{code}/assignments/{tenantId}")
    public ApiResponse<Map<String, Object>> revoke(@PathVariable String code,
                                                   @PathVariable Long tenantId,
                                                   @RequestBody(required = false) ReasonBody body) {
        AuthUser actor = AuthUserContext.require();
        return ApiResponse.ok(grantService.revoke(actor, code, tenantId,
                body == null ? null : body.reason()));
    }

    @PostMapping("/{code}/assignments/{tenantId}/provision")
    public ApiResponse<Map<String, Object>> provision(@PathVariable String code,
                                                      @PathVariable Long tenantId,
                                                      @RequestBody(required = false) ReasonBody body) {
        AuthUser actor = AuthUserContext.require();
        return ApiResponse.ok(grantService.grant(actor, code, tenantId,
                ConnectorGrantService.MODE_PROVISIONED, body == null ? null : body.reason()));
    }

    @GetMapping("/{code}/platform-call")
    public ApiResponse<Map<String, Object>> platformCall(@PathVariable String code) {
        checkPlatform(AuthUserContext.require());
        return ApiResponse.ok(grantService.platformCall(code));
    }

    @PutMapping("/{code}/platform-call")
    public ApiResponse<Map<String, Object>> setPlatformCall(@PathVariable String code,
                                                            @RequestBody PlatformCallBody body) {
        AuthUser actor = AuthUserContext.require();
        if (body == null) {
            throw cn.aios.common.exception.BizException.badRequest("请填写开关状态与原因");
        }
        return ApiResponse.ok(grantService.setPlatformCall(actor, code,
                Boolean.TRUE.equals(body.enabled()), body.reason()));
    }

    @GetMapping("/{code}/grant-log")
    public ApiResponse<?> grantLog(@PathVariable String code,
                                   @RequestParam(defaultValue = "50") int limit) {
        checkPlatform(AuthUserContext.require());
        return ApiResponse.ok(grantService.grantLog(code, limit));
    }

    @GetMapping("/{code}/tool-audit")
    public ApiResponse<?> toolAudit(@PathVariable String code,
                                    @RequestParam(required = false) String scope,
                                    @RequestParam(defaultValue = "50") int limit) {
        checkPlatform(AuthUserContext.require());
        return ApiResponse.ok(grantService.toolAudit(code, scope, limit));
    }

    private void checkPlatform(AuthUser actor) {
        // 判据仍只有 service 一处；读端点也要挡，否则租户管理员能枚举授权清单
        accessService.requirePlatform(actor);
    }

    public record GrantBody(String grantMode, String reason) {
    }

    public record ReasonBody(String reason) {
    }

    public record PlatformCallBody(Boolean enabled, String reason) {
    }
}
