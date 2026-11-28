package cn.aios.resource.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.math.BigDecimal;
import java.time.LocalDateTime;

/**
 * 模型词元单价（元/百万词元）。按 provider_key + model_name 解析，支持 '*' 通配回退。
 *
 * <p>价格按官方高峰价保守计量；空闲时段实际更便宜，但不多算业务方便宜，
 * 避免账本在高峰问答时低估成本。记账时把单价写入 token_ledger 快照，改价不影响历史流水。</p>
 */
@Data
@TableName("model_price")
public class ModelPrice {

    @TableId(type = IdType.AUTO)
    private Long id;

    private Long tenantId;

    private String providerKey;

    private String modelName;

    private BigDecimal inputPricePerMillion;

    private BigDecimal outputPricePerMillion;

    private BigDecimal cacheHitPricePerMillion;

    private String status;

    private String remark;

    private LocalDateTime createdAt;

    private LocalDateTime updatedAt;

    private Long createdBy;
}
