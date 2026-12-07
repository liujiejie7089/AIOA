package cn.aios.resource.connector.service;

import cn.aios.resource.connector.mapper.ConnectorAccessGrantLogMapper;
import cn.aios.resource.connector.mapper.ConnectorAllowedTenantMapper;
import cn.aios.resource.connector.mapper.ConnectorDefMapper;
import cn.aios.resource.connector.mapper.ConnectorTenantAccessMapper;
import cn.aios.resource.connector.mcp.mapper.McpToolAuditMapper;
import cn.aios.security.AuthUser;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.core.env.Environment;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * H1（full-audit-2026-12-07）：已知受控连接器的平台定义行被停用/删除时必须 fail-closed。
 *
 * <p>旧实现 `findDef()` 只认 ACTIVE 行，返回 null 时 `requiresTenantAccess()` 返回 false，
 * decide() 直接放行 —— RESTRICTED 的平台白名单、租户启用、机构、用户四层闸门全被跳过。
 * 这里用「ACTIVE 查不到 + 非 ACTIVE 行存在」精确复现该场景。</p>
 */
@DisplayName("连接器准入：平台定义非 ACTIVE 时必须拒绝")
class ConnectorTenantAccessFailClosedTest {

    private ConnectorTenantAccessService service(ConnectorDefMapper defMapper) {
        return new ConnectorTenantAccessService(
                mock(ConnectorTenantAccessMapper.class), defMapper,
                mock(ConnectorAllowedTenantMapper.class), mock(McpToolAuditMapper.class),
                mock(ConnectorAccessGrantLogMapper.class), mock(Environment.class));
    }

    private AuthUser user() {
        return AuthUser.builder().userId(7L).tenantId(5L).username("tester").build();
    }

    @Test
    @DisplayName("平台行被停用：decide 必须 deny，不能当 OPEN 放行")
    void disabledPlatformDefIsDenied() {
        ConnectorDefMapper defMapper = mock(ConnectorDefMapper.class);
        // 只看 ACTIVE 的 findDef 返回空；不限状态的计数 > 0 ⇒ 已知连接器被停用
        when(defMapper.selectOne(any())).thenReturn(null);
        when(defMapper.selectCount(any())).thenReturn(1L);

        var decision = service(defMapper).decide(user(), "scfy", "mcp__scfy__shop_table");

        assertFalse(decision.ok(), "平台行停用却放行 = 四层闸门全绕过");
        assertTrue(decision.reason() != null && decision.reason().contains("平台配置不可用"),
                decision.reason());
    }

    @Test
    @DisplayName("平台行被停用：tenantReady 也必须 ready=false")
    void disabledPlatformDefNotReady() {
        ConnectorDefMapper defMapper = mock(ConnectorDefMapper.class);
        when(defMapper.selectOne(any())).thenReturn(null);
        when(defMapper.selectCount(any())).thenReturn(1L);

        var ready = service(defMapper).tenantReady("scfy", 5L);

        assertFalse(ready.ready(), "manifest/usableForAgent 走 tenantReady，口径必须与 decide 一致");
    }

    @Test
    @DisplayName("完全未知 code 仍按 OPEN 兼容，不因 fail-closed 误锁新连接器")
    void unknownCodeStillOpen() {
        ConnectorDefMapper defMapper = mock(ConnectorDefMapper.class);
        when(defMapper.selectOne(any())).thenReturn(null);
        when(defMapper.selectCount(any())).thenReturn(0L);

        var decision = service(defMapper).decide(user(), "brand_new_connector", "any_tool");

        assertTrue(decision.ok(), "未知连接器应沿用历史 OPEN 行为");
    }
}
