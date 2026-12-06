package cn.aios.boot.web;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.LinkedHashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 入口前缀纯规则的单测。
 *
 * <p>为什么这些规则要单独测：它们是「接口能不能登录」的唯一判据。
 * {@code stripApiPrefix} 少剥一个字符 → 控制器全部 404；多剥/误剥 → 既有 {@code /api/**} 调用方被改写。
 * 前者会立刻被发现，后者是静默的（现象是「某些老脚本偶发 404」，很难联想到前缀），所以边界必须钉死。</p>
 */
class AiosPathPrefixSupportTest {

    @Test
    @DisplayName("前缀归一化：补前导斜杠、去尾斜杠；空与 '/' 视为不启用")
    void normalizePrefix() {
        assertEquals("", AiosPathPrefixSupport.normalizePrefix(null));
        assertEquals("", AiosPathPrefixSupport.normalizePrefix(""));
        assertEquals("", AiosPathPrefixSupport.normalizePrefix("   "));
        assertEquals("", AiosPathPrefixSupport.normalizePrefix("/"));
        assertEquals("/aios", AiosPathPrefixSupport.normalizePrefix("/aios"));
        assertEquals("/aios", AiosPathPrefixSupport.normalizePrefix("aios"));
        assertEquals("/aios", AiosPathPrefixSupport.normalizePrefix("  /aios/  "));
        assertEquals("/aios", AiosPathPrefixSupport.normalizePrefix("/aios///"));
    }

    @Test
    @DisplayName("剥离：/aios/api/** → /api/**，其余一律不剥")
    void stripApiPrefix() {
        Map<String, String> shouldStrip = new LinkedHashMap<>();
        shouldStrip.put("/aios/api/v1/auth/login", "/api/v1/auth/login");
        shouldStrip.put("/aios/api/v1/experts", "/api/v1/experts");
        shouldStrip.put("/aios/api", "/api");
        shouldStrip.put("/aios/api/", "/api/");

        shouldStrip.forEach((uri, expected) ->
                assertEquals(expected, AiosPathPrefixSupport.stripApiPrefix(uri, "/aios"), uri));

        // 不应剥离：既有根路径形态、非 /api 段、以及「前缀只是开头碰巧一样」
        String[] untouched = {
                "/api/v1/auth/login",
                "/api",
                "/aios/h5/index.html",
                "/aios/web/assets/a.js",
                "/aiosx/api/v1/x",
                "/aios/apitest",
                "/aios",
                "/actuator/health",
                null,
                ""
        };
        for (String uri : untouched) {
            assertNull(AiosPathPrefixSupport.stripApiPrefix(uri, "/aios"), String.valueOf(uri));
        }
    }

    @Test
    @DisplayName("剥离：前缀写法宽松（无前导斜杠 / 带尾斜杠）结果一致；前缀为空则不剥")
    void stripApiPrefixPrefixVariants() {
        assertEquals("/api/v1/x", AiosPathPrefixSupport.stripApiPrefix("/aios/api/v1/x", "aios"));
        assertEquals("/api/v1/x", AiosPathPrefixSupport.stripApiPrefix("/aios/api/v1/x", "/aios/"));
        assertEquals("/api/v1/x", AiosPathPrefixSupport.stripApiPrefix("/aios/api/v1/x", "  /aios  "));
        assertNull(AiosPathPrefixSupport.stripApiPrefix("/aios/api/v1/x", ""));
        assertNull(AiosPathPrefixSupport.stripApiPrefix("/aios/api/v1/x", "/"));
    }

    @Test
    @DisplayName("扩展名：取末段最后一个点之后，小写；无扩展名/末段是目录名则为空")
    void extensionOf() {
        assertEquals("js", AiosPathPrefixSupport.extensionOf("assets/index-Bx.js"));
        assertEquals("js", AiosPathPrefixSupport.extensionOf("assets/index-Bx.JS"));
        assertEquals("css", AiosPathPrefixSupport.extensionOf("a.css"));
        assertEquals("", AiosPathPrefixSupport.extensionOf("org-structure"));
        assertEquals("", AiosPathPrefixSupport.extensionOf(""));
        assertEquals("", AiosPathPrefixSupport.extensionOf(null));
        // 末段是目录名（点出现在前一段）⇒ 不算扩展名，否则子应用名里的点会被误判成文件
        assertEquals("", AiosPathPrefixSupport.extensionOf("subapps/demo.v2/detail"));
        // 以点结尾视为无扩展名（不是「扩展名为空字符串」的文件）
        assertEquals("", AiosPathPrefixSupport.extensionOf("weird."));
    }

    @Test
    @DisplayName("静态白名单：只放行「带白名单扩展名」的文件；开发件与无扩展名裸文件一律拦")
    void allowedStaticExtensions() {
        String[] allowed = {"index.html", "assets/a.js", "assets/a.css", "a.svg", "a.woff2",
                "a.png", "a.json", "a.txt", "favicon.ico"};
        for (String p : allowed) {
            assertTrue(AiosPathPrefixSupport.isAllowedStaticExtension(p), p);
        }
        // 静态目录是 permitAll 的：这些一旦落到目录里被托管，等于对外公开。
        // 注意最后一组是**无扩展名的裸文件** —— 只按扩展名白名单会漏掉它们（首版就漏了）。
        String[] denied = {"serve.py", "deploy.sh", "App.java", "a.exe", "a.dll", "conf.env",
                "id_rsa", "Makefile", "VERSION", ".env"};
        for (String p : denied) {
            assertFalse(AiosPathPrefixSupport.isAllowedStaticExtension(p), p);
        }
        // 目录/前端路由（无扩展名）不是「文件」，由 SPA 回退分支处理，不参与本判定
        assertFalse(AiosPathPrefixSupport.isAllowedStaticExtension("subapps/demo-ticket"));
        assertFalse(AiosPathPrefixSupport.isAllowedStaticExtension(""));
    }

    @Test
    @DisplayName("SPA 回退判据：末段无扩展名才允许回退，拼错的 .js 必须 404")
    void shouldFallbackToIndex() {
        String[] fallback = {"", "/", "org-structure", "subapps/demo-ticket", "subapps/demo-ticket/",
                "a/b/c"};
        for (String p : fallback) {
            assertTrue(AiosPathPrefixSupport.shouldFallbackToIndex(p), p);
        }
        String[] noFallback = {"assets/a.js", "nope.js", "a.css", "a.png", "subapps/x/app.js"};
        for (String p : noFallback) {
            assertFalse(AiosPathPrefixSupport.shouldFallbackToIndex(p), p);
        }
    }

    @Test
    @DisplayName("静态入口裸路径必须 302 补斜杠（否则相对路径素材全断）")
    void staticEntryRedirect() {
        // 该重定向的两种形态
        assertEquals("/aios/h5/", AiosPathPrefixSupport.staticEntryRedirect("/aios/h5", "/aios"));
        assertEquals("/aios/web/", AiosPathPrefixSupport.staticEntryRedirect("/aios/web", "/aios"));
        // 前缀写法放宽（无前导斜杠 / 带尾斜杠）
        assertEquals("/aios/h5/", AiosPathPrefixSupport.staticEntryRedirect("/aios/h5", "aios/"));
        // 已带斜杠、深链、真实文件、同前缀的其它路径：一律不动
        String[] untouched = {
                "/aios/h5/", "/aios/h5/index.html", "/aios/h5/assets/feiyi-panda.webp",
                "/aios/web/", "/aios/web/org-structure", "/aios/h5x", "/aios/api/v1/x",
                "/api/v1/x", "/"
        };
        for (String u : untouched) {
            assertNull(AiosPathPrefixSupport.staticEntryRedirect(u, "/aios"), u);
        }
        // 前缀未启用（空）时不做任何重定向
        assertNull(AiosPathPrefixSupport.staticEntryRedirect("/aios/h5", "/"));
        assertNull(AiosPathPrefixSupport.staticEntryRedirect("/aios/h5", null));
    }
}
