from huahai_iot_admin.local_template_mapper import map_local_template

HEADERS = ["指标", "零基地址", "功能码", "数据类型", "字节序", "倍率", "偏移量", "单位"]
ROW = ["土壤温度", "0x0000", "03", "int16", "AB", "0.1", "0", "℃"]


def run(rows, headers=HEADERS):
    return map_local_template(
        {"pages": [{"number": 1, "tables": [[headers, *rows]]}]},
        template_id="test",
        source_ref="sensor-document:test",
    )


def test_explicit_complete_table_fills_candidate_without_model():
    result = run([ROW])
    assert result["issues"] == []
    output = result["candidate"]["outputs"][0]
    assert output["metric_code"] == 41301
    assert output["data_type"] == "s16" and output["scale"] == 0.1


def test_incomplete_or_nonzero_based_header_does_not_guess():
    assert run([ROW], HEADERS[:-1])["candidate"] is None
    assert run([ROW], ["指标", "寄存器地址", *HEADERS[2:]])["candidate"] is None


def test_invalid_rows_remain_unresolved():
    for column, value in [
        (0, "温度"),
        (1, "40001 地址"),
        (2, "06"),
        (3, "整数"),
        (4, "ABCD"),
        (5, "eval(1)"),
        (7, "mg/L"),
    ]:
        row = ROW.copy()
        row[column] = value
        result = run([row])
        assert result["candidate"] is None
        assert result["issues"]


def test_duplicates_are_flagged_and_float_width_is_preserved():
    assert run([ROW, ROW])["issues"]
    row = ["溶解氧", "0", "3", "float32", "CDAB", "1", "0", "mg/L"]
    result = run([row])
    assert result["candidate"]["blocks"][0]["count"] == 2
    assert result["candidate"]["outputs"][0]["byte_order"] == "CDAB"


def test_complete_table_cannot_hide_another_incomplete_register_table():
    parsed = {"pages": [{"number": 1, "tables": [[HEADERS, ROW], [["寄存器", "名称"], ["1", "未知指标"]]]}]}
    result = map_local_template(parsed, template_id="test", source_ref="manual")
    assert result["candidate"] is not None
    assert any("缺少" in issue for issue in result["issues"])
    assert any("平台策略" in note for note in result["policy_notes"])
