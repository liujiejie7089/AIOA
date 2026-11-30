package cn.aios.resource.service;

import cn.aios.common.exception.BizException;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.jdbc.core.ColumnMapRowMapper;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.PreparedStatementCreator;
import org.springframework.jdbc.core.ResultSetExtractor;
import org.springframework.stereotype.Service;

import java.sql.PreparedStatement;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 只读 SQL 查询工具（方案 P3 / C5）：供数据分析师专家对租户业务数据做真实聚合分析。
 *
 * <p>安全约束（市面标准做法，白名单 + 只读 + 限行）：</p>
 * <ul>
 *   <li>只读：仅允许 SELECT / SHOW / DESCRIBE，拒绝任何 DML/DDL/DCL；</li>
 *   <li>白名单：只允许查 biz_* 业务数据集表（+ 少量只读字典表），
 *       禁止访问 sys_user / org_* / tenant_* 等敏感表，杜绝拖库；</li>
 *   <li>租户隔离：强制注入 tenant_id 过滤（WHERE 追加），跨租户数据零泄露；</li>
 *   <li>限行：强制 LIMIT，最多 200 行；</li>
 *   <li>禁用多语句 / 注释注入：分号、--、#、/* 一律拒绝。</li>
 * </ul>
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class SqlQueryToolService {

    /** 单次查询最大返回行数。 */
    private static final int MAX_ROWS = 200;

    /**
     * 单条 SQL 的执行超时（秒）。
     *
     * <p><b>为什么必须有</b>：{@code queryForList} 默认无限等待，模型生成一条全表扫描
     * 就能占住连接池直到 Tomcat 线程耗尽。走 {@code Statement.setQueryTimeout} 而不是
     * 应用层 wait_for —— 超时后由驱动真正 KILL 查询，连接能还给池。</p>
     */
    private static final int QUERY_TIMEOUT_SEC = 5;

    /** 只读表白名单（租户业务数据集）。 */
    private static final List<String> ALLOWED_TABLES = List.of(
            "biz_customer", "biz_product", "biz_sales_order", "biz_contract",
            "biz_inventory", "biz_payment", "approval_order", "payment_order",
            "biz_kpi", "biz_kpi_trend");

    /** 危险关键词（DDL/DML/DCL/文件/权限）。 */
    private static final Pattern DANGEROUS = Pattern.compile(
            "(?i)\\b(insert|update|delete|drop|truncate|alter|create|replace|merge|grant|revoke|"
                    + "call|execute|load|outfile|dumpfile|into\\s+outfile)\\b");

    /** from / join 之后紧跟的表名（入参须已去引号并转小写）。 */
    private static final Pattern TABLE_REF =
            Pattern.compile("(?<![a-z0-9_])(?:from|join)\\s+([a-z_][a-z0-9_]*)");

    /** DESCRIBE 的目标表。 */
    private static final Pattern DESC_TARGET = Pattern.compile("^desc(?:ribe)?\\s+([a-z_][a-z0-9_]*)");

    /** JOIN 关键字（H2：租户过滤只作用主表，从表会整表并入 ⇒ 直接拒绝 JOIN）。 */
    private static final Pattern JOIN_WORD = Pattern.compile("\\bjoin\\b");

    /** 段首标识符（用于 FROM 逗号分段）。 */
    private static final Pattern LEADING_IDENT = Pattern.compile("^([a-z_][a-z0-9_]*)");

    /** FROM 子句的结束标志。 */
    private static final String[] CLAUSE_ENDS =
            new String[]{"where", "group by", "order by", "limit", "having", "union"};

    private final JdbcTemplate jdbcTemplate;

    /** 结果：列名 + 行数据 + 行数（供 agent 组织自然语言回答）。 */
    public record SqlResult(List<String> columns, List<Map<String, Object>> rows, int rowCount) {
        public Map<String, Object> toMap() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("columns", columns);
            m.put("rows", rows);
            m.put("rowCount", rowCount);
            return m;
        }
    }

    /**
     * 执行只读查询。
     *
     * @param sql      用户/模型给的 SQL
     * @param tenantId 当前租户（强制注入隔离）
     */
    public SqlResult query(String sql, Long tenantId) {
        String s = validate(sql);
        long tid = tenantId == null ? 0L : tenantId;
        // SHOW / DESCRIBE 不是查询，拼 tenant_id 会直接语法错（M5）：
        // `show tables where tenant_id = 7`。目标表已在 validate 里按白名单校过。
        String scoped = isMetaStatement(s) ? s : injectTenant(s, tid);
        long t0 = System.currentTimeMillis();
        try {
            // ★ 限行 + 超时作用在 Statement 上，而不是改写 SQL 文本：
            //   改写 LIMIT 拦不住 `limit 100000`，也拦不住不带 limit 的聚合子查询；
            //   也不能用 jdbcTemplate.setMaxRows() —— 那个改的是共享 Bean 的字段，
            //   并发下会污染同进程的其它查询。
            ColumnMapRowMapper rowMapper = new ColumnMapRowMapper();
            PreparedStatementCreator psc = con -> {
                PreparedStatement ps = con.prepareStatement(scoped);
                ps.setMaxRows(MAX_ROWS);
                ps.setQueryTimeout(QUERY_TIMEOUT_SEC);
                return ps;
            };
            ResultSetExtractor<List<Map<String, Object>>> extractor = rs -> {
                List<Map<String, Object>> acc = new ArrayList<>();
                int rowNum = 0;
                while (rs.next()) {
                    acc.add(rowMapper.mapRow(rs, rowNum++));
                }
                return acc;
            };
            List<Map<String, Object>> rows = jdbcTemplate.query(psc, extractor);
            if (rows == null) {
                rows = new ArrayList<>();
            }
            List<String> columns = rows.isEmpty() ? List.of() : new ArrayList<>(rows.get(0).keySet());
            // M6：成功路径也留痕 —— 出事（越权读到数据）时没有审计流水就无从回溯。
            log.info("sql_query ok tenant={} rows={} cost={}ms sql={}",
                    tid, rows.size(), System.currentTimeMillis() - t0, scoped);
            return new SqlResult(columns, rows, rows.size());
        } catch (Exception e) {
            // M1：SQLException 原文含真实 SQL / 表结构 / 驱动细节，只进日志，不外发。
            log.warn("sql_query 执行失败: {} (tenant={} cost={}ms sql={})",
                    e.getMessage(), tid, System.currentTimeMillis() - t0, scoped);
            throw BizException.badRequest("SQL 查询失败，请检查语句后重试");
        }
    }

    /** 校验并规整 SQL：只读、单句、白名单、限行。 */
    String validate(String sql) {
        if (sql == null || sql.isBlank()) {
            throw BizException.badRequest("SQL 不能为空");
        }
        String s = sql.trim();
        // 多语句 / 注释注入
        if (s.contains(";") || s.contains("--") || s.contains("#") || s.contains("/*")) {
            throw BizException.badRequest("SQL 只允许单条语句，且不允许注释");
        }
        // ★ 引号标识符必须剥掉再做判定（C2）：
        //   `select * from `sys_user`` 里表名前是反引号，`from\s+([a-z_]\w*)` 匹配不上 ⇒
        //   白名单压根没检查到这张表，直接放行。这里对"判定副本"统一去引号；
        //   本工具不需要引用标识符（表名都是固定的小写字面量），不做兼容。
        String probe = s.replace("`", "").replace("\"", "").toLowerCase(Locale.ROOT);
        if (!probe.startsWith("select") && !probe.startsWith("show") && !probe.startsWith("describe")
                && !probe.startsWith("desc ")) {
            throw BizException.badRequest("SQL 只允许 SELECT / SHOW / DESCRIBE 只读查询");
        }
        if (DANGEROUS.matcher(probe).find()) {
            throw BizException.badRequest("SQL 包含被禁止的关键字（写操作/文件操作）");
        }
        // ★ UNION 会让租户过滤只作用在第一个分支（C1 的同族问题）：
        //   `select … where a=1 union select … where b=2` 的第二段绕开 tenant_id 注入。
        //   这个只读分析工具没有 union 的真实需求，直接拒绝，比"逐分支注入"稳。
        if (probe.contains("union")) {
            throw BizException.badRequest("SQL 不允许 UNION，请拆成多条查询");
        }
        // ★ H2（2026-11-30）：injectTenant 只给主表别名追加 tenant_id，JOIN / 逗号多表的
        //   从表完全没有租户条件 —— `from biz_customer c join biz_payment p on 1=1`
        //   会把全租户收款记录并入结果。只读分析工具无 JOIN 真实需求，直接拒绝，
        //   比「解析所有表逐个注入」更稳（与 UNION 采用同一口径）。
        if (JOIN_WORD.matcher(probe).find() || fromClauseSegments(probe).size() > 1) {
            throw BizException.badRequest("SQL 不允许 JOIN / 多表查询，请拆成多条单表查询");
        }
        // SHOW / DESCRIBE 的形态收窄（M5）：放行后不注入 tenant 条件，所以必须自己校验目标表。
        if (probe.startsWith("show")) {
            boolean ok = probe.matches("show\\s+tables\\s*")
                    || probe.matches("show\\s+(?:full\\s+)?columns\\s+from\\s+[a-z_][a-z0-9_]*\\s*");
            if (!ok) {
                throw BizException.badRequest("只支持 SHOW TABLES / SHOW COLUMNS FROM <白名单表>");
            }
        }
        if (probe.startsWith("describe") || probe.startsWith("desc ")) {
            Matcher dm = DESC_TARGET.matcher(probe);
            if (!dm.find() || !ALLOWED_TABLES.contains(dm.group(1))) {
                throw BizException.badRequest("DESCRIBE 只能查看白名单内的表");
            }
        }
        if (!tablesAllowed(probe)) {
            throw BizException.badRequest("SQL 访问了白名单之外的表格");
        }
        return s;
    }

    /** 是否元数据语句（SHOW / DESCRIBE）：这类不能拼 tenant_id 条件。 */
    static boolean isMetaStatement(String sql) {
        String p = sql.replace("`", "").replace("\"", "").trim().toLowerCase(Locale.ROOT);
        return p.startsWith("show") || p.startsWith("describe") || p.startsWith("desc ");
    }

    /**
     * 校验 SQL 中出现的所有表都在白名单内。
     *
     * <p>入参必须是已去引号、已转小写的判定副本。</p>
     */
    static boolean tablesAllowed(String probe) {
        // ① from / join 后紧跟的表名：覆盖普通查询、多级 join、子查询里的 from
        Matcher m = TABLE_REF.matcher(probe);
        while (m.find()) {
            if (!ALLOWED_TABLES.contains(m.group(1))) {
                return false;
            }
        }
        // ② from 子句里的逗号隐式连接：`from biz_kpi, sys_user` 只会被 ① 抓到第一个
        for (String seg : fromClauseSegments(probe)) {
            String table = firstIdentifier(seg);
            if (table != null && !ALLOWED_TABLES.contains(table)) {
                return false;
            }
        }
        return true;
    }

    /** 取 FROM 子句文本（到顶层 where/group/order/limit/having/union 为止），按顶层逗号切段。 */
    private static List<String> fromClauseSegments(String probe) {
        List<String> out = new ArrayList<>();
        int fromIdx = probe.indexOf("from");
        if (fromIdx < 0) {
            return out;
        }
        String tail = probe.substring(fromIdx + "from".length());
        int end = tail.length();
        for (String kw : CLAUSE_ENDS) {
            int k = tail.indexOf(kw);
            if (k >= 0) {
                end = Math.min(end, k);
            }
        }
        String clause = tail.substring(0, end);
        int depth = 0;
        StringBuilder cur = new StringBuilder();
        for (char c : clause.toCharArray()) {
            if (c == '(') {
                depth++;
            } else if (c == ')') {
                depth--;
            }
            if (c == ',' && depth == 0) {
                out.add(cur.toString());
                cur.setLength(0);
            } else {
                cur.append(c);
            }
        }
        out.add(cur.toString());
        return out;
    }

    /** 段首标识符；段首是 `(` 说明是子查询，由 ① 的 from/join 扫描负责，这里返回 null。 */
    private static String firstIdentifier(String segment) {
        String t = segment == null ? "" : segment.trim();
        if (t.isEmpty() || t.startsWith("(")) {
            return null;
        }
        Matcher m = LEADING_IDENT.matcher(t);
        return m.find() ? m.group(1) : null;
    }

    /** 强制注入租户过滤：追加/改写 tenant_id 条件，保证跨租户隔离。 */
    static String injectTenant(String sql, long tenantId) {
        String lower = sql.toLowerCase(Locale.ROOT);
        // 主表别名：FROM <table> [alias] 的 alias（若有），用于给 tenant_id 加前缀避免 JOIN 歧义
        String alias = mainTableAlias(sql);
        String tenantCond = (alias == null ? "" : alias + ".") + "tenant_id = " + tenantId;
        if (lower.contains("where")) {
            // H1：无论 SQL 自身是否提到 tenant_id，都必须追加当前租户条件。
            // 旧逻辑「含 tenant_id 就原样放行」可被 `WHERE tenant_id>0` 绕过，跨租户拖库。
            int whereIdx = lower.indexOf("where") + "where".length();
            String tail = sql.substring(whereIdx);
            int endIdx = tail.length();
            for (String kw : new String[]{"group by", "order by", "limit", "having"}) {
                int k = tail.toLowerCase(Locale.ROOT).indexOf(kw);
                if (k >= 0) {
                    endIdx = Math.min(endIdx, k);
                }
            }
            String whereBody = tail.substring(0, endIdx).trim();
            String rest = tail.substring(endIdx);
            // ★ 原 WHERE 体必须整体加括号（C1）：
            //   `where 1=1 or 1=1` 若拼成 `1=1 or 1=1 AND tenant_id=7`，AND 优先级更高 ⇒
            //   等价于 `1=1 OR (1=1 AND tenant_id=7)` ⇒ 前半句恒真，跨租户全表返回。
            //   加括号后是 `(1=1 or 1=1) AND tenant_id=7`，语义正确。
            return sql.substring(0, whereIdx) + " (" + whereBody + ") AND " + tenantCond + " " + rest;
        }
        int insertAt = sql.length();
        for (String kw : new String[]{"group by", "order by", "limit", "having"}) {
            int k = lower.indexOf(kw);
            if (k >= 0) {
                insertAt = Math.min(insertAt, k);
            }
        }
        return sql.substring(0, insertAt).trim() + " WHERE (" + tenantCond + ") "
                + sql.substring(insertAt).trim();
    }

    /** 提取 FROM 后主表的别名（若有），无别名返回 null。 */
    private static String mainTableAlias(String sql) {
        java.util.regex.Matcher m = java.util.regex.Pattern.compile(
                "(?i)from\\s+([a-z_][a-z0-9_]*)\\s+(?:as\\s+)?([a-z_][a-z0-9_]*)\\s").matcher(sql);
        if (m.find()) {
            String alias = m.group(2);
            // WHERE / GROUP / ORDER / LIMIT 等是子句关键字，不是别名：
            // `FROM biz_customer WHERE ...` 旧版把 WHERE 当别名，拼出 WHERE.tenant_id 直接语法错。
            String up = alias.toUpperCase(Locale.ROOT);
            if (Set.of("WHERE", "GROUP", "ORDER", "LIMIT", "HAVING", "UNION", "JOIN", "LEFT",
                    "RIGHT", "INNER", "OUTER", "ON", "AS").contains(up)) {
                return null;
            }
            return alias;
        }
        return null;
    }
}
