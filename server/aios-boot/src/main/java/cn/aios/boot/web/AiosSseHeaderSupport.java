package cn.aios.boot.web;

/**
 * SSE 响应头的判定与取值（纯规则，无 servlet 依赖，便于单测）。
 *
 * <h2>★ 为什么要在后端置这些头</h2>
 * 2026-12-06 现场：部署后「思考过程」能显示，但**不是流式**——所有事件攒到最后一次性到达。
 * agent 侧已确认正常（{@code chunks=271 visible=1374}），Java 转发也是逐帧 {@code emitter.send}，
 * 真凶是**前置网关**（生产入口 {@code https://mall.egoaicloud.com/aios/h5/}）默认开了
 * {@code proxy_buffering}，把事件流整段憋住。
 *
 * <p>约束是「只改本项目、不动服务器上的网关配置」。可用的杠杆是：<b>nginx 会遵守上游返回的
 * {@code X-Accel-Buffering: no} 响应头</b>，据此对该响应关闭缓冲。于是后端只要把头带上，
 * <b>任何一层</b> nginx（含用户自装的、仓库管不到的那层）都会自动关掉缓冲，无需改对方配置。</p>
 *
 * <h2>各头的用途</h2>
 * <ul>
 *   <li>{@code X-Accel-Buffering: no} —— 让 nginx 对本响应关闭代理缓冲（SSE 的关键）。</li>
 *   <li>{@code Cache-Control: no-cache, no-transform} —— {@code no-transform} 禁止中间层
 *       （含 CDN / 压缩过滤器）对内容做改写或重新编码；这类改写必然引入缓冲。</li>
 *   <li>{@code Connection: keep-alive} —— 显式声明长连接，避免某些网关按 HTTP/1.0 语义收口。</li>
 * </ul>
 *
 * <p>注意 {@code no-transform} 与 {@code no-cache} 合写在一个头里是合法的（逗号分隔的指令列表），
 * 不能拆成两个同名头。</p>
 */
public final class AiosSseHeaderSupport {

    /** SSE 端点路径（剥离入口前缀之后的形态）。 */
    private static final String RUNS_EVENTS_SUFFIX = "/events";
    private static final String RUNS_RESUME_SUFFIX = "/resume";
    private static final String AGENT_TASKS_PATH = "/api/v1/agent/tasks";

    private AiosSseHeaderSupport() {
    }

    /**
     * 判断该 URI 是否为 SSE 端点。
     *
     * <p>覆盖三种形态（含入口前缀 {@code /aios} 与不带前缀的旧口径）：
     * {@code /api/v1/runs/{id}/events}、{@code /api/v1/runs/{id}/resume}、
     * {@code /api/v1/agent/tasks}。</p>
     *
     * <p>★ 用「以 /api/ 开头且落在已知 SSE 形态上」而不是简单 {@code contains("/events")}：
     * 后者会把静态资源（如某个恰好叫 events 的文件）误判成 SSE，
     * 给它加 {@code no-transform} 反而可能影响正常缓存策略。</p>
     */
    public static boolean isSseEndpoint(String uri) {
        if (uri == null || uri.isEmpty()) {
            return false;
        }
        String path = uri;
        // 入口前缀形态（/aios/api/...）先归一成 /api/...；不在该形态下原样处理。
        int apiIdx = path.indexOf("/api/");
        if (apiIdx < 0) {
            return false;
        }
        path = path.substring(apiIdx);

        if (AGENT_TASKS_PATH.equals(path)) {
            return true;
        }
        if (!path.startsWith("/api/v1/runs/")) {
            return false;
        }
        return path.endsWith(RUNS_EVENTS_SUFFIX) || path.endsWith(RUNS_RESUME_SUFFIX);
    }

    /** 让 nginx 对本响应关闭代理缓冲。 */
    public static String accelBufferingValue() {
        return "no";
    }

    /** 禁止中间层缓存与改写/重编码（改写必然引入缓冲）。 */
    public static String cacheControlValue() {
        return "no-cache, no-transform";
    }

    /** 显式声明长连接。 */
    public static String connectionValue() {
        return "keep-alive";
    }
}
