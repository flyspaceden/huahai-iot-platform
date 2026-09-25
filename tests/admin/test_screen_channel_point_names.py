from types import SimpleNamespace

from huahai_iot_admin.screens_channels import ScreenChannelReader


def test_catalog_adds_station_scoped_point_names_without_changing_channel_identity():
    station = SimpleNamespace(station_id="station-1", organization_id="org-1")

    class Repository:
        def __init__(self):
            self.calls = []

        def get_station(self, identifier):
            assert identifier == station.station_id
            return station

        def _protected_rpc(self, action, query, params, **scope):
            self.calls.append((action, query, params, scope))
            assert action == "station.read"
            assert scope == {"organization_id": "org-1", "station_id": "station-1"}
            if "screen_channels" in query:
                return [
                    {"gateway_id": "g", "channel_id": "old-temp", "point_id": "point-1", "name": "土壤温度"},
                    {"gateway_id": "g", "channel_id": "new-temp", "point_id": "point-2", "name": "土壤温度"},
                    {"gateway_id": "g", "channel_id": "unknown", "point_id": "missing", "name": "土壤湿度"},
                ]
            assert "measurement_points" in query
            return [
                {"point_id": "point-1", "name": "阳江旧温湿度探头"},
                {"point_id": "point-2", "name": "阳江五插针桌面测点"},
            ]

    repository = Repository()
    rows = ScreenChannelReader(repository).catalog(station)
    assert [item["channel_id"] for item in rows] == ["old-temp", "new-temp", "unknown"]
    assert [item["point_name"] for item in rows] == ["阳江旧温湿度探头", "阳江五插针桌面测点", None]
    assert len(repository.calls) == 2


def test_empty_catalog_does_not_request_point_data():
    station = SimpleNamespace(station_id="station-1", organization_id="org-1")

    class Repository:
        def _protected_rpc(self, action, query, params, **scope):
            assert "screen_channels" in query
            return []

    assert ScreenChannelReader(Repository()).catalog(station) == []
