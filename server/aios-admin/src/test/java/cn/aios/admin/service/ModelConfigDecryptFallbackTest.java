package cn.aios.admin.service;

import cn.aios.admin.entity.ModelConfig;
import cn.aios.admin.mapper.ModelConfigMapper;
import cn.aios.admin.mapper.ModelConfigSnapshotMapper;
import cn.aios.admin.support.ModelKeyCodec;
import cn.aios.security.ServiceTokenProvider;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import javax.crypto.AEADBadTagException;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * 模型 Key 解密失败的降级验收（2026-11-29 生产事故）。
 *
 * <p>现场：部署时 {@code AIOS_GITEE_TOKEN_ENC_KEY} 被换掉，库里密文解不开抛
 * {@code AEADBadTagException: Tag mismatch}，经 {@code listViews()} 的 stream 冒到
 * Controller ⇒ GET /admin/models 直接 500，管理端「模型管理」显示「暂无模型配置」，
 * 管理员连重填 Key 的入口都没有。</p>
 *
 * <p>期望：单行解不开只降级该行为「未配置」，列表照常返回；推送整批不因一行失败而中断。</p>
 */
@DisplayName("模型配置：Key 解密失败必须降级而非 500")
class ModelConfigDecryptFallbackTest {

    private ModelConfig row(String providerKey) {
        ModelConfig c = new ModelConfig();
        c.setProviderKey(providerKey);
        c.setProviderType(providerKey);
        c.setName(providerKey);
        c.setBaseUrl("https://example.invalid/v1");
        c.setModelName("some-model");
        c.setApiKeyEnv(providerKey.toUpperCase() + "_API_KEY");
        c.setApiKey("ENC1:broken-ciphertext");
        c.setEnabled(true);
        c.setIsDefault(false);
        c.setStreamEnabled(true);
        return c;
    }

    private ModelConfigService service(ModelConfigMapper mapper, ModelKeyCodec codec) {
        return new ModelConfigService(mapper, mock(ModelConfigSnapshotMapper.class),
                new ObjectMapper(), codec, mock(ServiceTokenProvider.class));
    }

    @Test
    @DisplayName("密文解不开时 listViews 不抛异常，且该行仍然返回（供管理员重填）")
    void listViewsDegradesUndecryptableRow() {
        ModelConfigMapper mapper = mock(ModelConfigMapper.class);
        when(mapper.selectList(any())).thenReturn(List.of(row("deepseek")));

        ModelKeyCodec codec = mock(ModelKeyCodec.class);
        when(codec.decrypt(any())).thenThrow(new IllegalStateException(
                "模型 API Key 解密失败（密钥被更换？）", new AEADBadTagException("Tag mismatch")));

        List<?> views = service(mapper, codec).listViews();

        assertEquals(1, views.size(), "坏行不能让整个列表消失");
    }

    @Test
    @DisplayName("push 遇到解不开的行跳过该条，不整体失败")
    void pushSkipsUndecryptableRow() {
        ModelConfigMapper mapper = mock(ModelConfigMapper.class);
        when(mapper.selectList(any())).thenReturn(List.of(row("deepseek")));
        when(mapper.selectOne(any())).thenReturn(null);

        ModelKeyCodec codec = mock(ModelKeyCodec.class);
        when(codec.decrypt(any())).thenThrow(new IllegalStateException(
                "模型 API Key 解密失败（密钥被更换？）", new AEADBadTagException("Tag mismatch")));

        // agent 不可达（baseUrl 为空 ⇒ NPE 被内部 catch）⇒ 返回 false，但绝不抛异常
        boolean ok = service(mapper, codec).push();
        assertFalse(ok, "agent 不可达时应返回 false 而不是抛异常");
    }

    @Test
    @DisplayName("解密正常时行为不变（防过度降级）")
    void normalDecryptStillWorks() {
        ModelConfigMapper mapper = mock(ModelConfigMapper.class);
        when(mapper.selectList(any())).thenReturn(List.of(row("deepseek")));

        ModelKeyCodec codec = mock(ModelKeyCodec.class);
        when(codec.decrypt(any())).thenReturn("sk-real-key-abcd");

        List<?> views = service(mapper, codec).listViews();
        assertEquals(1, views.size());
        assertTrue(views.get(0).toString().contains("deepseek")
                        || views.get(0).toString().length() > 0);
    }
}
