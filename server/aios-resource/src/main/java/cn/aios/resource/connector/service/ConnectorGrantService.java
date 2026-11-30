package cn.aios.resource.connector.service;

import cn.aios.common.exception.BizException;
import cn.aios.resource.connector.entity.ConnectorAccessGrantLog;
import cn.aios.resource.connector.entity.ConnectorAllowedTenant;
import cn.aios.resource.connector.entity.ConnectorDef;
import cn.aios.resource.connector.entity.ConnectorTenantAccess;
import cn.aios.resource.connector.mcp.entity.McpToolAudit;
import cn.aios.resource.connector.mapper.ConnectorAccessGrantLogMapper;
import cn.aios.resource.connector.mapper.ConnectorAllowedTenantMapper;
import cn.aios.resource.connector.mapper.ConnectorDefMapper;
import cn.aios.resource.connector.mapper.ConnectorTenantAccessMapper;
import cn.aios.resource.connector.mcp.mapper.McpToolAuditMapper;
import cn.aios.security.AuthUser;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.dao.EmptyResultDataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

/**
 * 平台管理员把连接器「指定给租户使用」（V120 / docs/106）。
 *
 * <p><b>判据单点</b>：身份闸复用 {@link ConnectorTenantAccessService#requirePlatform}，
 * 租户接入行的启停复用它的 {@code provisionForTenant} / {@code disableForTenant}；
 * 本类只负责「分配记录 + 治理审计 + 查询视图」，不重写任何准入判据。</p>
 *
 * <p><b>撤销语义</b>：白名单行只置 enabled=0（不删行），租户接入行同步停用，
 * 因此 hub 下一次 tools/call 回调即被拒 —— 不缓存、不留后门。再次分配走
 * {@code reviveAndUpdate} 复活，避免软删行占唯一键导致 500（pitfalls 80）。</p>
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class ConnectorGrantService {

    public static final String MODE_ELIGIBILITY = "ELIGIBILITY_ONLY";
    public static final String MODE_PROVISIONED = "PROVISIONED";
    private static final Set<String> VALID_MODES = Set.of(MODE_ELIGIBILITY, MODE_PROVISIONED);

    private final ConnectorDefMapper defMapper;
    private final ConnectorAllowedTenantMapper allowedMapper;
    private final ConnectorTenantAccessMapper accessMapper;
    private final ConnectorAccessGrantLogMapper grantLogMapper;
    private final McpToolAuditMapper auditMapper;
    private final ConnectorTenantAccessService accessService;
    private final JdbcTemplate jdbc;
    /**
     * 审计快照用的私有 ObjectMapper：**必须注册 JavaTimeModule**。
     * 默认 new ObjectMapper() 序列化 LocalDateTime 会抛
     * "Java 8 date/time type not supported"，把一次正常分配变成 HTTP 200 + code=400
     * （2026-11-29 真机踩到）。Spring 全局 mapper 有该模块，但这里没有走容器注入。
     */
    private final ObjectMapper objectMapper = new ObjectMapper()
            .registerModule(new JavaTimeModule())
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS);

    // ---------------- 查询 ----------------

    /** 可被分配的按租户接入连接器清单（管理端左侧选择器用）。 */
    public List<Map<String, Object>> assignableConnectors() {
        List<ConnectorDef> defs = defMapper.selectList(new LambdaQueryWrapper<ConnectorDef>()
                .eq(ConnectorDef::getTenantId, 0L)
                .eq(ConnectorDef::getStatus, ConnectorDef.STATUS_ACTIVE)
                .in(ConnectorDef::getAccessMode,
                        List.of(ConnectorTenantAccessService.ACCESS_TENANT,
                                ConnectorTenantAccessService.ACCESS_RESTRICTED))
                .orderByAsc(ConnectorDef::getSort));
        List<Map<String, Object>> out = new ArrayList<>();
        for (ConnectorDef def : defs) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("code", def.getCode());
            m.put("name", def.getName());
            m.put("accessMode", def.getAccessMode());
            m.put("platformCallEnabled", Boolean.TRUE.equals(def.getPlatformCallEnabled()));
            out.add(m);
        }
        return out;
    }

    /** 已分配租户列表（含已撤销行），带租户名与租户侧接入状态，供管理端一次渲染。 */
    public List<Map<String, Object>> listAssignments(String code) {
        requireCode(code);
        List<ConnectorAllowedTenant> rows = allowedMapper.selectList(
                new LambdaQueryWrapper<ConnectorAllowedTenant>()
                        .eq(ConnectorAllowedTenant::getConnectorCode, code)
                        .orderByAsc(ConnectorAllowedTenant::getTenantId));
        // L1（2026-11-30）：原逐行 view() 每行发 2 条查询（租户名 + 接入态），N 行 1+2N 次。
        // 改为两条批量查询一次取全，内存按 (tenantId) / (code,tenantId) join。
        List<Long> tenantIds = rows.stream().map(ConnectorAllowedTenant::getTenantId)
                .distinct().toList();
        Map<Long, String> names = tenantNames(tenantIds);
        Map<String, ConnectorTenantAccess> access = accessByCodeTenant(code, tenantIds);
        List<Map<String, Object>> out = new ArrayList<>();
        for (ConnectorAllowedTenant row : rows) {
            out.add(view(row, names.get(row.getTenantId()),
                    access.get(code + ":" + row.getTenantId())));
        }
        return out;
    }

    /** L1：批量取租户名（一条 IN 查询取代逐行 queryForObject）。 */
    private Map<Long, String> tenantNames(List<Long> ids) {
        if (ids.isEmpty()) {
            return Map.of();
        }
        Map<Long, String> out = new LinkedHashMap<>();
        try {
            jdbc.query("SELECT id, name FROM sys_tenant WHERE id IN ("
                            + ids.stream().map(x -> "?").collect(Collectors.joining(",")) + ")",
                    rs -> {
                        long id = rs.getLong("id");
                        String name = rs.getString("name");
                        if (name != null) {
                            out.put(id, name);
                        }
                    }, ids.toArray());
        } catch (Exception e) {
            log.warn("批量取租户名失败，回退显示为 id：{}", e.getMessage());
        }
        return out;
    }

    /** L1：批量取该连接器在目标租户的接入态（一条 IN 查询取代逐行 selectOne）。 */
    private Map<String, ConnectorTenantAccess> accessByCodeTenant(String code, List<Long> ids) {
        if (ids.isEmpty()) {
            return Map.of();
        }
        Map<String, ConnectorTenantAccess> out = new LinkedHashMap<>();
        for (ConnectorTenantAccess a : accessMapper.selectList(
                new LambdaQueryWrapper<ConnectorTenantAccess>()
                        .eq(ConnectorTenantAccess::getConnectorCode, code)
                        .in(ConnectorTenantAccess::getTenantId, ids))) {
            out.put(code + ":" + a.getTenantId(), a);
        }
        return out;
    }

    /** 平台直调开关状态。 */
    public Map<String, Object> platformCall(String code) {
        ConnectorDef def = requireCode(code);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("code", code);
        out.put("enabled", Boolean.TRUE.equals(def.getPlatformCallEnabled()));
        out.put("updatedBy", def.getPlatformCallBy());
        out.put("updatedAt", def.getPlatformCallAt());
        return out;
    }

    /** 授权变更审计（最新在前）。 */
    public List<ConnectorAccessGrantLog> grantLog(String code, int limit) {
        requireCode(code);
        return grantLogMapper.selectList(new LambdaQueryWrapper<ConnectorAccessGrantLog>()
                .eq(ConnectorAccessGrantLog::getConnectorCode, code)
                .orderByDesc(ConnectorAccessGrantLog::getId)
                .last("LIMIT " + clamp(limit, 100)));
    }

    /** 工具调用审计：可按 PLATFORM / TENANT 分账。 */
    public List<McpToolAudit> toolAudit(String code, String scope, int limit) {
        requireCode(code);
        LambdaQueryWrapper<McpToolAudit> q = new LambdaQueryWrapper<McpToolAudit>()
                .eq(McpToolAudit::getServerCode, code);
        if (scope != null && !scope.isBlank()) {
            q.eq(McpToolAudit::getCallerScope, scope);
        }
        return auditMapper.selectList(q.orderByDesc(McpToolAudit::getId).last("LIMIT " + clamp(limit, 100)));
    }

    // ---------------- 写入 ----------------

    /**
     * 分配租户。幂等：已撤销的行会被复活并覆盖；PROVISIONED 时同步代租户启用接入。
     */
    @Transactional
    public Map<String, Object> grant(AuthUser actor, String code, Long tenantId,
                                     String grantMode, String reason) {
        accessService.requirePlatform(actor);
        requireCode(code);
        requireTenant(tenantId);
        String mode = grantMode == null || grantMode.isBlank() ? MODE_ELIGIBILITY : grantMode.trim();
        if (!VALID_MODES.contains(mode)) {
            throw BizException.badRequest("分配方式只能是 ELIGIBILITY_ONLY 或 PROVISIONED：" + mode);
        }
        String why = requireReason(reason);
        LocalDateTime now = LocalDateTime.now();

        ConnectorAllowedTenant old = allowedMapper.selectIncludingDisabled(code, tenantId);
        Map<String, Object> before = snapshot(old);
        if (old != null) {
            allowedMapper.reviveAndUpdate(old.getId(), true, mode, why, actor.getUserId(), now);
        } else {
            ConnectorAllowedTenant row = new ConnectorAllowedTenant();
            row.setConnectorCode(code);
            row.setTenantId(tenantId);
            row.setEnabled(true);
            row.setGrantMode(mode);
            row.setReason(why);
            row.setAssignedBy(actor.getUserId());
            row.setAssignedAt(now);
            row.setCreatedBy(actor.getUserId());
            row.setCreatedAt(now);
            row.setUpdatedAt(now);
            allowedMapper.insert(row);
        }
        if (MODE_PROVISIONED.equals(mode)) {
            accessService.provisionForTenant(actor, code, tenantId, null, null);
        }
        ConnectorAllowedTenant fresh = allowedMapper.selectIncludingDisabled(code, tenantId);
        writeLog(actor, code, tenantId, ConnectorAccessGrantLog.ACTION_GRANT, why,
                before, snapshot(fresh));
        log.info("平台分配连接器 code={} tenantId={} mode={} by={}", code, tenantId, mode,
                actor.getUserId());
        return view(fresh);
    }

    /**
     * 撤销分配：白名单停用 + 租户接入停用，双写保证立即失效；不删任何行，便于追溯与再分配。
     */
    @Transactional
    public Map<String, Object> revoke(AuthUser actor, String code, Long tenantId, String reason) {
        accessService.requirePlatform(actor);
        requireCode(code);
        requireTenant(tenantId);
        String why = requireReason(reason);
        ConnectorAllowedTenant old = allowedMapper.selectIncludingDisabled(code, tenantId);
        Map<String, Object> before = snapshot(old);
        if (old == null) {
            throw BizException.badRequest("该租户未被分配此连接器：" + tenantId);
        }
        old.setEnabled(false);
        old.setRevokedBy(actor.getUserId());
        old.setRevokedAt(LocalDateTime.now());
        allowedMapper.updateById(old);
        accessService.disableForTenant(actor, code, tenantId);
        ConnectorAllowedTenant fresh = allowedMapper.selectIncludingDisabled(code, tenantId);
        writeLog(actor, code, tenantId, ConnectorAccessGrantLog.ACTION_REVOKE, why,
                before, snapshot(fresh));
        log.info("平台撤销连接器分配 code={} tenantId={} by={}", code, tenantId, actor.getUserId());
        return view(fresh);
    }

    /** 平台直调总开关（角色闸在 requirePlatform，开关单独不能放行）。 */
    @Transactional
    public Map<String, Object> setPlatformCall(AuthUser actor, String code, boolean enabled,
                                               String reason) {
        accessService.requirePlatform(actor);
        ConnectorDef def = requireCode(code);
        String why = requireReason(reason);
        Map<String, Object> before = platformCall(code);
        def.setPlatformCallEnabled(enabled);
        def.setPlatformCallBy(actor.getUserId());
        def.setPlatformCallAt(LocalDateTime.now());
        defMapper.updateById(def);
        writeLog(actor, code, 0L,
                enabled ? ConnectorAccessGrantLog.ACTION_PLATFORM_CALL_ON
                        : ConnectorAccessGrantLog.ACTION_PLATFORM_CALL_OFF,
                why, before, platformCall(code));
        return platformCall(code);
    }

    // ---------------- 内部 ----------------

    private ConnectorDef requireCode(String code) {
        if (code == null || code.isBlank()) {
            throw BizException.badRequest("连接器 code 不能为空");
        }
        ConnectorDef def = defMapper.selectOne(new LambdaQueryWrapper<ConnectorDef>()
                .eq(ConnectorDef::getTenantId, 0L)
                .eq(ConnectorDef::getCode, code)
                .eq(ConnectorDef::getStatus, ConnectorDef.STATUS_ACTIVE));
        if (def == null) {
            throw BizException.notFound("连接器不存在：" + code);
        }
        String mode = def.getAccessMode();
        if (!ConnectorTenantAccessService.ACCESS_TENANT.equalsIgnoreCase(mode)
                && !ConnectorTenantAccessService.ACCESS_RESTRICTED.equalsIgnoreCase(mode)) {
            throw BizException.badRequest("该连接器不是按租户接入模式，无需分配：" + code);
        }
        return def;
    }

    private void requireTenant(Long tenantId) {
        if (tenantId == null || tenantId <= 0) {
            throw BizException.badRequest("租户 ID 无效：" + tenantId);
        }
        try {
            String status = jdbc.queryForObject(
                    "SELECT status FROM sys_tenant WHERE id = ? AND deleted_at IS NULL",
                    String.class, tenantId);
            if (!"ENABLED".equals(status)) {
                throw BizException.badRequest("目标租户未启用，不能分配：" + tenantId);
            }
        } catch (EmptyResultDataAccessException e) {
            throw BizException.badRequest("目标租户不存在：" + tenantId);
        }
    }

    private static String requireReason(String reason) {
        if (reason == null || reason.isBlank()) {
            throw BizException.badRequest("请填写分配/撤销原因（会写入审计）");
        }
        return reason.trim();
    }

    private Map<String, Object> view(ConnectorAllowedTenant row) {
        ConnectorTenantAccess access = accessMapper.selectOne(
                new LambdaQueryWrapper<ConnectorTenantAccess>()
                        .eq(ConnectorTenantAccess::getTenantId, row.getTenantId())
                        .eq(ConnectorTenantAccess::getConnectorCode, row.getConnectorCode())
                        .last("LIMIT 1"));
        return view(row, tenantName(row.getTenantId()), access);
    }

    /** L1：带批量预取结果的视图组装（单次分配仍走上面的单行版本）。 */
    private Map<String, Object> view(ConnectorAllowedTenant row, String name,
                                     ConnectorTenantAccess access) {
        Map<String, Object> out = new LinkedHashMap<>();
        if (row == null) {
            return out;
        }
        out.put("id", row.getId());
        out.put("connectorCode", row.getConnectorCode());
        out.put("tenantId", row.getTenantId());
        out.put("tenantName", name != null ? name : "(租户 " + row.getTenantId() + ")");
        out.put("enabled", Boolean.TRUE.equals(row.getEnabled()));
        out.put("grantMode", row.getGrantMode());
        out.put("reason", row.getReason());
        out.put("assignedBy", row.getAssignedBy());
        out.put("assignedAt", row.getAssignedAt());
        out.put("revokedBy", row.getRevokedBy());
        out.put("revokedAt", row.getRevokedAt());
        out.put("tenantEnabled", access != null && Boolean.TRUE.equals(access.getEnabled()));
        return out;
    }

    private String tenantName(Long tenantId) {
        try {
            return jdbc.queryForObject("SELECT name FROM sys_tenant WHERE id = ?",
                    String.class, tenantId);
        } catch (EmptyResultDataAccessException e) {
            return "(租户 " + tenantId + ")";
        }
    }

    private Map<String, Object> snapshot(Object o) {
        if (o == null) {
            return Map.of();
        }
        return objectMapper.convertValue(o, Map.class);
    }

    private void writeLog(AuthUser actor, String code, Long tenantId, String action,
                          String reason, Map<String, Object> before, Map<String, Object> after) {
        ConnectorAccessGrantLog logRow = new ConnectorAccessGrantLog();
        logRow.setConnectorCode(code);
        logRow.setTenantId(tenantId);
        logRow.setAction(action);
        logRow.setActorId(actor.getUserId());
        logRow.setActorTenantId(actor.getTenantId());
        logRow.setReason(reason);
        try {
            logRow.setBeforeJson(objectMapper.writeValueAsString(before));
            logRow.setAfterJson(objectMapper.writeValueAsString(after));
        } catch (Exception e) {
            throw BizException.badRequest("审计快照序列化失败：" + e.getMessage());
        }
        logRow.setCreatedAt(LocalDateTime.now());
        grantLogMapper.insert(logRow);
    }

    private static int clamp(int n, int max) {
        if (n <= 0) {
            return 20;
        }
        return Math.min(n, max);
    }
}
