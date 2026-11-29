package cn.aios.resource.connector.mapper;

import cn.aios.resource.connector.entity.ConnectorAccessGrantLog;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import org.apache.ibatis.annotations.Mapper;

/** 连接器授权变更审计 Mapper（V120）：只追加与按条件查询，不提供更新/删除。 */
@Mapper
public interface ConnectorAccessGrantLogMapper extends BaseMapper<ConnectorAccessGrantLog> {
}
