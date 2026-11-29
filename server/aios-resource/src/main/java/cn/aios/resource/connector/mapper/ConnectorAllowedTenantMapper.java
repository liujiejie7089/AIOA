package cn.aios.resource.connector.mapper;

import cn.aios.resource.connector.entity.ConnectorAllowedTenant;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;

/**
 * 连接器平台白名单 Mapper（V119 建表，V120 扩展为分配记录）。
 *
 * <p>与 {@code uk_allowed_tenant(connector_code, tenant_id)} 同款坑：撤销是
 * {@code enabled=0} 而不是删行，行会永久占唯一键；普通 update/insert 不能把它
 * 「复活」。再次分配必须走 {@link #reviveAndUpdate} 裸 SQL（docs/106 §9）。</p>
 */
@Mapper
public interface ConnectorAllowedTenantMapper extends BaseMapper<ConnectorAllowedTenant> {

    /** 探场：包括已停用的分配行，避免再次分配时撞唯一键。 */
    @Select("SELECT * FROM connector_allowed_tenant "
            + "WHERE connector_code = #{code} AND tenant_id = #{tenantId} "
            + "ORDER BY id DESC LIMIT 1")
    ConnectorAllowedTenant selectIncludingDisabled(@Param("code") String code,
                                                    @Param("tenantId") Long tenantId);

    /** 复活/覆盖既有分配行（撤销后重新分配走这里，不直接 insert）。 */
    @Update("UPDATE connector_allowed_tenant SET enabled = #{enabled}, "
            + "grant_mode = #{grantMode}, reason = #{reason}, "
            + "assigned_by = #{actorId}, assigned_at = #{now}, "
            + "revoked_by = NULL, revoked_at = NULL, updated_at = #{now} WHERE id = #{id}")
    int reviveAndUpdate(@Param("id") Long id,
                        @Param("enabled") Boolean enabled,
                        @Param("grantMode") String grantMode,
                        @Param("reason") String reason,
                        @Param("actorId") Long actorId,
                        @Param("now") LocalDateTime now);
}
