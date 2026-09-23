"""Station-scoped HH-MQTT-v2 reads using the existing protected workspace reader."""

from datetime import UTC, datetime

from .sensor_workspace_api import SensorWorkspaceRepository


class ScreenChannelReader:
    def __init__(self, repository):
        self.repository = repository
        self.workspace = SensorWorkspaceRepository(repository)

    def catalog(self, station):
        return self.repository._protected_rpc(
            "station.read",
            "SELECT admin_rpc.screen_channels(%s::uuid)",
            (station.station_id,),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )

    def observations(self, gateway_id, channel_id=None, since_ms=None, until_ms=None, limit=1000):
        return self.workspace.observations(gateway_id, channel_id, since_ms, limit, until_ms)


def channel_observation(row, channel, station):
    """Only reported bindings; never emit wire frames, message ids, or private object keys."""
    if (
        row.get("channel_id") != channel["channel_id"]
        or row.get("metric_code") != channel["metric_code"]
        or row.get("config_revision") != channel["config_revision"]
        or row.get("binding_revision") != channel["binding_revision"]
    ):
        return None
    return {
        "station_id": station.station_id,
        "gateway_id": channel["gateway_id"],
        "channel_id": channel["channel_id"],
        "sensor_id": None,
        "metric_code": channel["metric_code"],
        "asset_id": channel["asset_id"],
        "point_id": channel["point_id"],
        "unit": channel["unit"],
        "config_revision": channel["config_revision"],
        "binding_revision": channel["binding_revision"],
        "observed_at": datetime.fromtimestamp(row["observed_at_ms"] / 1000, UTC).isoformat(),
        "value": row.get("value"),
        "quality": row.get("quality", "MISSING"),
        "source_type": row.get("source_type", station.source_type),
        "field_verified": False,
        "calibration_state": row.get("calibration_state", "UNVERIFIED"),
        "invalidated": False,
    }
