package cn.aios.resource.connector.service;

import cn.aios.common.exception.BizException;
import cn.aios.common.security.PublicUrlGuard;
import cn.aios.common.security.SecretStrengthValidator;
import cn.aios.resource.connector.entity.ConnectorAccessGrantLog;
import cn.aios.resource.connector.entity.ConnectorAllowedTenant;
import cn.aios.resource.connector.entity.ConnectorDef;
import cn.aios.resource.connector.entity.ConnectorTenantAccess;
import cn.aios.resource.connector.mapper.ConnectorAccessGrantLogMapper;
import cn.aios.resource.connector.mapper.ConnectorAllowedTenantMapper;
import cn.aios.resource.connector.mapper.ConnectorDefMapper;
import cn.aios.resource.connector.mapper.ConnectorTenantAccessMapper;
import cn.aios.resource.connector.mcp.entity.McpToolAudit;
import cn.aios.resource.connector.mcp.mapper.McpToolAuditMapper;
import cn.aios.security.AuthUser;
import cn.aios.security.PermissionCatalog;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.core.env.Environment;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 租户接入授权：docs/92 的判据唯一落点。
 *
 * <p><b>四层闸门</b>（全部集中在 {@link #decide}，避免判据散落在 manifest / configReady / hub
 * 各写一份而漂移）：</p>
 * <ol>
 *   <li><b>平台层</b>（仅 RESTRICTED）：{@code connector_allowed_tenant} 命中且 enabled=1；
 *       专项能力（非遗）只允许平台白名单内的租户接入。tenant 5 = 四川非遗。</li>
 *   <li><b>租户层</b>：{@code connector_tenant_access} 有行且 {@code enabled=1}；
 *       未接入 / 已停用都拒绝。这是 docs/92 改造的主闸门。</li>
 *   <li><b>机构层</b>：配置了 {@code scope_institutions} 白名单时，按
 *       {@code AuthUser.institutionId}（primary 机构，docs/92 D3①）判定；空名单 = 全租户。</li>
 *   <li><b>用户层</b>：{@code PermissionCatalog.holds(CHAT_BASIC)} 粗闸 +
 *       {@code config_json.allowedUserIds} 可选白名单（非空时仅列内用户可调用）。</li>
 * </ol>
 *
 * <p><b>为什么 OPEN 连接器直接放行</b>：{@code connector_def.access_mode='OPEN'} 是历史行为
 * （平台统一接入），qq_mail / wecom_cli 等仍走原来的 CONNECTED / configReady 判据，
 * 本服务不介入 —— 改造只收紧声明为 TENANT / RESTRICTED 的连接器，避免误伤既有能力（docs/92 A11）。</p>
 *
 * <p><b>TENANT vs RESTRICTED</b>：两者都要求租户自己启用；RESTRICTED 额外要求平台白名单命中，
 * 用于「非遗连接器只能非遗租户用」这类专项能力。判据仍在本服务单点收口，
 * manifest / configReady / hub 回调三处自动继承（docs 新规划）。</p>
 *
 * <p><b>实时生效</b>：接入态每次查库、不进 JWT claim、不做长期缓存，管理员启用/停用后
 * 下一次 manifest 或工具调用即生效（docs/92 风险 7）。</p>
 *
 * <p><b>审计</b>：hub 每次 {@code tools/call} 前回调 {@code /api/v1/mcp/access/{code}/check}，
 * 本服务在判定的同时写一条 {@code mcp_tool_audit}（含 tenant_id），被拒的调用同样留痕
 * —— 沿用 {@code McpBuiltinBridge} 的口径。</p>
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class ConnectorTenantAccessService {

    /** 接入模式：平台统一接入（历史行为）。 */
    public static final String ACCESS_OPEN = "OPEN";
    /** 接入模式：需租户完成接入配置后该租户才可用（本次改造目标）。 */
    public static final String ACCESS_TENANT = "TENANT";
    /**
     * 接入模式：在 TENANT 之上再加「平台白名单」硬闸 —— 只有 connector_allowed_tenant
     * 命中且 enabled=1 的租户才有资格接入。用于非遗这类只允许特定租户使用的专项能力。
     */
    public static final String ACCESS_RESTRICTED = "RESTRICTED";

    /** 开发期逃生开关：仅 dev/local/test 生效，允许绕过平台白名单（租户层闸门仍在）。 */
    private static final String PROP_ALLOW_ALL = "aios.connector.allow-all-tenants";

    private final ConnectorTenantAccessMapper accessMapper;
    private final ConnectorDefMapper defMapper;
    private final ConnectorAllowedTenantMapper allowedTenantMapper;
    private final McpToolAuditMapper auditMapper;
    private final ConnectorAccessGrantLogMapper grantLogMapper;
    private final Environment environment;
    private final ObjectMapper objectMapper = new ObjectMapper();

    // ---------------- 判据 ----------------

    /**
     * 该连接器是否需要租户接入授权（数据驱动，读 {@code connector_def.access_mode}）。
     *
     * <p>判定只认 {@code tenant_id=0 且 ACTIVE} 的平台定义行；脏数据 / 未知 code 一律按 OPEN
     * 处理（保持历史行为，不因为一行配置缺失把整个系统锁死）。</p>
     */
    public boolean requiresTenantAccess(String code) {
        ConnectorDef def = findDef(code);
        if (def == null) {
            return false;
        }
        String mode = def.getAccessMode();
        return ACCESS_TENANT.equalsIgnoreCase(mode) || ACCESS_RESTRICTED.equalsIgnoreCase(mode);
    }

    /** 平台定义行（tenant_id=0 且 ACTIVE）唯一事实源。 */
    private ConnectorDef findDef(String code) {
        if (code == null || code.isBlank()) {
            return null;
        }
        return defMapper.selectOne(new LambdaQueryWrapper<ConnectorDef>()
                .eq(ConnectorDef::getTenantId, 0L)
                .eq(ConnectorDef::getCode, code)
                .eq(ConnectorDef::getStatus, ConnectorDef.STATUS_ACTIVE));
    }

    /**
     * H1（full-audit-2026-12-07）：查平台行**不限状态**，用于区分两种「findDef=null」：
     * ① 完全未知 code（connector_def 无任何行）⇒ 尚未登记的连接器，按 OPEN 兼容；
     * ② 平台行存在但被改成非 ACTIVE（误删/停用/迁移回滚）⇒ 这是**已知受控连接器被禁用**，
     *    必须 fail-closed。旧实现把两者都当 OPEN，导致 RESTRICTED 四层闸门全跳过。
     */
    private boolean hasDisabledPlatformDef(String code) {
        if (code == null || code.isBlank()) {
            return false;
        }
        // 刻意不按 status 过滤：`status` 为 NULL 的脏行用 `ne(ACTIVE)` 在 SQL 里匹配不到，
        // 照样会 fail-open。调用点已确认 findDef(ACTIVE) 为空，因此这里只数「有没有平台行」——
        // 有行却查不到 ACTIVE，就说明该受控连接器被停用或状态异常，必须拒绝。
        Long hits = defMapper.selectCount(new LambdaQueryWrapper<ConnectorDef>()
                .eq(ConnectorDef::getTenantId, 0L)
                .eq(ConnectorDef::getCode, code));
        return hits != null && hits > 0;
    }

    /** 平台行缺失/被停用时的统一拒绝文案（不泄露内部状态细节）。 */
    private Decision platformUnavailable(String code) {
        return Decision.deny("「" + code + "」连接器平台配置不可用，暂不可调用，请联系平台管理员");
    }

    /** 该连接器是否为 RESTRICTED（平台白名单模式）；读同一份 connector_def，不引入第二套开关源。 */
    private boolean isRestricted(String code) {
        ConnectorDef def = findDef(code);
        return def != null && ACCESS_RESTRICTED.equalsIgnoreCase(def.getAccessMode());
    }

    /**
     * V120：平台管理员直调总开关。开关只是必要条件，放行还必须同时满足
     * {@link PermissionCatalog#isPlatformAdmin(AuthUser)}（角色来自 JWT，不接受请求参数）。
     */
    public boolean platformCallEnabled(String code) {
        ConnectorDef def = findDef(code);
        return def != null && Boolean.TRUE.equals(def.getPlatformCallEnabled());
    }

    /**
     * 平台白名单闸（仅 RESTRICTED）：租户必须在 {@code connector_allowed_tenant} 命中且 enabled=1。
     *
     * <p><b>dev 逃生开关</b>：{@code aios.connector.allow-all-tenants=true} 仅在
     * dev/local/test/default profile 下放行（便于本地无 tenant 5 时验证租户层逻辑）；
     * 其余 profile 一律忽略该开关 —— fail-closed，避免生产误开把非遗能力暴露给所有租户。</p>
     */
    private boolean platformAllowed(String code, Long tenantId) {
        if (!isRestricted(code)) {
            return true;
        }
        if (Boolean.parseBoolean(environment.getProperty(PROP_ALLOW_ALL, "false"))
                && SecretStrengthValidator.isDevProfile(environment.getActiveProfiles())) {
            return true;
        }
        Long hits = allowedTenantMapper.selectCount(new LambdaQueryWrapper<ConnectorAllowedTenant>()
                .eq(ConnectorAllowedTenant::getConnectorCode, code)
                .eq(ConnectorAllowedTenant::getTenantId, tenantId == null ? 0L : tenantId)
                .eq(ConnectorAllowedTenant::getEnabled, true));
        return hits != null && hits > 0;
    }

    /**
     * 租户层就绪度（无 user 上下文），供 {@code ConnectorCatalogService.configReadyInternal()}
     * 与 {@code McpRegistryService.usableForAgent()} 使用。
     *
     * <p>RESTRICTED 先过平台白名单；再判「租户是否启用」；机构/用户范围需要
     * {@link AuthUser}，放在 {@link #decide}。</p>
     */
    public ConfigReady tenantReady(String code, Long tenantId) {
        if (!requiresTenantAccess(code)) {
            // H1：与 decide() 同口径 —— 平台行被停用的已知连接器必须拒绝，不能当 OPEN。
            if (hasDisabledPlatformDef(code)) {
                return new ConfigReady(false, "「" + code + "」连接器平台配置不可用，暂不可使用");
            }
            return new ConfigReady(true, null);
        }
        if (!platformAllowed(code, tenantId)) {
            return new ConfigReady(false,
                    "「" + code + "」为专项能力，当前租户未在平台授权名单内，暂不可使用");
        }
        ConnectorTenantAccess a = find(tenantId, code);
        if (a == null) {
            return new ConfigReady(false,
                    "本租户尚未接入「" + code + "」，请联系租户管理员在「连接器接入」中完成配置并启用");
        }
        if (!Boolean.TRUE.equals(a.getEnabled())) {
            return new ConfigReady(false, a.getEnabledAt() != null
                    ? "本租户已停用「" + code + "」，请联系租户管理员重新启用"
                    : "本租户已配置但尚未启用「" + code + "」，请联系租户管理员启用");
        }
        return new ConfigReady(true, null);
    }

    /**
     * 完整调用判定：租户启用 → 机构白名单 → 用户粗闸/白名单。
     *
     * <p>manifest 与 hub 回调共用本方法，保证「看得到工具」与「调得动工具」是同一套判据
     * （docs/92 风险 3：隐藏工具不是安全边界，两层必须一致）。</p>
     */
    public Decision decide(AuthUser user, String code, String tool) {
        if (user == null) {
            return Decision.deny("缺少登录身份，无法调用该连接器");
        }
        if (!requiresTenantAccess(code)) {
            // H1：findDef=null 可能是「平台行被停用」而不是「不需要授权」。
            // 已知连接器被停用必须 fail-closed，防止 RESTRICTED 四层闸门被整体跳过。
            if (hasDisabledPlatformDef(code)) {
                return platformUnavailable(code);
            }
            return Decision.ok(tenantId(user), null, "TENANT", tenantId(user));
        }
        if (!PermissionCatalog.holds(user, PermissionCatalog.CHAT_BASIC)) {
            return Decision.deny("当前用户没有对话权限，无法调用该连接器");
        }
        // V120 平台直调分支（docs/106 §3）：角色与总开关双重条件，跳过租户四层，
        // 但不跳审计与脱敏；baseUrl 固定为 null ⇒ hub 只用平台默认数据源，
        // 绝不读任何租户的 config_json.baseUrl（否则跨租户串数据）。
        if (PermissionCatalog.isPlatformAdmin(user) && platformCallEnabled(code)) {
            return Decision.ok(0L, null, "PLATFORM", 0L);
        }
        Long tid = tenantId(user);
        ConfigReady ready = tenantReady(code, tid);
        if (!ready.ready()) {
            return Decision.deny(ready.hint());
        }
        ConnectorTenantAccess a = find(tid, code);

        // 机构层：primary 机构口径（docs/92 D3①）；空白名单 = 全租户放行
        List<Long> scope = parseLongArray(a.getScopeInstitutions());
        if (!scope.isEmpty()) {
            Long iid = user.getInstitutionId();
            if (iid == null || !scope.contains(iid)) {
                return Decision.deny("当前用户所属机构不在「" + code + "」的允许范围内，请联系租户管理员调整机构白名单");
            }
        }

        // 用户层：config_json.allowedUserIds 可选白名单（非空时仅列内用户可调用）
        List<Long> allowedUsers = allowedUserIds(a.getConfigJson());
        if (!allowedUsers.isEmpty() && !allowedUsers.contains(user.getUserId())) {
            return Decision.deny("当前用户不在「" + code + "」的允许调用名单内，请联系租户管理员");
        }
        return Decision.ok(tid, configString(a.getConfigJson(), "baseUrl"), "TENANT", tid);
    }

    /**
     * hub 回调校验端点：判定 + 写审计。
     *
     * <p>hub 侧 scfy 是原生 server，工具不经过 {@code /api/v1/mcp/builtin/{code}/call}，
     * 因此原本不会写 {@code mcp_tool_audit}。这里在每次工具调用前补一条带 tenant_id 的记录，
     * 让「接入配置 + 调用审计 + 用量」都能按租户归属（docs/92 §2.4 / A7）。</p>
     */
    public CheckResult check(AuthUser user, String code, String tool) {
        long start = System.currentTimeMillis();
        Decision d = decide(user, code, tool);
        writeAudit(user, code, tool, d, System.currentTimeMillis() - start);
        return new CheckResult(d.ok(), d.reason(), user == null ? null : tenantId(user),
                user == null ? null : user.getUserId(), d.baseUrl(),
                d.callerScope(), d.effectiveTenantId());
    }

    // ---------------- 管理端（租户管理员） ----------------

    /** 本租户所有「按租户接入」连接器的状态清单（管理端渲染用，数据驱动、不硬编码 code）。 */
    public List<AccessView> list(Long tenantId) {
        List<ConnectorDef> defs = defMapper.selectList(new LambdaQueryWrapper<ConnectorDef>()
                .eq(ConnectorDef::getTenantId, 0L)
                .eq(ConnectorDef::getStatus, ConnectorDef.STATUS_ACTIVE)
                .in(ConnectorDef::getAccessMode, List.of(ACCESS_TENANT, ACCESS_RESTRICTED))
                .orderByAsc(ConnectorDef::getSort));
        List<AccessView> out = new ArrayList<>();
        for (ConnectorDef d : defs) {
            out.add(view(tenantId, d.getCode()));
        }
        return out;
    }

    /** 接入四态 + 配置视图。给管理端与状态查询端点。 */
    public AccessView view(Long tenantId, String code) {
        ConnectorTenantAccess a = find(tenantId, code);
        Status status;
        if (a == null) {
            status = Status.NOT_CONNECTED;
        } else if (Boolean.TRUE.equals(a.getEnabled())) {
            status = Status.ENABLED;
        } else if (a.getEnabledAt() != null) {
            status = Status.DISABLED;
        } else {
            status = Status.CONFIGURED_DISABLED;
        }
        Map<String, Object> config = parseObject(a == null ? null : a.getConfigJson());
        // 不回显 allowedUserIds 之外的敏感内容；这里只回显可编辑的几项
        Map<String, Object> viewConfig = new LinkedHashMap<>();
        if (config.containsKey("baseUrl")) {
            viewConfig.put("baseUrl", config.get("baseUrl"));
        }
        if (config.containsKey("allowedUserIds")) {
            viewConfig.put("allowedUserIds", config.get("allowedUserIds"));
        }
        return new AccessView(code, requiresTenantAccess(code), platformAllowed(code, tenantId),
                status.name(),
                a != null && Boolean.TRUE.equals(a.getEnabled()),
                parseLongArray(a == null ? null : a.getScopeInstitutions()),
                viewConfig,
                a == null ? null : a.getEnabledAt(),
                a == null ? null : a.getEnabledBy());
    }

    /** 启用（幂等）：无行则按「已启用」创建，有行则置 enabled=1。 */
    @Transactional
    public AccessView enable(AuthUser admin, String code) {
        requireManage(admin, code);
        return upsert(admin, code, true, null, null);
    }

    /** 停用（幂等）：保留配置行，enabled=0；历史 enabled_at 不清除，用于区分「待启用/已停用」。 */
    @Transactional
    public AccessView disable(AuthUser admin, String code) {
        requireManage(admin, code);
        return upsert(admin, code, false, null, null);
    }

    /**
     * 配置接入范围（机构白名单 / 租户级 baseUrl / 用户白名单），不改变启用态。
     *
     * <p>{@code scope=null} 表示「不修改」，传空列表表示「清空白名单 = 全租户」；
     * {@code config=null} 表示不修改，传空 Map 表示清空租户级配置。</p>
     */
    @Transactional
    public AccessView configure(AuthUser admin, String code, List<Long> scope,
                                Map<String, Object> config) {
        requireManage(admin, code);
        return upsert(admin, code, null, scope, config);
    }

    /**
     * V120：平台身份硬闸（docs/106）。只认 JWT 里的 ROLE_ADMIN，绝不接受请求参数里的
     * tenantId / roles / isPlatform —— 否则租户管理员改个 body 就能给自己授权。
     */
    public void requirePlatform(AuthUser admin) {
        if (admin == null) {
            throw BizException.forbidden("需要登录");
        }
        if (!PermissionCatalog.isPlatformAdmin(admin)) {
            throw BizException.forbidden("连接器授权分配仅平台管理员可执行");
        }
    }

    /**
     * V120：平台给目标租户代启用接入（PROVISIONED 分配方式专用）。
     * 复用与租户自助启用完全相同的 upsert 逻辑，不在第二处重写判据/软删处理。
     */
    @Transactional
    public AccessView provisionForTenant(AuthUser platformAdmin, String code, Long targetTenantId,
                                         List<Long> scope, Map<String, Object> config) {
        requirePlatform(platformAdmin);
        if (!requiresTenantAccess(code)) {
            throw BizException.badRequest("该连接器不是按租户接入模式，无需代启用：" + code);
        }
        return upsert(targetTenantId, platformAdmin, code, true, scope, config);
    }

    /** V120：平台停用目标租户接入（撤销分配时同步调用，保证下一次调用即被拒）。 */
    @Transactional
    public AccessView disableForTenant(AuthUser platformAdmin, String code, Long targetTenantId) {
        requirePlatform(platformAdmin);
        return upsert(targetTenantId, platformAdmin, code, false, null, null);
    }

    private void requireManage(AuthUser admin, String code) {
        if (admin == null) {
            throw BizException.forbidden("需要登录");
        }
        if (!PermissionCatalog.holds(admin, PermissionCatalog.CONNECTOR_ACCESS_MANAGE)) {
            throw BizException.forbidden("需要租户管理员权限才能配置连接器接入");
        }
        if (!requiresTenantAccess(code)) {
            throw BizException.badRequest("该连接器不是按租户接入模式，无需配置：" + code);
        }
        // 专项能力（RESTRICTED）：不在平台白名单的租户，其管理员也不能自行启用/配置，
        // 堵住「manifest 看不到就绕到管理 API 开」的路径；判据与 decide 同源。
        if (!platformAllowed(code, tenantId(admin))) {
            throw BizException.forbidden("「" + code + "」为专项能力，当前租户未在平台授权名单内，无法启用或配置");
        }
    }

    /**
     * upsert：唯一键不含 deleted_at，软删行会永久占位 ⇒ 先探场，命中死行走裸 SQL 复活
     * （与 {@code ConnectorTenantConfigMapper} / {@code McpServerMapper} 同款坑，见 pitfalls 80）。
     */
    private AccessView upsert(AuthUser actor, String code, Boolean enabled,
                              List<Long> scope, Map<String, Object> config) {
        return upsert(tenantId(actor), actor, code, enabled, scope, config);
    }

    private AccessView upsert(Long tid, AuthUser actor, String code, Boolean enabled,
                              List<Long> scope, Map<String, Object> config) {
        // ★ M1（2026-11-30）：租户级 baseUrl 会被 hub 当 _base_override 直接发 GET。
        //   不校验就能让 hub 代打 169.254.169.254 / 127.0.0.1:8080 并回填响应体（SSRF）。
        //   与通知网关 / MCP HTTP 注册同口径，复用 PublicUrlGuard（DNS 解析后判私网）。
        if (config != null && config.containsKey("baseUrl")) {
            Object raw = config.get("baseUrl");
            if (raw != null && !String.valueOf(raw).isBlank()) {
                String reason = PublicUrlGuard.check(String.valueOf(raw));
                if (reason != null) {
                    throw BizException.badRequest("baseUrl 不合法：" + reason);
                }
            }
        }
        LocalDateTime now = LocalDateTime.now();
        ConnectorTenantAccess dead = accessMapper.selectIncludingDeleted(tid, code);
        boolean wasEnabled = dead != null && Boolean.TRUE.equals(dead.getEnabled());

        Boolean finalEnabled = enabled;
        if (dead != null && finalEnabled == null) {
            finalEnabled = Boolean.TRUE.equals(dead.getEnabled());
        }
        if (finalEnabled == null) {
            finalEnabled = false; // 新行默认「已配置待启用」，不自动放行
        }

        String scopeJson = scope == null
                ? (dead == null ? null : dead.getScopeInstitutions())
                : toJson(scope);
        String configJson = config == null
                ? (dead == null ? null : dead.getConfigJson())
                : toJson(config);

        if (dead != null && dead.getDeletedAt() != null) {
            accessMapper.reviveAndUpdate(dead.getId(), finalEnabled, scopeJson, configJson,
                    actor.getUserId(), now);
        } else if (dead != null) {
            dead.setEnabled(finalEnabled);
            dead.setScopeInstitutions(scopeJson);
            dead.setConfigJson(configJson);
            dead.setUpdatedBy(actor.getUserId());
            dead.setUpdatedAt(now);
            if (Boolean.TRUE.equals(finalEnabled)) {
                dead.setEnabledBy(actor.getUserId());
                dead.setEnabledAt(now);
            }
            accessMapper.updateById(dead);
        } else {
            ConnectorTenantAccess a = new ConnectorTenantAccess();
            a.setTenantId(tid);
            a.setConnectorCode(code);
            a.setEnabled(finalEnabled);
            a.setScopeInstitutions(scopeJson);
            a.setConfigJson(configJson);
            a.setCreatedBy(actor.getUserId());
            a.setUpdatedBy(actor.getUserId());
            a.setCreatedAt(now);
            a.setUpdatedAt(now);
            if (Boolean.TRUE.equals(finalEnabled)) {
                a.setEnabledBy(actor.getUserId());
                a.setEnabledAt(now);
            }
            accessMapper.insert(a);
        }
        log.info("租户接入配置更新 tenantId={} code={} enabled={} by={}", tid, code, finalEnabled,
                actor.getUserId());
        // ★ L2（2026-11-30）：ENABLE/DISABLE 常量此前是死代码 —— 租户管理员自助启用/停用
        //   RESTRICTED 连接器是一次实质授权变更，却只在 log.info 里，grant_log 查不到。
        //   旧/新启用态翻转时补一条审计（平台代启用/撤销也走这里，一次写一行）。
        boolean nowEnabled = Boolean.TRUE.equals(finalEnabled);
        if (wasEnabled != nowEnabled) {
            writeAccessLog(actor, code, tid,
                    nowEnabled ? ConnectorAccessGrantLog.ACTION_ENABLE
                               : ConnectorAccessGrantLog.ACTION_DISABLE);
        }
        return view(tid, code);
    }

    /** L2：租户侧启用态翻转的审计落库（与 ConnectorGrantService 的审计表同源）。 */
    private void writeAccessLog(AuthUser actor, String code, Long tid, String action) {
        ConnectorAccessGrantLog row = new ConnectorAccessGrantLog();
        row.setConnectorCode(code);
        row.setTenantId(tid);
        row.setAction(action);
        row.setActorId(actor.getUserId());
        row.setActorTenantId(actor.getTenantId());
        row.setReason("租户接入启用态变更（" + action + "）");
        row.setBeforeJson(action.equals(ConnectorAccessGrantLog.ACTION_ENABLE)
                ? "{\"enabled\":false}" : "{\"enabled\":true}");
        row.setAfterJson(action.equals(ConnectorAccessGrantLog.ACTION_ENABLE)
                ? "{\"enabled\":true}" : "{\"enabled\":false}");
        row.setCreatedAt(LocalDateTime.now());
        grantLogMapper.insert(row);
    }

    // ---------------- 内部 ----------------

    private ConnectorTenantAccess find(Long tenantId, String code) {
        if (code == null || code.isBlank()) {
            return null;
        }
        return accessMapper.selectOne(new LambdaQueryWrapper<ConnectorTenantAccess>()
                .eq(ConnectorTenantAccess::getTenantId, tenantId)
                .eq(ConnectorTenantAccess::getConnectorCode, code)
                .last("LIMIT 1"));
    }

    private List<Long> parseLongArray(String raw) {
        if (raw == null || raw.isBlank()) {
            return List.of();
        }
        try {
            JsonNode arr = objectMapper.readTree(raw);
            if (!arr.isArray()) {
                return List.of();
            }
            List<Long> out = new ArrayList<>();
            for (JsonNode n : arr) {
                if (n.canConvertToLong()) {
                    out.add(n.asLong());
                }
            }
            return out;
        } catch (Exception e) {
            log.warn("scope_institutions 解析失败，按不限机构处理 raw={}：{}", raw, e.getMessage());
            return List.of();
        }
    }

    private List<Long> allowedUserIds(String configJson) {
        Map<String, Object> cfg = parseObject(configJson);
        Object v = cfg.get("allowedUserIds");
        if (!(v instanceof List<?> list)) {
            return List.of();
        }
        List<Long> out = new ArrayList<>();
        for (Object o : list) {
            if (o instanceof Number n) {
                out.add(n.longValue());
            } else if (o instanceof String s && !s.isBlank()) {
                try {
                    out.add(Long.parseLong(s.trim()));
                } catch (NumberFormatException ignored) {
                    // 脏值跳过，不因一条坏配置把整个租户锁死
                }
            }
        }
        return out;
    }

    private String configString(String configJson, String key) {
        Object v = parseObject(configJson).get(key);
        return v == null ? null : String.valueOf(v);
    }

    private Map<String, Object> parseObject(String raw) {
        if (raw == null || raw.isBlank()) {
            return Map.of();
        }
        try {
            JsonNode node = objectMapper.readTree(raw);
            if (!node.isObject()) {
                return Map.of();
            }
            Map<String, Object> out = new LinkedHashMap<>();
            node.fields().forEachRemaining(e -> {
                JsonNode v = e.getValue();
                if (v.isArray()) {
                    List<Object> arr = new ArrayList<>();
                    v.forEach(x -> arr.add(x.isNumber() ? x.numberValue()
                            : x.isBoolean() ? x.booleanValue() : x.asText()));
                    out.put(e.getKey(), arr);
                } else if (v.isNumber()) {
                    out.put(e.getKey(), v.numberValue());
                } else if (v.isBoolean()) {
                    out.put(e.getKey(), v.booleanValue());
                } else if (!v.isNull()) {
                    out.put(e.getKey(), v.asText());
                }
            });
            return out;
        } catch (Exception e) {
            log.warn("config_json 解析失败，按空配置处理：{}", e.getMessage());
            return Map.of();
        }
    }

    private String toJson(Object o) {
        if (o == null) {
            return null;
        }
        try {
            return objectMapper.writeValueAsString(o);
        } catch (Exception e) {
            throw BizException.badRequest("接入配置序列化失败：" + e.getMessage());
        }
    }

    private void writeAudit(AuthUser user, String code, String tool, Decision d, long duration) {
        try {
            McpToolAudit a = new McpToolAudit();
            a.setTenantId(d.effectiveTenantId() == null
                    ? (user == null ? 0L : tenantId(user)) : d.effectiveTenantId());
            a.setUserId(user == null ? null : user.getUserId());
            a.setServerCode(code);
            a.setToolName(tool == null || tool.isBlank() ? "(access-check)" : tool);
            a.setArgsDigest("-");   // check 端点拿不到工具入参，绝不编造摘要
            a.setOk(d.ok() ? 1 : 0);
            a.setError(d.ok() ? null : truncate(d.reason(), 512));
            a.setDurationMs(duration);
            a.setCallerScope(d.callerScope() == null ? "TENANT" : d.callerScope());
            a.setEffectiveTenantId(a.getTenantId());
            a.setCreatedAt(LocalDateTime.now());
            auditMapper.insert(a);
        } catch (Exception e) {
            // 审计写失败不能把「准入判定」变成失败：用户会以为没权限而反复重试
            log.warn("mcp_tool_audit 写入失败（不影响准入判定）: {}", e.getClass().getSimpleName());
        }
    }

    private static Long tenantId(AuthUser u) {
        return u == null || u.getTenantId() == null ? 0L : u.getTenantId();
    }

    private static String truncate(String s, int n) {
        if (s == null) {
            return null;
        }
        return s.length() <= n ? s : s.substring(0, n);
    }

    // ---------------- DTO ----------------

    public enum Status {
        /** 未接入：无配置行（新租户默认态）。 */
        NOT_CONNECTED,
        /** 已配置待启用：有行、enabled=0、从未启用过。 */
        CONFIGURED_DISABLED,
        /** 已启用。 */
        ENABLED,
        /** 已停用：曾启用过，被管理员停用。 */
        DISABLED
    }

    public record ConfigReady(boolean ready, String hint) {
    }

    /**
     * 判定结果。baseUrl 为租户级数据源覆盖（null = 用平台默认），hub 侧据此选地址。
     * V120 起带 caller_scope / effective_tenant_id，供 hub 与审计区分平台直调与租户调用。
     */
    public record Decision(boolean ok, String reason, Long tenantId, String baseUrl,
                           String callerScope, Long effectiveTenantId) {
        static Decision ok(Long tid, String baseUrl, String scope, Long effectiveTenantId) {
            return new Decision(true, null, tid, baseUrl, scope, effectiveTenantId);
        }

        static Decision deny(String reason) {
            return new Decision(false, reason, null, null, "TENANT", 0L);
        }
    }

    /** hub 回调的返回体。平台直调时 baseUrl 恒为 null。 */
    public record CheckResult(boolean ok, String reason, Long tenantId, Long userId, String baseUrl,
                              String callerScope, Long effectiveTenantId) {
    }

    /** 管理端视图：四态 + 是否需要租户接入 + 平台白名单资格 + 机构白名单 + 可编辑配置。 */
    public record AccessView(String code, boolean requiresTenantAccess, boolean platformAllowed,
                             String status, boolean enabled, List<Long> scopeInstitutions,
                             Map<String, Object> config, LocalDateTime enabledAt,
                             Long enabledBy) {
    }
}
