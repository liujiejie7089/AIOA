package cn.aios.org.mapper;

import cn.aios.org.entity.OrgQuota;
import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;

/** 机构配额 —— 租户向机构分配的配额上限与占用（FR-C2/C3） */
public interface OrgQuotaMapper extends BaseMapper<OrgQuota> {

    /**
     * M5（full-audit-2026-12-07）：原子累加已用词元，替代 selectOne→set→updateById 的读-改-写。
     * 并发两个 run 时各自累加，不再互相覆盖。影响行数=0 表示行被并发删除/不存在。
     */
    @Update("UPDATE org_quota SET used_tokens = used_tokens + #{tokens}, updated_at = #{now} "
            + "WHERE id = #{id} AND deleted_at IS NULL")
    int incrementUsed(@Param("id") Long id, @Param("tokens") long tokens,
                      @Param("now") LocalDateTime now);

    /** 耗尽自动冻结，条件更新避免覆盖另一并发写入的 frozen 标志。 */
    @Update("UPDATE org_quota SET frozen = 1, updated_at = #{now} "
            + "WHERE id = #{id} AND deleted_at IS NULL")
    int freezeById(@Param("id") Long id, @Param("now") LocalDateTime now);
}
