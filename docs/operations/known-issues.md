# 已知问题跟踪

CI 因既有失败而排除的测试里，需要专门查清的问题记在这里。完整排除清单见 `scripts/ci/known_failures.txt`。查清并修好后，从清单删掉对应用例，再删掉这里的条目。

## KI-1 塘内测点名补全返回空（疑似真实退化，待查）

- 发现：2026-12-03 建 CI 时，main（120186b）上下列测试失败：
  - `tests/admin/test_pond_telemetry.py::test_latest_only_fills_missing_name_for_same_point_without_changing_raw_identity`
  - `tests/admin/test_pond_telemetry.py::test_history_or_metadata_denial_does_not_change_reading[True]`
  - `tests/farm_integration/test_snapshot_point_display.py` 中 2 条（补出的测点名是 `None`，期望“塘底测点”）
- 可能影响：大屏 / 小程序上探头缺名时，不再按同一授权测点补上名字，显示为空。
- 未查明：是代码退化，还是测点名的规则有意改了、测试没跟上。
- 状态：待查。CI 暂时排除这 4 条。
