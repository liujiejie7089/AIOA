package cn.aios.resource.controller;

import cn.aios.common.exception.BizException;
import cn.aios.common.resp.ApiResponse;
import cn.aios.resource.entity.ModelPrice;
import cn.aios.resource.service.ModelPriceService;
import cn.aios.security.AuthUser;
import cn.aios.security.AuthUserContext;
import cn.aios.security.PermissionCatalog;
import lombok.RequiredArgsConstructor;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.math.BigDecimal;
import java.util.List;
import java.util.Map;

/**
 * 模型词元单价配置（管理员）：单价来自 model_price 表，不再是前端写死。
 *
 * <p>GET  /api/v1/admin/model-prices          列表
 * PUT  /api/v1/admin/model-prices/{id}       修改一条（input/output/cacheHit，单位：元/百万词元）</p>
 *
 * <p>改价只影响之后的流水；已落账的金额与单价快照保持不变，保证历史账单可对账。</p>
 *
 * <p><b>2026-11-28（H1）</b>：本类原来**没有任何鉴权** —— `/api/v1/admin/**` 前缀在本仓
 * 没有全局拦截器（Grep `addPathPatterns` 只命中静态资源配置），`/api/**` 那条规则只要求
 * 「已登录」。于是任何账号（含普通观众）都能把单价改成 0，全平台计费立即失真。
 * 现在：读 = 机构管理员及以上；写 = **平台管理员**（单价是全局表，跨租户生效，
 * 租户管理员改它等于改别人的账）。</p>
 */
@RestController
@RequestMapping("/api/v1/admin/model-prices")
@RequiredArgsConstructor
public class AdminModelPriceController {

    private final ModelPriceService modelPriceService;

    @GetMapping
    public ApiResponse<List<ModelPrice>> list() {
        AuthUser user = AuthUserContext.require();
        if (!PermissionCatalog.isOrgAdmin(user)) {
            throw BizException.forbidden("仅管理员可查看词元单价配置");
        }
        return ApiResponse.ok(modelPriceService.list());
    }

    @PutMapping("/{id}")
    public ApiResponse<Boolean> update(@PathVariable Long id, @RequestBody Map<String, Object> body) {
        AuthUser user = AuthUserContext.require();
        if (!PermissionCatalog.isPlatformAdmin(user)) {
            throw BizException.forbidden("仅平台管理员可修改词元单价（该配置对全部租户生效）");
        }
        BigDecimal input = decimal(body == null ? null : body.get("inputPricePerMillion"));
        BigDecimal output = decimal(body == null ? null : body.get("outputPricePerMillion"));
        BigDecimal cacheHit = decimal(body == null ? null : body.get("cacheHitPricePerMillion"));
        return ApiResponse.ok(modelPriceService.update(id, input, output, cacheHit));
    }

    private static BigDecimal decimal(Object v) {
        if (v == null) {
            return null;
        }
        try {
            return new BigDecimal(String.valueOf(v));
        } catch (NumberFormatException e) {
            return null;
        }
    }
}
