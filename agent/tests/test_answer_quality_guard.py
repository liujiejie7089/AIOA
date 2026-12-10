"""回答出口质量硬校验的回归（2026-12-08）。

提示词要求「占比必须同句披露分母」，但真机第 1 轮仍出现「占比45.9%」。
本套锁定确定性出口闸门：无分母百分比必删，有分母的保留；
数据类问句缺口径/来源时只追加诚实说明，绝不编造分母或来源。
"""
from __future__ import annotations

from aios_ai.graph.answer_quality import (
    LiveQualitySieve,
    audit,
    enforce,
    is_data_question,
    repair_clause,
)


def test_is_data_question():
    assert is_data_question("四川非遗项目的类别分布和数量结构")
    assert is_data_question("各类别占比是多少")
    assert not is_data_question("1+1等于几？")
    assert not is_data_question("你好")


def test_percentage_without_denominator_is_removed():
    text = "传统技艺 95 项，占比45.9%；传统医药 34 项，占比16.4%。"
    fixed, report = enforce(text, data_question=True)
    assert "%" not in fixed
    assert "95 项" in fixed and "34 项" in fixed
    assert report["changed"] is True
    assert report["applied"].count("pct_without_denominator") == 2


def test_percentage_with_denominator_is_kept():
    text = "传统技艺 95 项，占比45.9%（分母：207项）。"
    fixed, report = enforce(text, data_question=True)
    assert "45.9%" in fixed
    assert "分母：207项" in fixed
    assert not any(v["kind"] == "pct_without_denominator" for v in report["violations"])


def test_inline_denominator_written_as_zhan_province_n_is_kept():
    """2026-12-10 真机（关闭思考的深度模式）：分母写成「占全省 532 家的」被误判成没分母，
    结果正文出现「占全省 532 家的 」这种断句（百分比被删、括号里只剩「与」）。

    分母就在同一分句里，只是措辞不是「共 N 家 / 总数 N / 已归类」—— 判据必须按中文
    习惯认「占……N 家」这种写法，否则有分母的百分比也会被当成无分母删掉。
    """
    text = ("「传统技艺 + 传统手工技艺」共 362 家，占全省 532 家的 68.0%"
            "（合并前分别为 67.3% 与 0.8%）。")
    fixed, report = enforce(text, data_question=True)
    assert "68.0%" in fixed and "67.3%" in fixed and "0.8%" in fixed
    assert "占全省 532 家的 68.0%" in fixed
    assert not any(v["kind"] == "pct_without_denominator" for v in report["violations"])


def test_total_word_denominator_is_kept():
    """「合计 N 家」也是分母写法，不能被漏判。"""
    text = "已标注销售形式合计 492 家，占全省 532 家的 92.5%。"
    fixed, _ = enforce(text, data_question=True)
    assert "92.5%" in fixed


def test_percentage_without_any_base_is_still_removed_after_relaxing():
    """放宽判据不能把「占比 45.9%」也放进来 —— 那才是要删的形态。"""
    text = "传统技艺类占比45.9%，是数量最多的一类。"
    fixed, report = enforce(text, data_question=True)
    assert "%" not in fixed
    assert report["applied"].count("pct_without_denominator") == 1


def test_bold_denominator_is_recognized():
    """真机（2026-12-10 深度模式）：分母写成「合计 **362 家**（占比 68.0%）」，
    粗体星号夹在数字与量词之间，判据必须容忍 markdown 强调符 ——
    否则「加粗的总数」等于没写分母，百分比会被删成「家（）」。"""
    text = "「传统技艺 + 传统手工技艺」合计 **362 家**（占比 68.0%）。"
    fixed, report = enforce(text, data_question=True)
    assert "68.0%" in fixed
    assert "**362 家**" in fixed
    assert not any(v["kind"] == "pct_without_denominator" for v in report["violations"])


def test_orphan_percent_paren_is_removed_after_deletion():
    """删掉百分比后括号里会剩「占比 」这种残骸，必须连括号一起清掉。"""
    fixed, _ = enforce("某类工坊（占比 68.0%），另有其他。", data_question=True)
    assert "（" not in fixed and "占比" not in fixed
    assert "某类工坊" in fixed


def test_percent_only_paren_is_removed_with_the_percentage():
    """括号只用来装百分比时，删数必须连括号一起删。

    真机（2026-12-10）连踩两次：先是「（占比 ）」，补了措辞词表后又出现「（合计 ）」——
    猜残骸措辞永远补不全，判据必须是「括号里含 % 就整块删」。
    """
    for text in ("某类工坊（占比 68.0%）。",
                 "某类工坊（合计 68.0%）。",
                 "某类工坊（合并前分别为 67.3% 与 0.8%）。"):
        fixed, _ = enforce(text, data_question=True)
        assert "（" not in fixed and "(" not in fixed, fixed
        assert "某类工坊" in fixed


