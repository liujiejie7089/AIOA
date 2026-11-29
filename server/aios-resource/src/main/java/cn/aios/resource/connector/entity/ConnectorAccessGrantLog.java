package cn.aios.resource.connector.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 连接器授权变更审计（V120 / docs/106 §4.3）。
 *
 * <p>与 {@code mcp_tool_audit} 分工：后者记「每次工具调用」，本表记「每次授权变更」。
 * 追加写、不软删；before/after 存 JSON 快照，便于事后逐字段核对谁改了什么。</p>
 */
@Data
@TableName("connector_access_grant_log")
public class ConnectorAccessGrantLog {

    public static final String ACTION_GRANT = "GRANT";
    public static final String ACTION_REVOKE = "REVOKE";
    public static final String ACTION_ENABLE = "ENABLE";
    public static final String ACTION_DISABLE = "DISABLE";
    public static final String ACTION_PLATFORM_CALL_ON = "PLATFORM_CALL_ON";
    public static final String ACTION_PLATFORM_CALL_OFF = "PLATFORM_CALL_OFF";

    @TableId(type = IdType.AUTO)
    private Long id;
    private String connectorCode;
    private Long tenantId;
    private String action;
    private Long actorId;
    private Long actorTenantId;
    private String reason;
    private String beforeJson;
    private String afterJson;
    private LocalDateTime createdAt;
}
