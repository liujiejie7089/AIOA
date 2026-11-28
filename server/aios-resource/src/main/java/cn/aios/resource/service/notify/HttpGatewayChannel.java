package cn.aios.resource.service.notify;

import com.fasterxml.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.util.StringUtils;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.ProxySelector;
import java.net.SocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 非站内通道基类：用 JDK {@link HttpClient} 向 {@code config.url} POST JSON，
 * 携带 {@code Authorization: Bearer <config.token>}，超时 5 秒。
 *
 * <p>设计要点（照搬 GiteeClient 的工程经验）：</p>
 * <ul>
 *   <li><b>显式禁用代理</b>：部署环境可能带 HTTP 代理环境变量，钉死直连避免拿到代理错误页。</li>
 *   <li><b>令牌只走 Authorization 头</b>，绝不进 URL query（防日志/Referer 泄露）。</li>
 *   <li><b>请求体固定</b>：{@code channel, to, title, content, refId} + 可选
 *       {@code signName/from/type/titleTemplate}；2xx 视为成功，否则抛异常由分发器登记 FAILED。</li>
 * </ul>
 *
 * <p>仅 EMAIL/SMS/PUSH 继承本类，各自通过 {@link #code()} 声明通道码；所需配置键的
 * 服务端校验在 {@code NotificationChannelConfigService} 完成（不能只靠前端）。</p>
 */
@Slf4j
public abstract class HttpGatewayChannel implements NotificationChannel {

    /** 请求超时（秒）。 */
    protected static final int TIMEOUT_SECONDS = 5;

    private static final ProxySelector NO_PROXY = new ProxySelector() {
        @Override
        public List<Proxy> select(URI uri) {
            return List.of(Proxy.NO_PROXY);
        }

        @Override
        public void connectFailed(URI uri, SocketAddress sa, IOException ioe) {
            // 不使用代理，无需处理
        }
    };

    protected final ObjectMapper objectMapper = new ObjectMapper();

    private final HttpClient http = HttpClient.newBuilder()
            .proxy(NO_PROXY)
            .followRedirects(HttpClient.Redirect.NEVER)
            // 2026-10-19（docs/55 P0-1）：JDK HttpClient 默认优先 HTTP/2；对明文 http:// 的内网
            // 通知网关会先发 h2c 升级请求，对方不支持时 body 会被推迟到升级成功，5 秒超时后
            // 全部为空 —— 表现为「邮件/短信/推送整批静默丢失」。固定为 HTTP/1.1 消除该路径。
            .version(HttpClient.Version.HTTP_1_1)
            .build();

    @Override
    public void send(DeliveryContext ctx) throws Exception {
        Map<String, Object> cfg = ctx.getConfig() == null ? Map.of() : ctx.getConfig();

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("channel", code());
        body.put("to", ctx.getTo());
        body.put("title", ctx.getTitle());
        body.put("content", ctx.getContent());
        body.put("refId", ctx.getRefId());
        // 可选键：仅当配置中存在才下发（无损携带网关侧可能需要的字段）
        putIfPresent(body, cfg, "signName");
        putIfPresent(body, cfg, "from");
        putIfPresent(body, cfg, "type");
        putIfPresent(body, cfg, "titleTemplate");

        String url = str(cfg.get("url"));
        String token = str(cfg.get("token"));
        if (!StringUtils.hasText(url)) {
            throw new IllegalStateException("通道 " + code() + " 未配置网关地址 url");
        }
        // H4：配置期已校验，发送前再判一次 —— 老配置（升级前存进的 url）也要被拦住，
        // 否则「上线前配好的内网地址」会成为绕过校验的常驻后门。
        String denyReason = cn.aios.common.security.PublicUrlGuard.check(url);
        if (denyReason != null) {
            throw new IllegalStateException("通道 " + code() + " 网关地址" + denyReason);
        }

        HttpRequest req = HttpRequest.newBuilder(URI.create(url))
                .timeout(Duration.ofSeconds(TIMEOUT_SECONDS))
                // 同上：请求级再钉一次 HTTP/1.1，避免任何 HttpClient 复用路径回退到 HTTP/2。
                .version(HttpClient.Version.HTTP_1_1)
                .header("Content-Type", "application/json")
                .header("Accept", "application/json")
                .header("Authorization", "Bearer " + (token == null ? "" : token))
                .POST(HttpRequest.BodyPublishers.ofString(
                        objectMapper.writeValueAsString(body), StandardCharsets.UTF_8))
                .build();

        HttpResponse<String> resp = http.send(req, HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
        int status = resp.statusCode();
        if (status < 200 || status >= 300) {
            // H4：上游响应体**不回显**。原实现把 body 前 200 字拼进异常，异常再经
            // last_error / 接口返回给管理员 —— 等于把内网服务/元数据的响应读出来给他看。
            // 只报状态码，正文只进 DEBUG 日志（排查够用，不外泄）。
            String bodyText = resp.body() == null ? "" : resp.body();
            if (log.isDebugEnabled()) {
                log.debug("通道 {} 网关返回 HTTP {}，body 前 200 字：{}", code(), status,
                        bodyText.length() > 200 ? bodyText.substring(0, 200) : bodyText);
            }
            throw new IllegalStateException("通道 " + code() + " 网关返回 HTTP " + status
                    + "（响应正文已省略，详见服务端 DEBUG 日志）");
        }
    }

    private static void putIfPresent(Map<String, Object> body, Map<String, Object> cfg, String key) {
        if (cfg != null && cfg.containsKey(key)) {
            body.put(key, cfg.get(key));
        }
    }

    private static String str(Object v) {
        return v == null ? null : String.valueOf(v);
    }
}
