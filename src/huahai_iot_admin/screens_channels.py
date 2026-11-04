"""Station-scoped HH-MQTT-v2 reads using the existing protected workspace reader."""

from datetime import UTC, datetime

from psycopg.errors import QueryCanceled

from .metadata_repository import MetadataRepositoryError
from .sensor_workspace_api import SensorWorkspaceRepository


class ScreenChannelReader:
    def __init__(self, repository):
        self.repository = repository
        self.workspace = SensorWorkspaceRepository(repository)

    def catalog(self, station):
        channels = self.repository._protected_rpc(
            "station.read",
            "SELECT admin_rpc.screen_channels(%s::uuid)",
            (station.station_id,),
            organization_id=station.organization_id,
            station_id=station.station_id,
        )
        if not channels:
            return channels
        points = self.workspace.points(station.station_id)
        names = {
            str(point["point_id"]): point["name"]
            for point in points
            if isinstance(point, dict)
            and isinstance(point.get("point_id"), str)
            and isinstance(point.get("name"), str)
        }
        return [{**channel, "point_name": names.get(str(channel.get("point_id")))} for channel in channels]

    def observations(
        self, gateway_id, channel_id=None, since_ms=None, until_ms=None, limit=1000, *, station=None
    ):
        if station is not None:
            return self.repository._protected_rpc(
                "station.read",
                "SELECT admin_rpc.collection_channel_observations(%s::uuid,%s::uuid,%s,%s,%s,%s)",
                (station.station_id, gateway_id, channel_id, since_ms, until_ms, limit),
                organization_id=station.organization_id,
                station_id=station.station_id,
            )
        return self.workspace.observations(gateway_id, channel_id, since_ms, limit, until_ms)

    def summary(self, station, channel, since_ms, until_ms, buckets=48):
        try:
            return self.repository._protected_rpc(
                "station.read",
                "SELECT admin_rpc.screen_channel_summary(%s::uuid,%s::uuid,%s,%s,%s,%s)",
                (
                    station.station_id,
                    channel["gateway_id"],
                    channel["channel_id"],
                    since_ms,
                    until_ms,
                    buckets,
                ),
                organization_id=station.organization_id,
                station_id=station.station_id,
                statement_timeout_ms=30_000 if until_ms - since_ms > 86_400_000 else 5_000,
            )
        except MetadataRepositoryError as exc:
            if isinstance(exc.__cause__, QueryCanceled):
                raise MetadataRepositoryError(
                    503, "SCREEN_SUMMARY_TIMEOUT", "The trend summary timed out; narrow the time window."
                ) from exc
            raise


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
        "point_name": channel.get("point_name"),
        "model_name": channel.get("model_name"),
        "gateway_code": channel.get("gateway_code"),
        "template_id": channel.get("template_id"),
        "bus_id": channel.get("bus_id"),
        "modbus_address": channel.get("modbus_address"),
        "unit": channel["unit"],
        "config_revision": channel["config_revision"],
        "binding_revision": channel["binding_revision"],
        **({"config_epoch": row["config_epoch"]} if "config_epoch" in row else {}),
        "observed_at": datetime.fromtimestamp(row["observed_at_ms"] / 1000, UTC).isoformat(),
        "value": row.get("value"),
        "quality": row.get("quality", "MISSING"),
        "source_type": row.get("source_type", station.source_type),
        "field_verified": False,
        "calibration_state": row.get("calibration_state", "UNVERIFIED"),
        "invalidated": False,
        **({"collection_provenance": row["collection_provenance"]} if "collection_provenance" in row else {}),
    }
