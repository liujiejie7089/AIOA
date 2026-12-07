package cn.aios.admin.service;

import cn.aios.admin.entity.ModelConfigSnapshot;
import cn.aios.admin.mapper.ModelConfigMapper;
import cn.aios.admin.mapper.ModelConfigSnapshotMapper;
import cn.aios.admin.support.ModelKeyCodec;
import cn.aios.security.ServiceTokenProvider;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionStatus;

import java.io.OutputStream;
import java.lang.reflect.Field;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * M6（full-audit-2026-12-07）：回滚必须先提交数据库事务，再推送 agent。
 *
 * <p>旧实现把 push() 放在 {@code @Transactional} 方法内部，apply 成功但事务提交失败时
 * agent 已切新配置、库还停在旧配置。改成编程式事务后，本测试用一个本地 HTTP 端点
 * 假装 agent，在收到 apply 的瞬间读「事务是否已 commit」——精确锁定顺序，
 * 而不是只检查方法上有没有注解。
 */
@DisplayName("模型配置回滚：事务提交后才推送 agent")
class ModelConfigRollbackTxTest {

    @Test
    @DisplayName("apply 请求到达时数据库事务必须已经 commit")
    void pushHappensAfterCommit() throws Exception {
        AtomicBoolean committed = new AtomicBoolean(false);
        AtomicReference<Boolean> committedAtPush = new AtomicReference<>(null);

        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/internal/v1/models/apply", ex -> {
            committedAtPush.set(committed.get());
            byte[] body = "{\"rejected\":[]}".getBytes(StandardCharsets.UTF_8);
            ex.sendResponseHeaders(200, body.length);
            try (OutputStream os = ex.getResponseBody()) {
                os.write(body);
            }
        });
        server.start();
        try {
            ModelConfigMapper mapper = mock(ModelConfigMapper.class);
            ModelConfigSnapshotMapper snapshotMapper = mock(ModelConfigSnapshotMapper.class);
            when(mapper.selectList(any())).thenReturn(List.of());
            ModelConfigSnapshot snap = new ModelConfigSnapshot();
            snap.setSnapshotJson("[]");
            when(snapshotMapper.selectById(1L)).thenReturn(snap);

            PlatformTransactionManager tm = mock(PlatformTransactionManager.class);
            TransactionStatus status = mock(TransactionStatus.class);
            when(tm.getTransaction(any())).thenReturn(status);
            doAnswer(inv -> {
                committed.set(true);
                return null;
            }).when(tm).commit(any());

            ModelConfigService service = new ModelConfigService(
                    mapper, snapshotMapper, new ObjectMapper(),
                    mock(ModelKeyCodec.class), mock(ServiceTokenProvider.class));
            service.setTransactionManager(tm);
            Field baseUrl = ModelConfigService.class.getDeclaredField("agentBaseUrl");
            baseUrl.setAccessible(true);
            baseUrl.set(service, "http://127.0.0.1:" + server.getAddress().getPort());

            Map<String, Object> out = service.rollback(1L, 7L);

            assertNotNull(committedAtPush.get(), "agent 必须收到 apply 请求");
            assertTrue(committedAtPush.get(), "apply 到达时事务尚未 commit —— 库-内存漂移风险仍在");
            verify(tm).commit(status);
            assertEquals(Boolean.TRUE, out.get("synced"));
            assertEquals(0, out.get("restored"));
        } finally {
            server.stop(0);
        }
    }
}