def test_table_header_denominator_counts_as_same_clause():
    text = "| 门类 | 数量 | 占比（分母=207项） |\n| 传统技艺 | 95 | 45.9% |"
    fixed, report = enforce(text, data_question=True)
    assert "45.9%" in fixed
    assert not any(v["kind"] == "pct_without_denominator" for v in report["violations"])


def test_table_denominator_does_not_exempt_conclusion_percentage():
    """表格有分母只能豁免表格行，正文结论里无分母的百分比仍必须删。"""
    text = ("| 门类 | 占比（分母=207项） |\n| 传统技艺 | 45.9% |\n"
            "结论：合计占项目总数的66.27%。")
    fixed, report = enforce(text, data_question=True)
    assert "45.9%" in fixed
    assert "66.27%" not in fixed
    assert any(v["kind"] == "pct_without_denominator" for v in report["violations"])


def test_missing_caliber_and_source_are_recorded_but_not_appended():
    """★ 2026-12-10 口径变更（用户截图「说明：本回答的数字未标注来源，仅供参考。」）：

    这两条 NOTE 是**我们自己的代码**追加的，不是模型写的。用户 2026-12-09 就要求
    「『本轮未完成』这类回答可以去掉」—— 把内部质检结果当正文给用户看，用户看到的是
    「系统在解释它没干好」，比答案本身更碍眼。故改为**只记账、不改正文**：
    report.applied 仍要能解释「本轮缺口径/缺来源」（可观测性不丢），正文逐字不变。
    这不是放宽判据：violations 判定与 pct 删除逻辑一个字都没动。
    """
    text = "全省共有 153 项，传统技艺 38 项。"
    fixed, report = enforce(text, data_question=True)
    assert fixed == text, "正文必须逐字不变"
    assert "未完整披露统计口径" not in fixed
    assert "未标注来源" not in fixed
    assert "153" in fixed and "38" in fixed
    assert "missing_caliber" in report["applied"]
    assert "missing_source" in report["applied"]
    # 违规仍要能查出来（判据没放宽）
    assert any(v["kind"] == "missing_caliber" for v in report["violations"])
    assert any(v["kind"] == "missing_source" for v in report["violations"])


def test_caliber_stated_in_plain_words_is_recognized():
    """真机（2026-12-10）：正文写了「以上均按国家级项目数统计」，却被判「没披露口径」。

    只认字面「口径」两个字会误伤 —— 业务里更常见的写法是「按…统计」「以…为准」
    「分母是…」。误判的代价是收口硬追加一句『未完整披露统计口径』，等于告诉用户
    「你没说」而他明明说了。
    """
    text = ("四川国家级非遗代表性项目共 153 项。以上均按国家级项目数统计；"
            "同一项目有多个保护单位时可能分别计数。")
    fixed, report = enforce(text, data_question=True)
    assert not any(v["kind"] == "missing_caliber" for v in report["violations"])
    assert "未完整披露统计口径" not in fixed


def test_database_source_column_is_recognized():
    text = ("| 门类 | 数量 | 占比（分母：153项） | 来源 |\n"
            "| 传统技艺 | 38 | 24.84%（分母：153项） | 四川省非遗数据库 |\n"
            "口径说明：国家级项目。")
    fixed, report = enforce(text, data_question=True)
    assert "未完整披露统计口径" not in fixed
    assert "未标注来源" not in fixed
    assert not any(v["kind"] == "missing_source" for v in report["violations"])


def test_plain_question_gets_no_data_audit():
    text = "1+1等于2，正确率100%。"
    fixed, report = enforce(text, data_question=False)
    assert fixed == text
    assert report["violations"] == []


def test_placeholder_is_audited():
    report = audit("总计 12 项，其余待补充。", data_question=True)
    assert any(v["kind"] == "placeholder" for v in report["violations"])


def test_repair_clause_is_idempotent():
    clause = "传统技艺占比45.9%，数量95项。"
    once = repair_clause(clause)
    twice = repair_clause(once)
    assert once == twice
    assert "%" not in once
    assert "95项" in once


def test_repair_clause_removes_empty_parens_left_by_deletion():
    """删掉百分比后不能留空括号（真机 2026-12-08：占比最高（）、占比最低（））。"""
    clause = "传统技艺类占比最高（24.8%），传统医药类占比最低（1.96%）。"
    out = repair_clause(clause)
    assert "%" not in out
    assert "（）" not in out and "()" not in out
    assert "传统技艺类占比最高，传统医药类占比最低" in out
    assert "，，" not in out


def test_live_sieve_repairs_percentage_before_emit():
    sieve = LiveQualitySieve()
    pieces = ["传统技艺 95 项，", "占比45.9%，", "传统医药 34 项。"]
    emitted = "".join(sieve.feed(p) for p in pieces) + sieve.finish()
    assert "%" not in emitted
    assert "传统技艺 95 项" in emitted
    assert "传统医药 34 项" in emitted
