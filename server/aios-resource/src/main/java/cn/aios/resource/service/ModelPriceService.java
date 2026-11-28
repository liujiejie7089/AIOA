package cn.aios.resource.service;

import cn.aios.resource.entity.ModelPrice;
import cn.aios.resource.mapper.ModelPriceMapper;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * 词元单价解析与金额计算。单价统一为「元/百万词元」，配置在 model_price 表。
 *
 * <p>解析优先级：provider+model → provider+* → *+* → 代码兜底价。
 * 兜底价按官方高峰价保守取输入 ¥2/百万、输出 ¥8/百万、缓存命中 ¥0.04/百万，
 * 绝不再回到此前写死的 ¥120/百万。</p>
 *
 * <p>金额在记账当时算出并写进 token_ledger.amount_yuan，后续改价不改历史流水。</p>
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class ModelPriceService {

    private static final BigDecimal MILLION = BigDecimal.valueOf(1_000_000L);
    private static final int SCALE = 6;

    /** 代码兜底价（官方 Flash 高峰价，保守计量）。 */
    public record Price(BigDecimal input, BigDecimal output, BigDecimal cacheHit, String source) {
        public static final Price DEFAULT = new Price(
                BigDecimal.valueOf(2), BigDecimal.valueOf(8),
                new BigDecimal("0.04"), "DEFAULT");
    }

    private final ModelPriceMapper mapper;
    private final ConcurrentHashMap<String, Price> cache = new ConcurrentHashMap<>();

    /** 按 provider/model 解析单价；参数为空时用 '*' 通配。 */
    public Price resolve(String providerKey, String modelName) {
        String p = normalize(providerKey);
        String m = normalize(modelName);
        return cache.computeIfAbsent(p + "|" + m, key -> load(p, m));
    }

    /** 全量价格配置（管理端展示/编辑用）。 */
    public List<ModelPrice> list() {
        return mapper.selectList(new LambdaQueryWrapper<ModelPrice>()
                .eq(ModelPrice::getTenantId, 0L)
                .orderByAsc(ModelPrice::getProviderKey, ModelPrice::getModelName));
    }

    /** 更新一条价格配置；修改后清缓存，下一笔记账立即生效。 */
    public boolean update(Long id, BigDecimal input, BigDecimal output, BigDecimal cacheHit) {
        ModelPrice row = mapper.selectById(id);
        if (row == null || input == null || output == null || cacheHit == null
                || input.signum() < 0 || output.signum() < 0 || cacheHit.signum() < 0) {
            return false;
        }
        row.setInputPricePerMillion(input);
        row.setOutputPricePerMillion(output);
        row.setCacheHitPricePerMillion(cacheHit);
        mapper.updateById(row);
        cache.clear();
        return true;
    }

    /**
     * 计算一笔用量金额（元）。cacheHit/cacheMiss 缺失时把全部输入按未命中价计，
     * 这是保守口径（不会少算），也兼容历史/不返回缓存字段的上游。
     */
    public BigDecimal amount(Price price, int cacheHitTokens, int cacheMissTokens,
                             int completionTokens, int promptTokens) {
        int hit = Math.max(0, cacheHitTokens);
        int miss = cacheMissTokens > 0 ? cacheMissTokens : Math.max(0, promptTokens - hit);
        return price.cacheHit().multiply(BigDecimal.valueOf(hit)).add(
                        price.input().multiply(BigDecimal.valueOf(miss)))
                .add(price.output().multiply(BigDecimal.valueOf(Math.max(0, completionTokens))))
                .divide(MILLION, SCALE, RoundingMode.HALF_UP);
    }

    /** 默认价格（元/词元），供前端展示口径；不再由页面写死。 */
    public Map<String, Object> defaultView() {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("inputPerMillion", Price.DEFAULT.input());
        out.put("outputPerMillion", Price.DEFAULT.output());
        out.put("cacheHitPerMillion", Price.DEFAULT.cacheHit());
        out.put("perToken", Price.DEFAULT.input().divide(MILLION, 9, RoundingMode.HALF_UP));
        out.put("source", Price.DEFAULT.source());
        return out;
    }

    private Price load(String provider, String model) {
        ModelPrice exact = first(provider, model);
        if (exact != null) {
            return new Price(exact.getInputPricePerMillion(), exact.getOutputPricePerMillion(),
                    nz(exact.getCacheHitPricePerMillion()), "MODEL");
        }
        ModelPrice byProvider = first(provider, "*");
        if (byProvider != null) {
            return new Price(byProvider.getInputPricePerMillion(), byProvider.getOutputPricePerMillion(),
                    nz(byProvider.getCacheHitPricePerMillion()), "MODEL");
        }
        ModelPrice wildcard = first("*", "*");
        if (wildcard != null) {
            return new Price(wildcard.getInputPricePerMillion(), wildcard.getOutputPricePerMillion(),
                    nz(wildcard.getCacheHitPricePerMillion()), "MODEL");
        }
        log.warn("model_price 未配置 provider={} model={}，按代码兜底价计量", provider, model);
        return Price.DEFAULT;
    }

    private ModelPrice first(String provider, String model) {
        return mapper.selectOne(new LambdaQueryWrapper<ModelPrice>()
                .eq(ModelPrice::getTenantId, 0L)
                .eq(ModelPrice::getProviderKey, provider)
                .eq(ModelPrice::getModelName, model)
                .eq(ModelPrice::getStatus, "ENABLED")
                .last("limit 1"));
    }

    private static String normalize(String s) {
        return s == null || s.isBlank() ? "*" : s.trim();
    }

    private static BigDecimal nz(BigDecimal v) {
        return v == null ? BigDecimal.ZERO : v;
    }
}
