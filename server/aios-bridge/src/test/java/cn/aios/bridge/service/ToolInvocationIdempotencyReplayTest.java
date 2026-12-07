package cn.aios.bridge.service;

import cn.aios.bridge.entity.ToolDefinition;
import cn.aios.bridge.entity.ToolInvocationLog;
import cn.aios.bridge.entity.ToolSystem;
import cn.aios.bridge.mapper.ToolInvocationLogMapper;
import cn.aios.bridge.support.ToolApprovalGateway;
import cn.aios.security.AuthUser;
import cn.aios.tool.sdk.LocalToolRegistry;
import com.baomidou.mybatisplus.core.MybatisConfiguration;
import com.baomidou.mybatisplus.core.metadata.TableInfoHelper;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.ibatis.builder.MapperBuilderAssistant;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.beans.factory.ObjectProvider;

import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * H2（full-audit-2026-12-07）：幂等闸门只能回放「成功 + 有结果 + 同用户」的首次调用。
 *
 * <p>旧判据只排除 PENDING_APPROVAL：被拒/失败行也被当成功回放（data=null 或错误体被当数据），
 * 且 findByIdem 不含 userId，同租户后到用户能拿到先到用户的完整业务数据。
 * 这里逐条锁定回放判据，另外验证被拒行不写幂等键（避免永久毒化 key）。</p>
 */
@DisplayName("工具幂等：失败/跨用户不得回放，拒绝行不占幂等键")
class ToolInvocationIdempotencyReplayTest {

    /** 纯 Mockito 场景没有 MyBatis 容器，LambdaUpdateWrapper 需要先手工建实体元数据缓存。 */
    @BeforeAll
    static void initTableInfo() {
        TableInfoHelper.initTableInfo(
                new MapperBuilderAssistant(new MybatisConfiguration(), ""),
                ToolInvocationLog.class);
    }

    private static AuthUser user() {
        return AuthUser.builder().userId(7L).tenantId(1L).build();
    }

    private static ToolDefinition def() {
        ToolDefinition d = new ToolDefinition();
        d.setToolCode("demo_tool");
        d.setVersion("1");
        d.setEndpoint("https://example.invalid/echo");
        d.setIdempotencyRequired(true);
        d.setRequiresApproval(false);
        return d;
    }

    @SuppressWarnings("unchecked")
    private static ToolInvocationService service(ToolInvocationLogMapper logMapper,
                                                  ToolDispatcher dispatcher,
                                                  ToolPermissionService permission) {
        ToolRegistryService registry = mock(ToolRegistryService.class);
        when(registry.resolve(anyLong(), eq("demo_tool"), any()))
                .thenReturn(new ToolRegistryService.Resolved(
                        def(), mock(ToolSystem.class)));
        when(dispatcher.call(any(), any(), any()))
                .thenReturn(new ToolDispatcher.Outcome(200, "{\"v\":2}", 5L, null));
        when(dispatcher.extract(anyString(), any())).thenReturn("{\"v\":2}");
        ObjectProvider<ToolApprovalGateway> gateway = mock(ObjectProvider.class);
        return new ToolInvocationService(registry, permission, dispatcher, logMapper,
                gateway, mock(LocalToolRegistry.class), new ObjectMapper());
    }

    private static ToolInvocationLog previous() {
        ToolInvocationLog p = new ToolInvocationLog();
        p.setId(11L);
        p.setTenantId(1L);
        p.setUserId(7L);
        p.setResultBody("{\"v\":1}");
        p.setErrorCode(null);
        p.setHttpStatus(200);
        return p;
    }

    private static ToolInvocationLogMapper logMapperWith(ToolInvocationLog prev) {
        ToolInvocationLogMapper m = mock(ToolInvocationLogMapper.class);
        when(m.selectList(any())).thenReturn(List.of(prev));
        return m;
    }

    private static ToolPermissionService allowAll() {
        ToolPermissionService p = mock(ToolPermissionService.class);
        when(p.check(anyLong(), anyString(), any()))
                .thenReturn(ToolPermissionService.Decision.allow("ok"));
        return p;
    }

    @Test
    @DisplayName("首次调用失败：同 key 重试必须真实执行，不得回放成成功")
    void failedRowIsNotReplayed() {
        ToolInvocationLog prev = previous();
        prev.setErrorCode("NETWORK_ERROR");
        prev.setResultBody(null);
        ToolDispatcher dispatcher = mock(ToolDispatcher.class);
        ToolInvocationService svc = service(logMapperWith(prev), dispatcher, allowAll());

        Map<String, Object> out = svc.invoke("demo_tool", "1", "run1", Map.of(), "k1", user());

        assertEquals("OK", out.get("status"), "失败行被当成功回放");
        verify(dispatcher).call(any(), any(), any());
    }

    @Test
    @DisplayName("同租户跨用户同 key：不得回放他人结果")
    void otherUsersRowIsNotReplayed() {
        ToolInvocationLog prev = previous();
        prev.setUserId(8L);
        ToolDispatcher dispatcher = mock(ToolDispatcher.class);
        ToolInvocationService svc = service(logMapperWith(prev), dispatcher, allowAll());

        Map<String, Object> out = svc.invoke("demo_tool", "1", "run1", Map.of(), "k1", user());

        assertEquals("OK", out.get("status"), "跨用户拿到了他人的业务数据");
        verify(dispatcher).call(any(), any(), any());
    }

    @Test
    @DisplayName("成功且同用户：仍按幂等语义回放，不重复触发外部调用")
    void successfulRowStillReplayed() {
        ToolInvocationLog prev = previous();
        ToolDispatcher dispatcher = mock(ToolDispatcher.class);
        ToolInvocationService svc = service(logMapperWith(prev), dispatcher, allowAll());

        Map<String, Object> out = svc.invoke("demo_tool", "1", "run1", Map.of(), "k1", user());

        assertEquals("DEDUPED", out.get("status"));
        verify(dispatcher, never()).call(any(), any(), any());
    }

    @Test
    @DisplayName("权限被拒：审计行不得写幂等键（否则 key 被永久毒化）")
    void deniedRowDoesNotClaimIdempotencyKey() {
        ToolInvocationLogMapper logMapper = mock(ToolInvocationLogMapper.class);
        ToolPermissionService permission = mock(ToolPermissionService.class);
        when(permission.check(anyLong(), anyString(), any()))
                .thenReturn(ToolPermissionService.Decision.deny("无权限"));
        ToolInvocationService svc = service(logMapper, mock(ToolDispatcher.class), permission);

        Map<String, Object> out = svc.invoke("demo_tool", "1", "run1", Map.of(), "k1", user());

        assertEquals("DENIED", out.get("status"));
        ArgumentCaptor<ToolInvocationLog> cap = ArgumentCaptor.forClass(ToolInvocationLog.class);
        verify(logMapper).insert(cap.capture());
        assertNull(cap.getValue().getIdempotencyKey(), "被拒行占位 ⇒ 权限恢复后重试永远拿不到数据");
    }
}
