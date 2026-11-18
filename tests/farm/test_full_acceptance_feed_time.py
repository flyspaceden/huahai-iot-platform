"""本轮正常API LOGIN下验证日合计及领料/分料/投喂实际时间；不使用旧delivery库。"""

import pytest
import test_daily_feed_time_postgres as original
import test_full_acceptance_cross_domain as current

full_scene = current.full_scene
test_full_daily_unknown_totals_are_not_known_subtotals = (
    original.test_daily_mixed_and_all_unknown_are_not_complete_totals
)
test_full_daily_corrected_day_unit_and_void = (
    original.test_daily_correction_day_unit_direction_and_void_keep_current_facts_only
)
test_full_zero_balance_is_not_unknown_or_a_fake_operation = (
    original.test_real_zero_balance_is_preserved_and_zero_actual_input_is_not_a_fake_fact
)
test_full_feed_before_issue_is_recorded_and_resolved_without_second_stock_deduction = (
    original.test_feed_before_issue_posts_marks_and_correction_resolves_without_double_stock
)
test_full_group_feed_before_issue_allocation_is_not_double_flagged = (
    original.test_group_feed_before_issue_and_allocation_flags_once_then_resolves
)
test_full_feed_source_version_is_frozen_until_explicit_selection = (
    original.test_old_source_date_stays_frozen_until_feed_explicitly_selects_new_revision
)


@pytest.fixture
def scene(full_scene, request):
    s, ids, _ = full_scene
    s.audit = []
    request.node.user_properties.append(("checkpoints", s.audit))
    return s, {**ids, "a": ids["station"], "ga": ids["group"]}
