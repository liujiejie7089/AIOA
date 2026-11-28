package cn.aios.chat.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;

/**
 * Python agent 服务配置（aios.agent.*）。
 */
@Data
@ConfigurationProperties(prefix = "aios.agent")
public class AgentProperties {

    /** Python agent 基址。 */
    private String baseUrl = "http://localhost:8000";

    /** SSE 心跳间隔（秒）：Java → 浏览器方向。 */
    private long heartbeatSeconds = 15L;

    /**
     * Java 读 agent SSE 流的响应超时（秒）。
     *
     * <p>默认 30s（Reactor Netty 缺省值）对长推理不够：agent → Java 方向**没有心跳**，
     * 一次「思考 + 多轮工具调用 + delivery 补齐重跑」中间可能超过 30s 没有任何帧，
     * WebClient 会以 TimeoutException 终止 Flux，RunService 随即下发 AGENT_STREAM_ERROR，
     * 界面表现为「思考已完成，但正文生成中断」。Java → 浏览器的心跳救不了这段。</p>
     *
     * <p>300s 足够覆盖一次正常长轮次，同时仍能在 agent 真挂住时收敛，不会无限等待。
     * 生产可用 AIOS_AGENT_RESPONSE_TIMEOUT_SECONDS 覆盖。</p>
     */
    private long responseTimeoutSeconds = 300L;
}
