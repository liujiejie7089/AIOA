package cn.aios.resource.connector.mcp.service;

import cn.aios.common.crypto.SecretCodec;
import cn.aios.common.exception.BizException;
import cn.aios.resource.connector.entity.ConnectorConnection;
import cn.aios.resource.connector.entity.ConnectorDef;
import cn.aios.resource.connector.mcp.config.McpProperties;
import cn.aios.resource.connector.mcp.entity.McpServer;
import cn.aios.resource.connector.mcp.entity.McpServerTool;
import cn.aios.resource.connector.mcp.mapper.McpServerMapper;
import cn.aios.resource.connector.mcp.mapper.McpServerToolMapper;
import cn.aios.resource.connector.service.ConnectorCatalogService;
import cn.aios.resource.connector.service.ConnectorConnectionService;
import cn.aios.resource.connector.service.ConnectorTenantAccessService;
import cn.aios.security.AuthUser;
import cn.aios.security.PermissionCatalog;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper;
import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.net.InetAddress;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/**
 * MCP 注册表业务（docs/59 §10.3 的 9 个端点中除 builtin/call 外的全部逻辑）。
 *
 * <p><b>信任闸门</b>：新服务器 {@code trusted=0}，{@code trust} 必须先探测，ok=false 时 trusted 保持 0
 * （业务失败返回 ok=false，HTTP 仍 200，前端好展示）；ok=true 才置 trusted=1 并覆盖写工具目录。</p>
 *
 * <p><b>连接闸门</b>：{@code manifest} 仅返回 trusted=1 且（BUILTIN ⇒ 连接器已 CONNECTED）的服务器，
 * 未连接的内置服务器不出现（判据 2：防止「信任了就能读别人邮箱」的误解）。</p>
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class McpRegistryService {

    private final McpServerMapper serverMapper;
    private final McpServerToolMapper toolMapper;
    private final ConnectorConnectionService connectionService;
    private final ConnectorCatalogService catalogService;
    private final ConnectorTenantAccessService tenantAccessService;
    private final McpProbeClient probeClient;
    private final McpProperties props;
    private final SecretCodec secretCodec;
    private ObjectMapper objectMapper = new ObjectMapper();

    // ---------------- 查询 ----------------

    /** 租户可见的服务器（tenant_id=本租户 或 0 的平台内置）+ 未删除。 */
    public List<ServerItem> list(AuthUser user) {
        List<McpServer> servers = visibleServers(user);
        List<ServerItem> items = new ArrayList<>();
        for (McpServer s : servers) {
            int toolCount = toolMapper.selectCount(new LambdaQueryWrapper<McpServerTool>()
                    .eq(McpServerTool::getServerId, s.getId())).intValue();
            boolean connected = false;
            if (McpServer.SOURCE_BUILTIN.equals(s.getSource()) && s.getConnectorCode() != null
                    && !s.getConnectorCode().isBlank()) {
                connected = ConnectorConnection.STATUS_CONNECTED.equals(
                        connectionService.statusOf(tenantId(user), user.getUserId(), s.getConnectorCode()));
            }
            items.add(new ServerItem(s.getCode(), s.getName(), s.getSource(), s.getTransport(),
                    trusted(s), s.getStatus(), s.getLastError(), s.getLastProbeAt(),
                    s.getConnectorCode(), toolCount, connected));
        }
        return items;
    }

    /** agent 用：仅 trusted=1 且（BUILTIN ⇒ 连接器可用）。返回 hub 统一入口 url。 */
    public List<ManifestItem> manifest(AuthUser user) {
        List<McpServer> servers = serverMapper.selectList(new LambdaQueryWrapper<McpServer>()
                .in(McpServer::getTenantId, List.of(0L, tenantId(user)))
                .eq(McpServer::getTrusted, 1)
                .orderByAsc(McpServer::getSort));
        List<ManifestItem> out = new ArrayList<>();
        for (McpServer s : servers) {
            /* ★ TENANT 主闸门（docs/92 阶段 3）：平台行 tenant_id=0 只是「目录 + 探测快照」，
               不再等于授权。V115 之前 manifest 查 {0, 本租户} & trusted=1 就把 scfy 发给
               所有租户；现在声明为 TENANT 的连接器必须先过完整三层判定（租户启用 →
               机构白名单 → 用户范围），否则该租户根本拿不到工具。
               放在 usableForAgent 之前、且不挑 source：EXTERNAL 行也同样受约束，
               避免「换个 source 就绕过」。 */
            if (tenantAccessService.requiresTenantAccess(s.getConnectorCode())
                    && !tenantAccessService.decide(user, s.getConnectorCode(), null).ok()) {
                continue;
            }
            if (McpServer.SOURCE_BUILTIN.equals(s.getSource()) && !usableForAgent(user, s)) {
                continue; // 判据 2
            }
            int toolCount = toolMapper.selectCount(new LambdaQueryWrapper<McpServerTool>()
                    .eq(McpServerTool::getServerId, s.getId())).intValue();
            // URL 口径（两源不同，别一律拼 hub）：
            //  - BUILTIN：工具体在 Java 侧、且凭据只有 Java 能解密 ⇒ agent 不能直连，走 hub 的
            //    /mcp/<code>，hub 用调用方 token 回调 /api/v1/mcp/builtin/<code>/call。
            //  - EXTERNAL：上游本身就是标准 MCP 服务器（streamable_http），agent **直连注册地址**。
            //    为什么不也挂 hub 代理：hub 是无状态、无凭据的转发层；做外链代理就得让它持有一份
            //    解密后的上游 headers（等于把 credentials 复制到第二个进程）。这一版选择「不复制」，
            //    代价是 agent 能看到上游地址。真遇到「上游必须带密钥」时，再按 docs/59 §10.2 补代理。
            String url;
            if (McpServer.SOURCE_BUILTIN.equals(s.getSource())) {
                url = trimHubBase(props.getHubUrl()) + "/mcp/" + s.getCode();
            } else {
                url = s.getUrl();
                if (url == null || url.isBlank()) {
                    continue; // 无地址的 EXTERNAL 行是脏数据：宁可不给，也不能给一个连不上的地址
                }
            }
            out.add(new ManifestItem(s.getCode(), s.getName(), "streamable_http", url, toolCount));
        }
        return out;
    }

    /**
     * 连接闸门：该内置连接器现在「对 AI 可用」吗？
     *
     * <p>两种形态，判据不同：</p>
     * <ul>
     *   <li><b>用户授权型</b>（OAUTH2 / CREDENTIAL，如企微 OAuth、QQ 邮箱）：要求
     *       {@code connector_connection} 里该用户已 CONNECTED —— 防止「信任了就能读别人邮箱」。</li>
     *   <li><b>租户凭据型</b>（API_KEY，如企业微信群机器人）：没有用户授权环节，
     *       申请凭据的是管理员。此时看「租户配置是否就绪」——没填 key 就等于没接入，
     *       给了 AI 也只会报错，不如不给。</li>
     * </ul>
     *
     * <p>历史 bug：早先只判 CONNECTED，导致 API_KEY 型连接器永远进不了 manifest
     * （现象是「工具在 hub 里能调，AI 却看不到」）。</p>
     */
    private boolean usableForAgent(AuthUser user, McpServer s) {
        String code = s.getConnectorCode();
        if (code == null || code.isBlank()) {
            return false;
        }
        /* 按租户接入的连接器：不再走「用户 CONNECTED / API_KEY configReady」这两条历史短路，
           统一以 ConnectorTenantAccessService 的三层判定为准（docs/92 阶段 3）。
           与 manifest 主闸门、hub 回调校验共用同一套判据，保证「看得到」=「调得动」。 */
        if (tenantAccessService.requiresTenantAccess(code)) {
            return tenantAccessService.decide(user, code, null).ok();
        }
        Long tenantId = tenantId(user);
        if (ConnectorConnection.STATUS_CONNECTED.equals(
                connectionService.statusOf(tenantId, user.getUserId(), code))) {
            return true;
        }
        String authMode = catalogService.authMode(code);
        // TRUST（免凭据直连）：用户点过「连接」即 CONNECTED，天然就绪，不再看 configReady
        // （config_keys=[] 的连接器 configReady 恒 true，但语义上不该把它当 API_KEY 应用凭据）。
        if (ConnectorDef.AUTH_MODE_TRUST.equalsIgnoreCase(authMode)) {
            return ConnectorConnection.STATUS_CONNECTED.equals(
                    connectionService.statusOf(tenantId, user.getUserId(), code));
        }
        return ConnectorDef.AUTH_MODE_API_KEY.equalsIgnoreCase(authMode)
                && catalogService.configReady(code, tenantId).ready();
    }

    /** 内置工具目录全量（规格对齐哨兵用，格式与 probe 的 tools 一致，附带 serverCode 以便分组）。 */
    public List<BuiltinCatalogItem> builtinCatalog() {
        List<McpServer> servers = serverMapper.selectList(new LambdaQueryWrapper<McpServer>()
                .eq(McpServer::getSource, McpServer.SOURCE_BUILTIN));
        List<BuiltinCatalogItem> out = new ArrayList<>();
        for (McpServer s : servers) {
            List<McpServerTool> rows = toolMapper.selectList(new LambdaQueryWrapper<McpServerTool>()
                    .eq(McpServerTool::getServerId, s.getId())
                    .orderByAsc(McpServerTool::getSort));
            for (McpServerTool t : rows) {
                out.add(new BuiltinCatalogItem(s.getCode(), t.getName(), t.getDescription(),
                        t.getInputSchema(), readOnly(t)));
            }
        }
        return out;
    }

    /** 单个服务器的工具目录。 */
    public List<ToolItem> tools(AuthUser user, String code) {
        McpServer s = requireVisible(user, code);
        List<McpServerTool> rows = toolMapper.selectList(new LambdaQueryWrapper<McpServerTool>()
                .eq(McpServerTool::getServerId, s.getId())
                .orderByAsc(McpServerTool::getSort));
        return rows.stream().map(t -> new ToolItem(t.getName(), t.getDescription(),
                t.getInputSchema(), readOnly(t), t.getSort())).collect(Collectors.toList());
    }

    // ---------------- 写操作 ----------------

    /**
     * 注册外部服务器：code 规则 + 重名校验 + transport 必填项 + env/headers 加密。trusted=0。
     *
     * <p><b>为什么重名校验要「含软删」查</b>：{@code delete} 走逻辑删除，而唯一键
     * {@code uk_mcp_server(tenant_id, code)} 不含 {@code deleted_at} ⇒ 被软删的行会永久占住这个 code。
     * 只按 {@code deleted_at IS NULL} 查重（{@code selectOne} 的默认行为）看不见死行，于是校验放过、
     * insert 撞唯一键抛 500（实测：E2E 跑第二遍、注册同一个 code 就 500）。这里的口径是：
     * 活着 ⇒ 400 明确报重名；已软删 ⇒ 视为「这个 code 空着」，物理清场（连同旧工具目录）后重新插入，
     * 所以「删除再接同一台服务器」是可重复的。</p>
     */
    @Transactional
    public ServerItem registerExternal(AuthUser user, RegisterRequest req) {
        // ★ 2026-11-28（C3）：注册外部 MCP 服务器等于「往平台里插一段能跑命令/能出网的代码」，
        //   原文没有任何角色判定 ⇒ 任意登录用户（含只读观众）都能注册 STDIO 服务器，
        //   紧接着 probe 就让 hub 把 command 当子进程拉起来 = 网关侧 RCE。
        if (!PermissionCatalog.isOrgAdmin(user)) {
            throw BizException.forbidden("仅管理员可注册外部 MCP 服务器");
        }
        if (req == null || req.code() == null || !req.code().matches("^[a-z][a-z0-9_]{1,48}$")) {
            throw BizException.badRequest(
                    "服务器 code 非法（须小写字母开头，仅含小写字母/数字/下划线，长度 2-49）");
        }
        if (!McpServer.TRANSPORT_STDIO.equals(req.transport())
                && !McpServer.TRANSPORT_STREAMABLE_HTTP.equals(req.transport())) {
            throw BizException.badRequest("transport 须为 STDIO 或 STREAMABLE_HTTP");
        }
        McpServer dead = serverMapper.selectIncludingDeleted(tenantId(user), req.code());
        if (dead != null && dead.getDeletedAt() == null) {
            throw BizException.badRequest("服务器 code 已存在");
        }
        if (dead != null) {
            // 软删残行占着唯一键：先物理清掉它和它的工具目录，再走正常插入（不复活旧配置）
            toolMapper.purgeByServerId(dead.getId());
            serverMapper.purgeById(dead.getId());
            log.info("MCP 注册：清掉软删残行 code={} id={} 后重新注册", req.code(), dead.getId());
        }
        McpServer s = new McpServer();
        s.setTenantId(tenantId(user));
        s.setCode(req.code());
        s.setName(req == null || req.name() == null ? req.code() : req.name());
        s.setSource(McpServer.SOURCE_EXTERNAL);
        s.setTransport(req.transport());
        s.setTrusted(0);
        s.setStatus(McpServer.STATUS_UNKNOWN);
        s.setSort(100);
        s.setCreatedBy(user.getUserId());
        if (McpServer.TRANSPORT_STDIO.equals(req.transport())) {
            if (req.command() == null || req.command().isBlank()) {
                throw BizException.badRequest("STDIO 传输必须提供 command");
            }
            requireAllowedCommand(req.command());
            // ★ H1（2026-11-30）：C3 只白名单了 command，args/env 原样下发 = 白名单形同虚设。
            //   白名单里的 python/node/npx 本身就是解释器/包运行器，参数即代码，必须一并收口。
            requireSafeArgs(req.command(), req.args());
            requireSafeEnv(req.env());
            s.setCommand(req.command());
            s.setArgsJson(toJson(req.args()));
            s.setEnvEnc(encryptMap(req.env()));
        } else {
            if (req.url() == null || !(req.url().startsWith("http://") || req.url().startsWith("https://"))) {
                throw BizException.badRequest("STREAMABLE_HTTP 传输必须提供 http(s) 开头的 url");
            }
            requirePublicUrl(req.url());
            s.setUrl(req.url());
            s.setHeadersEnc(encryptMap(req.headers()));
        }
        // 并发注册同一 code 时上面的查重会双放行，让唯一键兜底；把 500 换成 400 的明确文案
        try {
            serverMapper.insert(s);
        } catch (org.springframework.dao.DuplicateKeyException e) {
            throw BizException.badRequest("服务器 code 已存在");
        }
        return new ServerItem(s.getCode(), s.getName(), s.getSource(), s.getTransport(), false,
                s.getStatus(), null, null, s.getConnectorCode(), 0, false);
    }

    /**
     * STDIO 启动命令白名单（C3）。
     *
     * <p><b>为什么必须收口</b>：STDIO 传输由 hub 侧把 `command + args` 当子进程拉起来执行，
     * 等价于「在网关主机上跑任意命令」。注册者即使已是管理员，也不该能直接填
     * {@code cmd /c ...} 或 {@code /bin/sh}。</p>
     */
    private static final Set<String> ALLOWED_STDIO_COMMANDS =
            Set.of("npx", "uvx", "node", "python", "python3", "java", "deno", "bun");

    /**
     * 校验 STDIO 命令：只允许白名单里的可执行名，且不得带路径分隔符。
     *
     * <p>带路径分隔符意味着可以是 {@code C:\tmp\evil.exe} / {@code ./x.sh} —— 白名单名
     * 只是伪装，所以一并拒绝。</p>
     */
    private static void requireAllowedCommand(String command) {
        String c = command.trim();
        if (c.contains("/") || c.contains("\\")) {
            throw BizException.badRequest(
                    "STDIO 的 command 只接受白名单内的可执行名（不允许绝对/相对路径）："
                            + String.join(", ", ALLOWED_STDIO_COMMANDS));
        }
        String base = c.toLowerCase(Locale.ROOT);
        for (String ext : new String[]{".exe", ".cmd", ".bat", ".ps1", ".sh"}) {
            if (base.endsWith(ext)) {
                base = base.substring(0, base.length() - ext.length());
                break;
            }
        }
        if (!ALLOWED_STDIO_COMMANDS.contains(base)) {
            throw BizException.badRequest(
                    "STDIO 的 command 不在白名单内：" + command
                            + "（允许：" + String.join(", ", ALLOWED_STDIO_COMMANDS) + "）");
        }
    }

    /** 内联代码参数标志（H1）：解释器执行其后紧跟的字符串 = 在网关主机跑任意代码。 */
    private static final Set<String> INLINE_CODE_FLAGS = Set.of(
            "-c", "-e", "--eval", "--command", "--exec", "-exec", "-encodedcommand");

    /** 会改变模块搜索路径 / 注入预加载代码的 env 键（H1）。 */
    private static final Set<String> DANGEROUS_ENV_KEYS = Set.of(
            "PATH", "NODE_OPTIONS", "NODE_PATH", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP",
            "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "BASH_ENV", "ENV",
            "CLASSPATH", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "PERL5LIB", "RUBYOPT");

    /** 脚本文件后缀：作为独立参数出现时等价于「执行任意脚本」。 */
    private static final Pattern SCRIPT_ARG =
            Pattern.compile("(?i).*\\.(py|js|mjs|cjs|ts|sh|ps1|bat|cmd|jar)$");

    /** npm/uv 包名：只允许 registry 名（含 @scope），拒绝 URL / git+ / 本地路径。 */
    private static final Pattern PACKAGE_ARG =
            Pattern.compile("^@?[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)?(?:@[A-Za-z0-9._^-]+)?$");

    /**
     * H1：校验 STDIO 的 args。白名单里的都是解释器/包运行器，参数本身就是代码。
     *
     * <p>口径：禁内联代码标志、禁路径分隔符（挡任意脚本与 URL）、禁脚本后缀；
     * 仅 npx/uvx 放宽到严格的 registry 包名（scoped 包含单个 `/`）。</p>
     */
    static void requireSafeArgs(String command, List<String> args) {
        if (args == null || args.isEmpty()) {
            return;
        }
        String c = command == null ? "" : command.trim().toLowerCase(Locale.ROOT);
        for (String ext : new String[]{".exe", ".cmd", ".bat", ".ps1", ".sh"}) {
            if (c.endsWith(ext)) {
                c = c.substring(0, c.length() - ext.length());
                break;
            }
        }
        boolean packageRunner = "npx".equals(c) || "uvx".equals(c);
        for (String raw : args) {
            String a = raw == null ? "" : raw.trim();
            if (a.isEmpty()) {
                continue;
            }
            if (a.length() > 512 || a.contains("\n") || a.contains("\r") || a.contains("\0")) {
                throw BizException.badRequest("STDIO 参数过长或含控制字符，已拒绝");
            }
            String low = a.toLowerCase(Locale.ROOT);
            int eq = low.indexOf('=');
            String flag = eq >= 0 ? low.substring(0, eq) : low;
            if (INLINE_CODE_FLAGS.contains(flag)) {
                throw BizException.badRequest("STDIO 不允许内联代码参数（" + flag + "）；请写成脚本文件后再注册");
            }
            if (a.startsWith("-") && packageRunner) {
                continue;   // npx -y / uvx --from 等标志是合法用法
            }
            if (packageRunner && PACKAGE_ARG.matcher(a).matches()) {
                continue;   // registry 包名（含 @scope/name）
            }
            if (a.contains("/") || a.contains("\\") || SCRIPT_ARG.matcher(a).matches()
                    || low.startsWith("git+") || low.startsWith("file:")) {
                throw BizException.badRequest(
                        "STDIO 参数不允许脚本路径 / URL / git+ 来源：" + a);
            }
        }
    }

    /** H1：校验 env 键与值，挡住通过环境变量注入代码或改写模块搜索路径。 */
    static void requireSafeEnv(Map<String, String> env) {
        if (env == null || env.isEmpty()) {
            return;
        }
        for (Map.Entry<String, String> e : env.entrySet()) {
            String key = e.getKey();
            if (key == null || !key.matches("[A-Za-z_][A-Za-z0-9_]*")) {
                throw BizException.badRequest("STDIO env 键 illegal：" + key);
            }
            if (DANGEROUS_ENV_KEYS.contains(key.toUpperCase(Locale.ROOT))) {
                throw BizException.badRequest("STDIO env 不允许设置 " + key + "（可注入代码）");
            }
            String val = e.getValue();
            if (val != null && (val.length() > 1024 || val.contains("\n") || val.contains("\r")
                    || val.contains("\0"))) {
                throw BizException.badRequest("STDIO env " + key + " 的值过长或含控制字符");
            }
        }
    }

    /**
     * 校验 STREAMABLE_HTTP 的 url 是公网地址（C3 的 SSRF 半边）。
     *
     * <p>只判字面前缀（{@code startsWith("http")}）挡不住 {@code http://127.0.0.1:8099}
     * 与 {@code http://127.0.0.1.nip.io} —— 后者字面不是 IP，必须**解析 DNS 之后**再判；
     * 这正是 agent 端 {@code _assert_public_url} 漏掉的那一步。</p>
     */
    private static void requirePublicUrl(String url) {
        java.net.URI uri;
        try {
            uri = java.net.URI.create(url);
        } catch (IllegalArgumentException e) {
            throw BizException.badRequest("url 格式非法");
        }
        String host = uri.getHost();
        if (host == null || host.isBlank()) {
            throw BizException.badRequest("url 缺少主机名");
        }
        String h = host.toLowerCase(Locale.ROOT);
        if ("localhost".equals(h) || h.endsWith(".localhost")) {
            throw BizException.badRequest("不允许把 MCP 服务器指向本地主机");
        }
        try {
            for (InetAddress addr : InetAddress.getAllByName(host)) {
                if (addr.isLoopbackAddress() || addr.isSiteLocalAddress()
                        || addr.isLinkLocalAddress() || addr.isAnyLocalAddress()
                        || addr.isMulticastAddress()) {
                    throw BizException.badRequest(
                            "不允许把 MCP 服务器指向内网/回环地址（解析结果：" + addr.getHostAddress() + "）");
                }
            }
        } catch (java.net.UnknownHostException e) {
            // 解析不了就说明它现在也连不上；不当作安全判定依据，交给 probe 报错。
            log.warn("MCP 注册：url 主机名无法解析，跳过公网校验 host={}", host);
        }
    }

    /** 只探测（不落 trusted），顺手把 status/last_error/last_probe_at 落库。 */
    public McpProbeClient.ProbeResult probe(AuthUser user, String code) {
        McpServer s = requireVisible(user, code);
        McpProbeClient.ProbeResult r = probeClient.probe(s);
        persistProbe(s, r, LocalDateTime.now());
        return r;
    }

    /**
     * 落库探测结果。
     *
     * <p><b>为什么不能用 {@code updateById}</b>：MyBatis-Plus 默认字段策略是 NOT_NULL ——
     * 传 null 的字段**不会**进 UPDATE 语句。所以「探测成功后把 lastError 清空」写成
     * {@code s.setLastError(null); updateById(s)} 是**静默无效**的：界面会永远挂着上一次的
     * 错误文案（实测：修好 h2c 之后卡片仍显示「未知 transport：None」）。这里显式用
     * {@code LambdaUpdateWrapper.set(...)} 才能把列真的置 NULL。</p>
     */
    private void persistProbe(McpServer s, McpProbeClient.ProbeResult r, LocalDateTime now) {
        serverMapper.update(null, new LambdaUpdateWrapper<McpServer>()
                .eq(McpServer::getId, s.getId())
                .set(McpServer::getStatus, r.isOk() ? McpServer.STATUS_OK : McpServer.STATUS_ERROR)
                .set(McpServer::getLastError, r.isOk() ? null : truncate(r.getError(), 1024))
                .set(McpServer::getLastProbeAt, now));
        // 同步内存快照，供后续逻辑（如 trust 的 toolCount）使用
        s.setStatus(r.isOk() ? McpServer.STATUS_OK : McpServer.STATUS_ERROR);
        s.setLastError(r.isOk() ? null : truncate(r.getError(), 1024));
        s.setLastProbeAt(now);
    }

    /** 信任：先探测；ok=false ⇒ trusted 保持 0；ok=true ⇒ trusted=1 + 事务内覆盖写工具目录。 */
    @Transactional
    public TrustResult trust(AuthUser user, String code) {
        McpServer s = requireVisible(user, code);
        McpProbeClient.ProbeResult r = probeClient.probe(s);
        LocalDateTime now = LocalDateTime.now();
        persistProbe(s, r, now);
        if (!r.isOk()) {
            return new TrustResult(false, r.getError(), 0);
        }
        s = requireVisible(user, code); // 重新读取最新快照
        s.setTrusted(1);
        s.setStatus(McpServer.STATUS_OK);
        serverMapper.updateById(s);
        int count = syncTools(s, r.getTools());
        return new TrustResult(true, null, count);
    }

    /**
     * 内置连接器「连上即信任」：扫码/授权成功、连接态回写之后由内部通道调用。
     *
     * <p><b>为什么必须有这一步</b>：内置服务器的种子行是 {@code trusted=0}
     * （V97 / V102 都刻意如此，注释写的是「需经信任闸门探测后才对 agent 可见」），
     * 而 {@link #manifest} 与 {@code McpBuiltinBridge#doCall} 都只认 {@code trusted=1}。
     * 于是出现一种极难自查的组合：<b>连接器面板显示「已连接」，AI 却回「没有可用的连接」</b>。
     * 2026-10-31 生产现场：企微扫码成功、{@code connector_connection} 已是 CONNECTED
     * （{@code /api/v1/connectors} 回 {@code wecom_cli | CONNECTED | 刘洋}），
     * 但 {@code /api/v1/mcp/manifest} 里只有 qq_mail —— 因为没人去点过「信任」。</p>
     *
     * <p><b>只对 BUILTIN 自动信任</b>：内置服务器的地址与工具目录都来自本仓库，
     * 不存在「管理员被诱导去信任一个外部地址」的风险；EXTERNAL 仍然必须人工 trust。</p>
     *
     * <p><b>探测失败也照样置 trusted=1</b>，理由：信任闸门解决的是「这东西能不能进清单」，
     * 而「能不能用」在调用期还有两道硬闸 —— {@code doCall} 会再校验 CONNECTED 与
     * handler 是否存在。探测此时失败多半是 hub 抖动，不该让用户永远拿不到工具；
     * 探测结果如实落 status/lastError，面板与日志都看得见。</p>
     */
    @Transactional
    public TrustResult trustBuiltinByConnector(String connectorCode) {
        if (connectorCode == null || connectorCode.isBlank()) {
            return new TrustResult(false, "缺少 connectorCode", 0);
        }
        McpServer s = serverMapper.selectOne(new LambdaQueryWrapper<McpServer>()
                .eq(McpServer::getTenantId, 0L)
                .eq(McpServer::getSource, McpServer.SOURCE_BUILTIN)
                .eq(McpServer::getConnectorCode, connectorCode)
                .orderByAsc(McpServer::getSort)
                .last("LIMIT 1"));
        if (s == null) {
            return new TrustResult(false, "没有对应的内置 MCP 服务器：" + connectorCode, 0);
        }
        if (s.getTrusted() != null && s.getTrusted() == 1) {
            int n = toolMapper.selectCount(new LambdaQueryWrapper<McpServerTool>()
                    .eq(McpServerTool::getServerId, s.getId())).intValue();
            return new TrustResult(true, null, n);
        }
        McpProbeClient.ProbeResult r = probeClient.probe(s);
        persistProbe(s, r, LocalDateTime.now());
        McpServer fresh = serverMapper.selectById(s.getId());
        if (fresh == null) { // 并发删除：当作没有，不抛
            return new TrustResult(false, "服务器已被删除：" + connectorCode, 0);
        }
        fresh.setTrusted(1);
        if (r.isOk()) {
            fresh.setStatus(McpServer.STATUS_OK);
        }
        serverMapper.updateById(fresh);
        int count = r.isOk() ? syncTools(fresh, r.getTools()) : 0;
        return new TrustResult(true, r.isOk() ? null : r.getError(), count);
    }

    /** 取消信任：保留工具目录便于回看。 */
    public TrustResult untrust(AuthUser user, String code) {
        McpServer s = requireVisible(user, code);
        s.setTrusted(0);
        serverMapper.updateById(s);
        return new TrustResult(true, null, 0);
    }

    /** 删除：仅 EXTERNAL 可删；内置只允许 untrust。逻辑删除（@TableLogic）。 */
    public void delete(AuthUser user, String code) {
        McpServer s = requireVisible(user, code);
        if (McpServer.SOURCE_BUILTIN.equals(s.getSource())) {
            throw BizException.badRequest("内置服务器不允许删除，请改用取消信任");
        }
        serverMapper.deleteById(s.getId());
    }

    // ---------------- 内部 ----------------

    /**
     * 去掉 hub 基址末尾的斜杠。
     *
     * <p><b>为什么单独抽出来</b>：原写法 {@code replaceAll("/+$/", "")} 里的正则串多了一个结尾斜杠，
     * 模式实际是「一个或多个 / → 行尾 → /」，**永不匹配**（也不报错），于是
     * {@code AIOS_MCP_HUB_URL=http://mcp-hub:8099/} 会被拼成 {@code …:8099//mcp/qq_mail}，
     * hub 侧 404 ⇒ agent 发现不到任何内置工具（现象是「AI 没有邮件工具」，不是报错）。
     * 正确正则是 {@code /+$}；抽成纯函数是为了能被单测钉住。</p>
     */
    static String trimHubBase(String url) {
        return url == null ? "" : url.replaceAll("/+$", "");
    }

    /** 事务内按 name 覆盖写工具目录：存在则更新描述/结构/只读，多余则逻辑删除。 */
    private int syncTools(McpServer s, List<McpProbeClient.Tool> tools) {
        /* ★ 先「复活」曾被逻辑删除的同名行（2026-11-06 修）。
           唯一键 uk_mcp_tool(server_id, name) 不区分删除态 ⇒ 软删行仍占键；
           而 @TableLogic 让 selectList 看不见它们、也让 LambdaUpdateWrapper 改不到它们。
           不先复活，下面的 byName 查不到 ⇒ 当新工具 insert ⇒ 撞唯一键。
           场景：某次探活工具少了（被软删），下次探活又回来了。 */
        for (McpProbeClient.Tool t : tools) {
            toolMapper.restoreDeleted(s.getId(), t.getName());
        }
        List<McpServerTool> existing = toolMapper.selectList(new LambdaQueryWrapper<McpServerTool>()
                .eq(McpServerTool::getServerId, s.getId()));
        Map<String, McpServerTool> byName = existing.stream()
                .collect(Collectors.toMap(McpServerTool::getName, t -> t, (a, b) -> a));
        Set<String> incoming = new HashSet<>();
        int sort = 1;
        for (McpProbeClient.Tool t : tools) {
            incoming.add(t.getName());
            McpServerTool row = byName.get(t.getName());
            if (row == null) {
                row = new McpServerTool();
                row.setTenantId(s.getTenantId());
                row.setServerId(s.getId());
                row.setName(t.getName());
                row.setCreatedAt(LocalDateTime.now());
            }
            row.setDescription(t.getDescription());
            // 库里存 JSON 字符串；probe 回来的是对象，这里统一序列化（两种 transport 归一）
            row.setInputSchema(schemaText(t.getInputSchema()));
            row.setReadOnly(t.isReadOnly() ? 1 : 0);
            row.setSort(sort++);
            row.setUpdatedAt(LocalDateTime.now());
            /* 删掉旧的 `row.setDeletedAt(null)`：它对**新对象**毫无作用（id 为 null 走 insert），
               对已存在行又是 NOT_NULL 策略下的空操作；真正负责「复活」的是上面那次
               restoreDeleted 裸 SQL（注释里写清了为什么只能用裸 SQL）。 */
            if (row.getId() == null) {
                toolMapper.insert(row);
            } else {
                toolMapper.updateById(row);
            }
        }
        for (McpServerTool row : existing) {
            if (!incoming.contains(row.getName())) {
                row.setDeletedAt(LocalDateTime.now());
                toolMapper.updateById(row);
            }
        }
        return tools.size();
    }

    private List<McpServer> visibleServers(AuthUser user) {
        return serverMapper.selectList(new LambdaQueryWrapper<McpServer>()
                .in(McpServer::getTenantId, List.of(0L, tenantId(user)))
                .orderByAsc(McpServer::getSort));
    }

    private McpServer requireVisible(AuthUser user, String code) {
        McpServer s = serverMapper.selectOne(new LambdaQueryWrapper<McpServer>()
                .eq(McpServer::getCode, code)
                .in(McpServer::getTenantId, List.of(0L, tenantId(user))));
        if (s == null) {
            throw BizException.notFound("MCP 服务器不存在或不可见：" + code);
        }
        return s;
    }

    private String encryptMap(Map<String, String> m) {
        if (m == null || m.isEmpty()) {
            return null;
        }
        try {
            return secretCodec.encrypt(objectMapper.writeValueAsString(m));
        } catch (Exception e) {
            throw new IllegalStateException("MCP 服务器 env/headers 加密失败", e);
        }
    }

    private String toJson(List<String> list) {
        if (list == null || list.isEmpty()) {
            return null;
        }
        try {
            return objectMapper.writeValueAsString(list);
        } catch (Exception e) {
            return null;
        }
    }

    private static Long tenantId(AuthUser u) {
        return u.getTenantId() == null ? 0L : u.getTenantId();
    }

    private static boolean trusted(McpServer s) {
        return s.getTrusted() != null && s.getTrusted() == 1;
    }

    private static boolean readOnly(McpServerTool t) {
        return t.getReadOnly() != null && t.getReadOnly() == 1;
    }

    private static String truncate(String s, int n) {
        if (s == null) {
            return null;
        }
        return s.length() <= n ? s : s.substring(0, n);
    }

    // ---------------- DTO ----------------

    public record ServerItem(String code, String name, String source, String transport,
                             boolean trusted, String status, String lastError,
                             LocalDateTime lastProbeAt, String connectorCode,
                             int toolCount, boolean connected) {
    }

    public record TrustResult(boolean ok, String error, int toolCount) {
    }

    public record ManifestItem(String code, String name, String transport, String url, int toolCount) {
    }

    public record BuiltinCatalogItem(String serverCode, String name, String description,
                                     String inputSchema, boolean readOnly) {
    }

    public record ToolItem(String name, String description, String inputSchema,
                           boolean readOnly, int sort) {
    }

    public record RegisterRequest(String code, String name, String transport, String command,
                                  List<String> args, Map<String, String> env,
                                  String url, Map<String, String> headers) {
    }

    /**
     * 把 probe 回来的 {@code inputSchema}（可能是 Map、String 或 null）统一成存库用的 JSON 字符串。
     * 序列化失败不能炸掉整次 trust —— 那会把一个坏工具变成「整个服务器信任失败」，
     * 用户只看到一句「网关不可用」，看不出是哪个工具的 schema 有问题。
     */
    private String schemaText(Object schema) {
        if (schema == null) {
            return "{}";
        }
        if (schema instanceof String str) {
            return str.isBlank() ? "{}" : str;
        }
        try {
            return objectMapper.writeValueAsString(schema);
        } catch (Exception e) {
            log.warn("inputSchema 序列化失败，已降级为空对象: {}", e.getClass().getSimpleName());
            return "{}";
        }
    }
}
