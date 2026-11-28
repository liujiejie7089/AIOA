package cn.aios.common.security;

import java.net.InetAddress;
import java.net.URI;
import java.net.UnknownHostException;
import java.util.Locale;

/**
 * 「这个 URL 能不能由服务端去访问」的统一判定（H4 / H5，2026-11-28）。
 *
 * <p><b>为什么要有这个类</b>：通知网关、MCP 注册两处都在放用户填的 URL 出去请求，
 * 但两处都只判了字面前缀（{@code startsWith("http")}）。这挡不住
 * {@code http://127.0.0.1:8099}，更挡不住 {@code http://127.0.0.1.nip.io} ——
 * 后者字面不是 IP，**必须在 DNS 解析之后**判每个 A/AAAA 记录，才是有效防线。</p>
 *
 * <p>判定口径刻意保守但不过度：</p>
 * <ul>
 *   <li>只允许 http / https；</li>
 *   <li>{@code localhost} 及 {@code *.localhost} 直接拒绝；</li>
 *   <li>解析出的任一地址是回环 / 站点本地（10/8、172.16/12、192.168/16）/ 链路本地
 *       （169.254/16，含云元数据 169.254.169.254）/ 组播 / 任意地址，一律拒绝；</li>
 *   <li><b>解析不出来不当作违规</b>：说明它现在也连不上（例如 e2e 里的占位地址
 *       {@code https://x}），交给真正的请求去报错，别把配置校验变成「必须能解析」。</li>
 * </ul>
 *
 * <p>纯逻辑、无 Spring 依赖，便于单测。</p>
 */
public final class PublicUrlGuard {

    private PublicUrlGuard() {
    }

    /**
     * 判定 URL。
     *
     * @return {@code null} 表示放行；否则返回**面向用户的中文原因**（可直接拼进报错）
     */
    public static String check(String url) {
        if (url == null || url.isBlank()) {
            return "不能为空";
        }
        URI uri;
        try {
            uri = URI.create(url.trim());
        } catch (IllegalArgumentException e) {
            return "格式非法（" + url + "）";
        }
        String scheme = uri.getScheme();
        if (scheme == null || !("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme))) {
            return "必须以 http:// 或 https:// 开头，当前值：" + url;
        }
        String host = uri.getHost();
        if (host == null || host.isBlank()) {
            return "缺少主机名";
        }
        String h = host.toLowerCase(Locale.ROOT);
        if ("localhost".equals(h) || h.endsWith(".localhost")) {
            return "不允许指向本地主机";
        }
        try {
            for (InetAddress addr : InetAddress.getAllByName(host)) {
                if (addr.isLoopbackAddress() || addr.isSiteLocalAddress()
                        || addr.isLinkLocalAddress() || addr.isAnyLocalAddress()
                        || addr.isMulticastAddress()) {
                    return "不允许指向内网 / 回环 / 链路本地地址（" + h + " 解析为 "
                            + addr.getHostAddress() + "）";
                }
            }
        } catch (UnknownHostException e) {
            // 解析不出来 ⇒ 现在也访问不到，交给真实请求去失败
            return null;
        }
        return null;
    }
}
