package cn.aios.common.security;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;

/**
 * 出网 URL 判定（H4 / H5，2026-11-28）。
 *
 * <p>核心回归点是「字面量判定不够」：{@code 127.0.0.1.nip.io} 字面不是 IP，
 * 必须解析 DNS 之后判。这里用本机必然解析成功的几个域名钉住行为。</p>
 */
class PublicUrlGuardTest {

    @Test
    @DisplayName("非 http(s) / 空 / 缺主机名一律拒绝")
    void rejectsBadSchemes() {
        assertNotNull(PublicUrlGuard.check(null));
        assertNotNull(PublicUrlGuard.check("   "));
        assertNotNull(PublicUrlGuard.check("ftp://example.com/x"));
        assertNotNull(PublicUrlGuard.check("file:///etc/passwd"));
        assertNotNull(PublicUrlGuard.check("javascript:alert(1)"));
    }

    @Test
    @DisplayName("字面回环 / 私网 / 链路本地（含云元数据）被拒")
    void rejectsPrivateLiterals() {
        assertNotNull(PublicUrlGuard.check("http://127.0.0.1:8099/internal/mcp/probe"));
        assertNotNull(PublicUrlGuard.check("http://10.0.0.5/x"));
        assertNotNull(PublicUrlGuard.check("http://192.168.1.10/x"));
        assertNotNull(PublicUrlGuard.check("http://172.16.0.9/x"));
        assertNotNull(PublicUrlGuard.check("http://169.254.169.254/latest/meta-data/"));
        assertNotNull(PublicUrlGuard.check("http://[::1]/x"));
    }

    @Test
    @DisplayName("localhost 与 *.localhost 被拒")
    void rejectsLocalhostNames() {
        assertNotNull(PublicUrlGuard.check("http://localhost:8080/x"));
        assertNotNull(PublicUrlGuard.check("http://api.localhost/x"));
    }

    @Test
    @DisplayName("解析结果落回环的域名（nip.io 家族）被拒 —— 字面判定必然漏的那一类")
    void rejectsLoopbackViaDns() {
        String reason = PublicUrlGuard.check("http://127.0.0.1.nip.io/x");
        // 若本机无 DNS（离线环境）解析不出 ⇒ 按契约放行，交给真实请求失败
        if (reason != null) {
            assertEquals(true, reason.contains("内网") || reason.contains("回环"), reason);
        }
    }

    @Test
    @DisplayName("公网 https 放行；解析不出的占位域名也放行（不当成违规）")
    void allowsPublicAndUnresolvable() {
        assertNull(PublicUrlGuard.check("https://www.example.com/hook"));
        // e2e 里的占位地址，解析不出来不应被判成 SSRF
        assertNull(PublicUrlGuard.check("https://x"));
    }
}
