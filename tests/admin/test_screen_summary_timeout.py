from types import SimpleNamespace

import pytest
from psycopg.errors import QueryCanceled

from huahai_iot_admin.metadata_repository import MetadataRepositoryError
from huahai_iot_admin.screens_channels import ScreenChannelReader


def test_database_deadline_is_reported_as_temporary_summary_failure():
    class Repository:
        def _protected_rpc(self, *args, **kwargs):
            try:
                raise QueryCanceled("canceling statement due to statement timeout")
            except QueryCanceled as exc:
                raise MetadataRepositoryError(409, "DATABASE_OPERATION_REJECTED", "query rejected") from exc

    reader = ScreenChannelReader(Repository())
    station = SimpleNamespace(station_id="base", organization_id="company")
    with pytest.raises(MetadataRepositoryError) as error:
        reader.summary(station, {"gateway_id": "gateway", "channel_id": "soil"}, 0, 60_000, 48)
    assert error.value.status_code == 503
    assert error.value.reason_code == "SCREEN_SUMMARY_TIMEOUT"
