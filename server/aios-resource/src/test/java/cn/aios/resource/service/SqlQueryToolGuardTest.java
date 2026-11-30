package cn.aios.resource.service;

import cn.aios.common.exception.BizException;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 只读 SQL 工具的租户隔离与白名单回归（C1 / C2 / M5，2026-11-28）。
 *
 * <p>这三条都是「代码里看着没问题、一跑就能绕过」的类型，必须钉死：</p>
 * <ul>
 *   <li>C1：{@code where 1=1 or 1=1} 拼成 {@code 1=1 or 1=1 AND tenant_id=7}，
 *       AND 优先级更高 ⇒ 前半句恒真 ⇒ 全表返回；</li>
 *   <li>C2：反引号表名让 `from\s+([a-z_]\w*)` 匹配不上 ⇒ 白名单根本没检查；</li>
 *   <li>M5：{@code show tables} 被追加 {@code WHERE tenant_id=…} ⇒ 语法错。</li>
 * </ul>
 */
class SqlQueryToolGuardTest {

    // ---------------------------------------------------------------- C1

    @Test
    @DisplayName("C1：原 WHERE 体整体加括号，OR 不再能吞掉租户条件")
    void injectTenantParenthesizesOriginalWhere() {
        String sql = "select * from biz_kpi where 1=1 or 1=1";
        String scoped = SqlQueryToolService.injectTenant(sql, 7L);
        assertTrue(scoped.contains("(1=1 or 1=1) AND tenant_id = 7"),
                "原 WHERE 体必须被括号包住，实际：" + scoped);
        // 反例守卫：绝对不能出现「无括号 + 裸 AND」的旧形态
        assertFalse(scoped.contains("1=1 or 1=1 AND tenant_id = 7"),
                "未加括号会导致 OR 绕过租户隔离：" + scoped);
    }

    @Test
    @DisplayName("C1：用户自带 tenant_id 时也会被再套一层，只能更窄不能更宽")
    void injectTenantNarrowsEvenWithOwnTenantFilter() {
        String scoped = SqlQueryToolService.injectTenant(
                "select * from biz_kpi where tenant_id > 0", 7L);
        assertTrue(scoped.contains("(tenant_id > 0) AND tenant_id = 7"), scoped);
    }

    @Test
    @DisplayName("C1：无 WHERE 时插入带括号的条件，且位置在 order by / limit 之前")
    void injectTenantWithoutWhere() {
        String scoped = SqlQueryToolService.injectTenant(
                "select * from biz_kpi order by id limit 10", 7L);
        assertTrue(scoped.contains("WHERE (tenant_id = 7)"), scoped);
        assertTrue(scoped.indexOf("WHERE") < scoped.indexOf("order by"), scoped);
    }

    // ---------------------------------------------------------------- C2

    @Test
    @DisplayName("C2：反引号表名不再能绕过白名单")
    void backtickTableIsRejected() {
        BizException e = assertThrows(BizException.class,
                () -> new SqlQueryToolService(null).validate("select * from `sys_user`"));
        assertTrue(String.valueOf(e.getMessage()).contains("白名单"), e.getMessage());
    }

    @Test
    @DisplayName("C2：逗号隐式连接的第二张表也要过白名单")
    void commaJoinedTableIsRejected() {
        assertThrows(BizException.class, () -> new SqlQueryToolService(null)
                .validate("select * from biz_kpi, sys_user"));
    }

    @Test
    @DisplayName("C2：UNION 被拒绝（第二分支会绕开租户注入）")
    void unionIsRejected() {
        BizException e = assertThrows(BizException.class, () -> new SqlQueryToolService(null)
                .validate("select * from biz_kpi union select * from biz_kpi"));
        assertTrue(String.valueOf(e.getMessage()).contains("UNION"), e.getMessage());
    }

    @Test
    @DisplayName("C2：白名单内的常规单表查询仍然放行（别把闸门关死）")
    void allowedQueryStillPasses() {
        assertDoesNotThrow(() -> new SqlQueryToolService(null).validate(
                "select name, sum(amount) from biz_sales_order group by name limit 20"));
    }

    // ---------------------------------------------------------------- H2（2026-11-30）

    @Test
    @DisplayName("H2：JOIN 从表没有租户过滤 ⇒ 整类拒绝（含白名单表之间）")
    void joinIsRejectedEvenBetweenAllowedTables() {
        BizException e = assertThrows(BizException.class, () -> new SqlQueryToolService(null)
                .validate("select * from biz_customer c join biz_payment p on 1=1"));
        assertTrue(String.valueOf(e.getMessage()).contains("JOIN"), e.getMessage());
    }

    @Test
    @DisplayName("H2：逗号多表同样被拒绝（从表无 tenant_id 条件）")
    void commaMultiTableIsRejected() {
        assertThrows(BizException.class, () -> new SqlQueryToolService(null)
                .validate("select * from biz_customer c, biz_payment p"));
    }

    @Test
    @DisplayName("C2：子查询里的敏感表也要被抓到")
    void subqueryTableIsRejected() {
        assertThrows(BizException.class, () -> new SqlQueryToolService(null).validate(
                "select * from biz_kpi where id in (select id from sys_user)"));
    }

    // ---------------------------------------------------------------- M5

    @Test
    @DisplayName("M5：SHOW / DESCRIBE 被识别为元数据语句，不注入 tenant 条件")
    void metaStatementsSkipTenantInjection() {
        assertTrue(SqlQueryToolService.isMetaStatement("show tables"));
        assertTrue(SqlQueryToolService.isMetaStatement("describe biz_kpi"));
        assertTrue(SqlQueryToolService.isMetaStatement("DESC biz_kpi"));
        assertFalse(SqlQueryToolService.isMetaStatement("select 1 from biz_kpi"));
    }

    @Test
    @DisplayName("M5：SHOW / DESCRIBE 的目标表同样受白名单约束")
    void metaStatementTargetIsGuarded() {
        assertDoesNotThrow(() -> new SqlQueryToolService(null).validate("show tables"));
        assertDoesNotThrow(() -> new SqlQueryToolService(null).validate("describe biz_kpi"));
        // 非白名单表要拒；任意 SHOW 形态（show variables 等）也不放
        assertThrows(BizException.class, () -> new SqlQueryToolService(null)
                .validate("describe sys_user"));
        assertThrows(BizException.class, () -> new SqlQueryToolService(null)
                .validate("show variables like 'x'"));
    }
}
