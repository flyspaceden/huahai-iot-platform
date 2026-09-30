from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_disease_demo_storage_is_test_only_rls_and_not_a_real_alert_source():
    migration = (ROOT / "sql/postgresql/migrations/023_disease_demo_control.sql").read_text()
    assert "022_aquaculture_live_configs:v1:2026-09-07" in migration
    assert "ENABLE ROW LEVEL SECURITY" in migration
    assert "FORCE ROW LEVEL SECURITY" in migration
    assert "iam.capability_allows_station(station_id)" in migration
    assert "CHECK(source_type='TEST_GENERATOR')" in migration
    assert "CHECK(data_truth='TEST_ONLY')" in migration
    assert "REVOKE ALL ON iot.disease_demo_runs FROM PUBLIC,huahai_admin_login,huahai_runtime" in migration
    assert "INSERT INTO iot.alerts" not in migration
    assert "UPDATE iot.alerts" not in migration


def test_nginx_admin_allowlist_is_limited_to_the_demo_read_and_control_methods():
    route_map = (ROOT / "deploy/nginx-admin-route-map.conf.example").read_text()
    assert '"~^GET:/api/iot/admin/v1/disease-demo$" 1;' in route_map
    for action in ("reset", "advance", "ack", "complete-task"):
        assert (
            '"~^POST:/api/iot/admin/v1/disease-demo/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-'
            '[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/'
            f'(aquaculture|plant)/{action}$" 1;'
        ) in route_map
    assert '"~^PUT:/api/iot/admin/v1/disease-demo' not in route_map
    assert '"~^DELETE:/api/iot/admin/v1/disease-demo' not in route_map
