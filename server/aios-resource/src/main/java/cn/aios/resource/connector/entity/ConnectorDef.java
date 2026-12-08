package cn.aios.resource.connector.entity;

import com.baomidou.mybatisplus.annotation.IdType;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableLogic;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

/**
 * 连接器目录（平台级，tenant_id=0）。见 docs/58 §5。
 */
@Data
@TableName("connector_def")
public class ConnectorDef {

    public static final String AUTH_MODE_CREDENTIAL = "CREDENTIAL";
    /**
     * 免凭据直连（2026-12-08）：数据源本身无需任何应用/用户凭据（如四川非遗 /show/* 免登录），
     * 用户点「连接」只是显式授权「本账号要用这个连接器」，Java 直接置 CONNECTED 并自动信任
     * 内置 MCP 服务器。**不需要**弹凭据表单，也不需要扫码。
     *
     * <p>为什么不能继续借用 {@link #AUTH_MODE_API_KEY}：API_KEY 语义是「管理员填应用 key」，
     * 前端据此弹凭据表单、后端 {@code connect/credential} 强校验 key；scfy 没有 key，
     * 于是「关闭再打开 → 点连接」必然报「不支持凭据连接方式」（2026-12-08 现场）。
     * 用独立模式把「无凭据」和「有应用凭据」彻底分开。</p>
     */
    public static final String AUTH_MODE_TRUST = "TRUST";
    /**
     * 历史值：自建应用网页授权（企业微信 {@code wechat_work} 曾用）。该连接器已于 2026-10-30
     * 下线并物理删除（docs/64 §9.7），库里仍可能留有 {@code status=DISABLED} 的行，
     * 但没有任何 ACTIVE 连接器使用本形态，Java 侧也不再实现 OAUTH2 分支。
     */
    public static final String AUTH_MODE_OAUTH2 = "OAUTH2";
    /**
     * 历史值：租户级凭据（管理员填 key，无用户授权环节），企业微信群机器人曾用。
     * 该连接器已于 2026-10-30 下线并物理删除（docs/64 §9.7）。
     */
    public static final String AUTH_MODE_API_KEY = "API_KEY";
    /**
     * 扫码授权（用户手机扫二维码，凭据落在**该用户自己的**本地配置目录里），如企业微信官方
     * {@code wecom-cli} 连接器（docs/64）。
     *
     * <p>与 OAUTH2 的区别不在「有没有授权」，而在<b>凭据存在哪</b>：OAUTH2 拿到的是 token，
     * 存在 MySQL（加密）后由 Java 用它调开放接口；QR 拿到的是 CLI 自己加密落盘的 credentials，
     * 只存在于 hub 侧的用户目录，Java 完全不持有、也无法解出。因此 OAUTH2 那套
     * {@code start/callback} 流程对 QR 完全不适用 —— 那套代码已随 wechat_work 删除。</p>
     */
    public static final String AUTH_MODE_QR = "QR";
    public static final String STATUS_ACTIVE = "ACTIVE";

    /**
     * 接入模式：平台统一接入（历史行为，一次 trust 全员可用）。V115 起新增列，
     * 未声明的连接器默认此值，判权链保持原样（docs/92 A11 不误伤既有能力）。
     */
    public static final String ACCESS_MODE_OPEN = "OPEN";
    /**
     * 接入模式：需租户完成接入配置并启用后，该租户下机构与用户才可见/可调。
     * 判据集中在 {@code ConnectorTenantAccessService}（docs/92 阶段 1~4）。
     */
    public static final String ACCESS_MODE_TENANT = "TENANT";
    /**
     * 接入模式：在 TENANT 之上再加平台白名单硬闸（V119）；V120 起平台管理员可在
     * 开关允许时用平台身份直调，但普通租户判据不变。
     */
    public static final String ACCESS_MODE_RESTRICTED = "RESTRICTED";

    @TableId(type = IdType.AUTO)
    private Long id;
    private Long tenantId;
    private String code;
    private String name;
    private String groupName;
    private String icon;
    private String summary;
    private String authMode;
    /**
     * 接入模式（V115）：{@link #ACCESS_MODE_OPEN} / {@link #ACCESS_MODE_TENANT}。
     * TENANT 表示该连接器的可见性与调用权按租户接入配置收口，见 docs/92。
     */
    private String accessMode;
    /** V120：平台管理员直调总开关（还需 AuthUser 角色判据为 ROLE_ADMIN）。 */
    private Boolean platformCallEnabled;
    private Long platformCallBy;
    private LocalDateTime platformCallAt;
    /** 应用配置键（JSON 数组文本，如 ["corpId","agentId","corpSecret"]）；读时按需要解析。 */
    private String configKeys;
    private String helpText;
    private String helpUrl;
    private Integer sort;
    private String status;
    private LocalDateTime createdAt;
    private LocalDateTime updatedAt;
    @TableLogic
    private LocalDateTime deletedAt;
}
