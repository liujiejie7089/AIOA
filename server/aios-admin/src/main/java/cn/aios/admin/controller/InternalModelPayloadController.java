package cn.aios.admin.controller;

import cn.aios.admin.service.ModelConfigService;
import cn.aios.common.resp.ApiResponse;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;

/**
 * 供 agent 启动时主动拉取模型配置的服务间接口。
 *
 * <p>为什么需要它：模型配置一直是 Java **推**给 agent（{@code /internal/v1/models/apply}），
 * agent 自己不会来要。2026-12-05 真机实测：agent 22:27:11 启动，Java 22:27:34 才推 ——
 * 这 23 秒窗口里的请求全部跑在 agent/.env 的默认值上（DEEPSEEK_MODEL=deepseek-chat），
 * 直接后果是「深度思考」拿不到 reasoning_content、管理端配的模型名不生效。
 * 生产上 agent 崩溃自愈 / 滚动重启时同样会踩到。
 *
 * <p>现在 agent 启动时先拉一次本接口，再接受后续推送，两条路径共用同一个
 * {@link ModelConfigService#agentPayload()}，口径不会分叉。
 *
 * <p>鉴权：{@code /internal/**} 由 ServiceTokenFilter 校验服务令牌（svc=agent/server），
 * 明文 Key 只在这条内网链路上出现，不回前端。
 */
@RestController
@RequestMapping("/internal/models")
public class InternalModelPayloadController {

    private final ModelConfigService service;

    public InternalModelPayloadController(ModelConfigService service) {
        this.service = service;
    }

    /**
     * 返回全量模型配置（含明文 Key）。
     *
     * @return data 为 null 表示本次不可下发（有 Key 解密失败）—— agent 必须**放弃本次拉取**，
     *         不能把 null 当成「空配置」应用，否则等于把全部模型删掉。
     */
    @GetMapping("/agent-payload")
    public ApiResponse<Map<String, Object>> agentPayload() {
        return ApiResponse.ok(service.agentPayload());
    }
}
