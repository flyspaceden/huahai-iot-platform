"""兼容准备只创建关闭开关；完整SQL执行由专库演练覆盖。"""

from pathlib import Path


def test_closed_bootstrap_keeps_sensor_qualification_and_existing_settings():
    root = Path(__file__).resolve().parents[2]
    text = (root / 'sql/postgresql/gateway_onboarding/005_closed_bootstrap.sql').read_text()
    assert "VALUES(true,false," in text
    assert "IF has_table THEN" in text and "RETURN;" in text
    assert 'helper contract mismatch' in text and 'switch schema mismatch' in text
    assert 'enforce_sensor_state' not in text and 'UPDATE ' not in text
    assert 'NOBYPASSRLS' not in text and 'mqtt_submit' not in text
    assert 'TO huahai_admin_rpc_owner,huahai_admin_data_rpc_owner,huahai_mqtt,huahai_mqtt_provisioner' in text
