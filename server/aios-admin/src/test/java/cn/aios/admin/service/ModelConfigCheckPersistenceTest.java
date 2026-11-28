package cn.aios.admin.service;

import cn.aios.admin.entity.ModelConfig;
import cn.aios.admin.mapper.ModelConfigMapper;
import cn.aios.admin.mapper.ModelConfigSnapshotMapper;
import cn.aios.admin.support.ModelKeyCodec;
import cn.aios.security.ServiceTokenProvider;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.mockito.Mockito;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * V117：校验结果必须落库并随管理端视图返回。
 *
 * <p>用 echo（内部模型）做判据：它不依赖 agent HTTP，单测稳定；
 * 真正的外网校验与用户端置顶由 scripts/_verify_verified_model_first.py 真机验收。</p>
 */
class ModelConfigCheckPersistenceTest {

    @Test
    void checkPersistsVerifiedStateAndViewExposesIt() {
        ModelConfig cfg = new ModelConfig();
        cfg.setId(7L);
        cfg.setProviderKey("echo");
        cfg.setName("回声");
        cfg.setBaseUrl("internal://echo");
        cfg.setEnabled(true);
        cfg.setSort(100);

        ModelConfigMapper mapper = Mockito.mock(ModelConfigMapper.class);
        Mockito.when(mapper.selectOne(Mockito.any())).thenReturn(cfg);
        ModelConfigService service = new ModelConfigService(
                mapper,
                Mockito.mock(ModelConfigSnapshotMapper.class),
                new ObjectMapper(),
                Mockito.mock(ModelKeyCodec.class),
                Mockito.mock(ServiceTokenProvider.class));

        ModelConfigService.CheckResult result = service.check("echo");
        assertTrue(result.ok());

        ArgumentCaptor<ModelConfig> cap = ArgumentCaptor.forClass(ModelConfig.class);
        Mockito.verify(mapper).updateById(cap.capture());
        ModelConfig saved = cap.getValue();
        assertEquals(Boolean.TRUE, saved.getLastCheckOk());
        assertNotNull(saved.getLastCheckAt());
        assertEquals(0L, saved.getLastCheckLatencyMs());
        assertTrue(saved.getLastCheckMessage().contains("本地兜底"));

        ModelConfigView view = ModelConfigView.of(saved, null, ModelConfigView.SOURCE_NONE);
        assertEquals(Boolean.TRUE, view.lastCheckOk());
        assertNotNull(view.lastCheckAt());
        assertEquals(0L, view.lastCheckLatencyMs());
    }
}
