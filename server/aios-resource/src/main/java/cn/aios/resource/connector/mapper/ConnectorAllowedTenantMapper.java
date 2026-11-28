package cn.aios.resource.connector.mapper;

import cn.aios.resource.connector.entity.ConnectorAllowedTenant;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import org.apache.ibatis.annotations.Mapper;

/** 连接器平台白名单 Mapper（V119），只做按 code + tenant 的命中查询，无需裸 SQL。 */
@Mapper
public interface ConnectorAllowedTenantMapper extends BaseMapper<ConnectorAllowedTenant> {
}
