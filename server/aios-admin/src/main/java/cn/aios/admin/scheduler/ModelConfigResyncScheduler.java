package cn.aios.admin.scheduler;

import cn.aios.admin.service.ModelConfigService;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/**
 * agent 重启后自动补推模型配置（2026-11-28，思考模式无思维链的真正根因）。
 *
 * <p>管理端保存模型配置时会推一次给 agent，但那是**进程内存**里的注册表：
 * agent 一重启就退回内置 echo + .env。2026-11-28 现场就是重启 agent 后
 * 「思考模式打开却没有 think.delta」—— 库里的 deepseek-reasoner 还在，
 * 但 agent 认为它 unknown，请求点名后回落到默认 qwen-plus（不产 reasoning_content）。
 * 原来要人肉去管理端点「补推」，用户不可能知道；这里定时核对，缺了就补。</p>
 *
 * <p>核对本身只是两次内网 HTTP GET（agent /internal/v1/models），且
 * {@link ModelConfigService#ensureAgentSynced()} 在一致时直接返回，不推、不刷日志。</p>
 */
@Slf4j
@Component
@RequiredArgsConstructor
public class ModelConfigResyncScheduler {

    private final ModelConfigService modelConfigService;

    @Scheduled(initialDelayString = "${aios.model.resync-initial-delay-ms:20000}",
            fixedDelayString = "${aios.model.resync-delay-ms:60000}")
    public void resyncIfNeeded() {
        try {
            modelConfigService.ensureAgentSynced();
        } catch (Exception e) {
            // 定时兜底不能因为 agent 暂时下线就刷堆栈：下一次照常重试
            log.debug("model config resync skipped: {}", e.getMessage());
        }
    }
}
