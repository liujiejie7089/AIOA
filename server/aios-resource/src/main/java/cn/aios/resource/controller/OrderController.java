package cn.aios.resource.controller;

import cn.aios.common.exception.BizException;
import cn.aios.common.resp.ApiResponse;
import cn.aios.common.security.SecretStrengthValidator;
import cn.aios.resource.entity.PaymentOrder;
import cn.aios.resource.entity.QuotaPackage;
import cn.aios.resource.service.OrderService;
import cn.aios.security.AuthUser;
import cn.aios.security.AuthUserContext;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.core.env.Environment;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.List;
import java.util.Map;

/**
 * 词元包购买与支付（FR-G4 / FR-G6）：
 *   GET  /api/v1/packages                    —— 上架商品列表
 *   POST /api/v1/orders                      —— 下单（返回支付凭据/模拟收银台地址）
 *   GET  /api/v1/orders/{orderNo}            —— 订单状态查询
 *   POST /api/v1/payments/notify/mock/{no}   —— **仅演示**：模拟支付回调，等价于「支付成功通知」
 * 微信支付二期接入：新增真实回调入口 POST /payments/notify/wechat，走同一 handleNotify。
 *
 * <p><b>2026-11-28（H8/C4）</b>：模拟回调原来既无鉴权、验签又恒通过，任何人对自己
 * 的待付订单调一次就白拿词元。现在三重限制：① 仅开发 profile（或显式
 * {@code aios.payment.mock-enabled=true}）才开放；② 必须登录；③ 必须订单所有人。</p>
 */
@RestController
@RequestMapping("/api/v1")
@RequiredArgsConstructor
public class OrderController {

    private final OrderService orderService;
    private final Environment environment;

    /** 显式开关；生产环境不允许打开（启动自检会拦）。 */
    @Value("${aios.payment.mock-enabled:false}")
    private boolean mockPaymentEnabled;

    @GetMapping("/packages")
    public ApiResponse<List<QuotaPackage>> packages() {
        return ApiResponse.ok(orderService.listPackages());
    }

    @PostMapping("/orders")
    public ApiResponse<Map<String, Object>> createOrder(@RequestBody CreateOrderReq req) {
        AuthUser user = AuthUserContext.require();
        if (req == null || req.packageId() == null) {
            return ApiResponse.fail(400, "packageId 不能为空");
        }
        return ApiResponse.ok(orderService.createOrder(
                user.getTenantId(), user.getUserId(), req.packageId()));
    }

    @GetMapping("/orders/{orderNo}")
    public ApiResponse<Map<String, Object>> order(@PathVariable String orderNo) {
        AuthUser user = AuthUserContext.require();
        PaymentOrder order = orderService.findOrder(orderNo);
        if (!order.getUserId().equals(user.getUserId())) {
            return ApiResponse.fail(403, "无权查看该订单");
        }
        return ApiResponse.ok(orderService.orderView(order));
    }

    /**
     * 模拟支付回调：**演示链路专用**。
     *
     * <p>调用方是前端「去支付」按钮，效果等同微信支付成功通知。因为 Mock 通道的
     * {@code verifyNotify} 恒真，这个端点必须自己把住三道关，否则就是「免付自充」：
     * ① 演示开关；② 必须登录；③ 必须订单所有人。</p>
     */
    @PostMapping("/payments/notify/mock/{orderNo}")
    public ApiResponse<Map<String, Object>> mockNotify(@PathVariable String orderNo,
                                                       @RequestBody(required = false) String body) {
        if (!mockAllowed()) {
            throw BizException.forbidden(
                    "模拟支付通道已关闭（仅开发环境可用）；请走真实支付或联系管理员");
        }
        AuthUser user = AuthUserContext.require();
        PaymentOrder order = orderService.findOrder(orderNo);
        if (order == null || order.getUserId() == null
                || !order.getUserId().equals(user.getUserId())) {
            // 不区分「不存在」与「不是你的」，避免拿订单号探测他人订单
            throw BizException.forbidden("订单不存在或无权操作");
        }
        long tokens = orderService.handleNotify("MOCK", orderNo,
                body == null ? "" : body, null);
        return ApiResponse.ok(Map.of("orderNo", orderNo, "tokensCredited", tokens));
    }

    /** 演示开关：显式配置为 true，或当前是开发 profile（本仓 default 回退 dev）。 */
    private boolean mockAllowed() {
        return mockPaymentEnabled
                || SecretStrengthValidator.isDevProfile(environment.getActiveProfiles());
    }

    public record CreateOrderReq(Long packageId) {
    }
}
