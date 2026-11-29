package cn.aios.resource.connector.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 连接器平台白名单（V119）：RESTRICTED 连接器「哪些租户有资格接入」的平台级声明。
 *
 * <p>与 {@link ConnectorTenantAccess} 的区别：本表由**平台管理员**维护，回答
 * 「这个专项能力允许哪些租户用」；后者由**租户管理员**维护，回答
 * 「本租户是否已启用」。RESTRICTED 连接器必须两表同时命中才放行，
 * 避免任一租户管理员自己开开关就能拿到专项能力（docs/93 §10 首期未纳入项收口）。</p>
 */
@Data
@TableName("connector_allowed_tenant")
public class ConnectorAllowedTenant {

    @TableId(type = IdType.AUTO)
    private Long id;
    private String connectorCode;
    private Long tenantId;
    /** 1 = 允许该租户接入；0 = 平台停用（等同于不在白名单）。 */
    private Boolean enabled;
    private String remark;
    /** V120 分配方式：ELIGIBILITY_ONLY = 仅给资格；PROVISIONED = 平台代租户启用。 */
    private String grantMode;
    /** V120 分配/撤销原因（管理端必填，落审计）。 */
    private String reason;
    private Long assignedBy;
    private LocalDateTime assignedAt;
    private Long revokedBy;
    private LocalDateTime revokedAt;
    private Long createdBy;
    private LocalDateTime createdAt;
    private LocalDateTime updatedAt;
}
