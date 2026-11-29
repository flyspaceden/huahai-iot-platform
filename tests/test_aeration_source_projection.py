from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from huahai_iot_admin.aeration_advice import (
    DO_POINT,
    YONGXING_STATION,
    predict_from_reported_channels,
)
from huahai_iot_admin.metadata_repository import MetadataRepositoryError

# 11-21 现场换网关后的当前绑定（网关/通道/资产不再写死在生产代码里）。
DO_CHANNEL = "3466fb04-0000-4000-8000-000000000001"
DO_GATEWAY = "07ffd967-0000-4000-8000-000000000001"
DO_ASSET = "32ebaaf0-0000-4000-8000-000000000001"

NOW = datetime(2026, 10, 23, 11, tzinfo=UTC)
TEMP = "00000000-0000-4000-8000-000000000002"


def setup():
    channels = [
        {"gateway_id": DO_GATEWAY, "channel_id": channel, "asset_id": asset, "point_id": DO_POINT,
         "metric_code": code, "unit": unit, "config_revision": 11, "binding_revision": 1}
        for channel, asset, code, unit in [(DO_CHANNEL, DO_ASSET, 41206, "mg/L"),
                                         (TEMP, "temperature-asset", 41201, "℃")]
    ]

    def frame(channel, seconds=0):
        return {**channel, "config_epoch": 1, "observed_at_ms": int(
            (NOW - timedelta(seconds=seconds)).timestamp() * 1000), "source_type": "DEVICE",
            "quality": "SUSPECT", "value": 8 if channel["metric_code"] == 41206 else 29}

    latest = {c["channel_id"]: frame(c) for c in channels}

    class Reader:
        calls = []
        error = None
        history = [frame(channels[0], s) for s in (0, 60, 120, 180)]

        def observations(self, gateway, channel, **kwargs):
            self.calls.append((gateway, channel, kwargs))
            if self.error:
                raise self.error
            return self.history if "since_ms" in kwargs else [latest[channel]]

    return SimpleNamespace(station_id=YONGXING_STATION, source_type="DEVICE"), channels, latest, Reader()


def test_current_reported_bindings_and_reversed_history_work_without_old_monitor_state():
    station, channels, latest, reader = setup()
    original = deepcopy(latest)
    result = predict_from_reported_channels(station, channels, latest, reader, NOW)
    assert result["recommended_count"] == 5 and result["saved_kwh"] == 9
    assert len(reader.calls) == 1
    assert reader.calls[0][2] == {"since_ms": int((NOW-timedelta(minutes=20)).timestamp()*1000),
                                 "until_ms": int(NOW.timestamp()*1000)+1, "limit": 80}
    assert latest == original


@pytest.mark.parametrize("change", [
    {"config_epoch": 2}, {"config_epoch": True}, {"config_revision": 10},
    {"binding_revision": 2}, {"source_type": "TEST_GENERATOR"}, {"invalidated": True},
    {"point_id": "other-pond"}, {"asset_id": "other-asset"}, {"gateway_id": "other-box"},
    {"observed_at_ms": 1e100},
])
def test_current_frame_identity_and_source_cannot_be_relabelled_by_catalog(change):
    station, channels, latest, reader = setup()
    latest[DO_CHANNEL].update(change)
    assert predict_from_reported_channels(station, channels, latest, reader, NOW)["saved_kwh"] == 0
    assert not reader.calls


@pytest.mark.parametrize("change", [
    {"quality": "BAD"}, {"value": 0}, {"config_revision": 10},
    {"source_type": "TEST_GENERATOR"}, {"config_epoch": 2}, {"point_id": "other-pond"},
    {"observed_at_ms": "not-time"},
])
def test_bad_zero_and_version_interruptions_cannot_be_filtered_out_then_joined(change):
    station, channels, latest, reader = setup()
    reader.history[1].update(change)  # 最新值之前60秒的中断
    assert predict_from_reported_channels(station, channels, latest, reader, NOW)["saved_kwh"] == 0


def test_first_recovered_sample_is_not_enough_but_two_new_minutes_are():
    station, channels, latest, reader = setup()
    reader.history[1]["quality"] = "BAD"
    assert predict_from_reported_channels(station, channels, latest, reader, NOW)["state"] != "REDUCE"
    for seconds in (60, 120):
        for row in latest.values():
            row["observed_at_ms"] = int((NOW+timedelta(seconds=seconds)).timestamp()*1000)
        reader.history.append(deepcopy(latest[DO_CHANNEL]))
    result = predict_from_reported_channels(station, channels, latest, reader, NOW+timedelta(seconds=120))
    assert result["state"] == "REDUCE"


@pytest.mark.parametrize("error", [MetadataRepositoryError(503, "UNAVAILABLE", "not available"),
                                  TimeoutError(), ConnectionError()])
def test_history_unavailable_is_isolated_to_prediction_baseline(error):
    station, channels, latest, reader = setup()
    reader.error = error
    result = predict_from_reported_channels(station, channels, latest, reader, NOW)
    assert result["saved_kwh"] == 0 and result["state"] == "BASELINE"
    assert "暂不可用" in result["reason"]


@pytest.mark.parametrize("status", [401, 403, 404])
def test_authorization_errors_still_follow_the_original_rejection_path(status):
    station, channels, latest, reader = setup()
    reader.error = MetadataRepositoryError(status, "DENIED", "denied")
    with pytest.raises(MetadataRepositoryError):
        predict_from_reported_channels(station, channels, latest, reader, NOW)


def test_other_bases_do_not_trigger_new_queries_or_receive_the_pond_profile():
    station, channels, latest, reader = setup()
    station.station_id = "other-base"
    assert predict_from_reported_channels(station, channels, latest, reader, NOW) is None
    assert not reader.calls


def test_history_is_read_from_the_current_binding_after_box_replacement():
    station, channels, latest, reader = setup()
    result = predict_from_reported_channels(station, channels, latest, reader, NOW)
    assert result["state"] == "REDUCE"
    assert reader.calls[0][:2] == (DO_GATEWAY, DO_CHANNEL)
    assert (result["evidence"]["gateway_id"], result["evidence"]["channel_id"],
            result["evidence"]["asset_id"]) == (DO_GATEWAY, DO_CHANNEL, DO_ASSET)


@pytest.mark.parametrize("kind", ["other_point", "two_matches"])
def test_unmatched_or_ambiguous_oxygen_binding_reads_nothing(kind):
    station, channels, latest, reader = setup()
    if kind == "other_point":
        channels[0]["point_id"] = "other-point"
    else:
        channels.append({**channels[0], "channel_id": "second-oxygen"})
    result = predict_from_reported_channels(station, channels, latest, reader, NOW)
    assert result["state"] == "BASELINE" and result["saved_kwh"] == 0
    assert not reader.calls
