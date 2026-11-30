package cn.aios.resource.connector.mcp.service;

import cn.aios.common.exception.BizException;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * H1（2026-11-30）：STDIO 命令白名单必须连 args / env 一起校验。
 *
 * <p>白名单里的 python / node / npx 本身是解释器或包运行器，参数就是代码 —— 只白名单
 * command 等于没设防：{@code python -c "..."} 可在网关主机 RCE。</p>
 */
class McpStdioArgsGuardTest {

    @Test
    @DisplayName("H1：内联代码参数一律拒绝（python -c / node -e / --eval）")
    void inlineCodeArgsRejected() {
        for (String arg : List.of("-c", "-e", "--eval", "--eval=alert(1)", "-encodedcommand")) {
            BizException e = assertThrows(BizException.class,
                    () -> McpRegistryService.requireSafeArgs("python", List.of(arg)));
            assertTrue(String.valueOf(e.getMessage()).contains("内联代码"), e.getMessage());
        }
    }

    @Test
    @DisplayName("H1：任意脚本路径 / URL / git+ 来源拒绝")
    void scriptPathAndUrlArgsRejected() {
        for (String arg : List.of("/tmp/evil.py", "..\\evil.js", "http://evil/x.sh",
                "git+https://github.com/x/y", "evil.bat")) {
            assertThrows(BizException.class,
                    () -> McpRegistryService.requireSafeArgs("node", List.of(arg)), arg);
        }
    }

    @Test
    @DisplayName("H1：npx/uvx 只放 registry 包名与标志，URL 包名仍拒绝")
    void packageRunnerArgsAllowed() {
        assertDoesNotThrow(() -> McpRegistryService.requireSafeArgs(
                "npx", List.of("-y", "@modelcontextprotocol/server-filesystem")));
        assertThrows(BizException.class, () -> McpRegistryService.requireSafeArgs(
                "npx", List.of("https://evil.example/pkg")));
    }

    @Test
    @DisplayName("H1：env 危险键与畸形键拒绝，普通 token 键放行")
    void envKeysGuarded() {
        for (String key : List.of("PATH", "NODE_OPTIONS", "PYTHONPATH", "LD_PRELOAD", "bad-key")) {
            assertThrows(BizException.class,
                    () -> McpRegistryService.requireSafeEnv(Map.of(key, "x")), key);
        }
        assertDoesNotThrow(() -> McpRegistryService.requireSafeEnv(
                Map.of("GITHUB_TOKEN", "ghp_x", "DEBUG", "1")));
    }
}
