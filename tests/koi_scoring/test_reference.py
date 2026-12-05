"""锦鲤品相评分：参照百分位与档位（只用标准库，CI 会跑）。"""

from huahai_koi_scoring.reference import Reference, band

# 100 条参照，体长 40 部，z = 0.00…0.99
DATA = {"model_version": "t", "min_count": 30, "window_cm": 10,
        "varieties": {"紅白": [[40, i / 100] for i in range(100)]}}


def test_rank_and_band():
    ref = Reference(DATA)
    assert ref.rank("KOHAKU", 45.0, 0.825) == (83, "TOP25", 100)
    assert ref.rank("KOHAKU", 45.0, 5.0)[0] == 99          # 封顶 99
    assert ref.rank("KOHAKU", 60.0, 0.5) is None            # 差 20cm，窗口外
    assert ref.rank("KINGINRIN", 45.0, 0.5) is None         # 不支持的品种
    assert [band(s) for s in (95, 90, 80, 60, 10)] == ["TOP10", "TOP10", "TOP25", "TOP50", "REST"]


def test_supported_ranges():
    assert Reference(DATA).supported() == {"KOHAKU": [[30, 50]]}
