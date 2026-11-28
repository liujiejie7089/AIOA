package cn.aios.chat.config;

import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.client.reactive.ReactorClientHttpConnector;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.netty.http.client.HttpClient;

import java.time.Duration;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;

@Configuration
@EnableConfigurationProperties(AgentProperties.class)
public class ChatConfig {

    @Bean
    public WebClient agentWebClient(WebClient.Builder builder, AgentProperties properties) {
        // 不显式设置时 Reactor Netty 的 responseTimeout 是 30s：agent → Java 方向没有心跳，
        // 长推理中间 30s 无帧会被误判成断流（AGENT_STREAM_ERROR）。详见 AgentProperties 注释。
        long seconds = Math.max(1L, properties.getResponseTimeoutSeconds());
        HttpClient httpClient = HttpClient.create().responseTimeout(Duration.ofSeconds(seconds));
        return builder.baseUrl(properties.getBaseUrl())
                .clientConnector(new ReactorClientHttpConnector(httpClient))
                .build();
    }

    @Bean(destroyMethod = "shutdown")
    public ScheduledExecutorService sseHeartbeatExecutor() {
        return Executors.newSingleThreadScheduledExecutor(runnable -> {
            Thread thread = new Thread(runnable, "aios-sse-heartbeat");
            thread.setDaemon(true);
            return thread;
        });
    }
}
