from types import SimpleNamespace

from huahai_iot_admin.screens_repository import PostgresScreenStore


def test_batch_directory_uses_existing_screen_assert_without_reading_revisions():
    calls = []

    def rpc(action, statement, params=()):
        calls.append((action, statement, params))
        return {"a": {"slug": "a"}, "b": None}

    store = PostgresScreenStore(SimpleNamespace(_protected_rpc=rpc))
    assert store.directory_states([]) == {}
    assert calls == []
    assert store.directory_states([SimpleNamespace(station_id=x) for x in ("a", "b")]) == {
        "a": {"screen": {"slug": "a"}}, "b": None,
    }
    assert len(calls) == 1
    action, statement, params = calls[0]
    assert action == "station.read"
    assert "admin_rpc.screen_get('station',target)->'screen'" in statement
    assert params == (["a", "b"],)


def test_published_context_keeps_original_database_checks_in_one_capability():
    calls = []
    station = {"station_id": "s"}
    organization = {"organization_id": "o"}
    state = {"screen": {"published_revision_id": "r"}}

    def rpc(action, statement, params):
        calls.append((action, statement, params))
        return {"station": station, "organization": organization, "state": state}

    store = PostgresScreenStore(SimpleNamespace(
        _protected_rpc=rpc, _station=lambda value: value, _organization=lambda value: value,
    ))
    assert store.published_context("s") == (station, organization, state)
    assert len(calls) == 1 and calls[0][0] == "screen.read"
    assert calls[0][2] == ("s", "s")
    assert all(name in calls[0][1] for name in (
        "admin_rpc.get_station(", "admin_rpc.get_organization(", "admin_rpc.screen_get(",
    ))
