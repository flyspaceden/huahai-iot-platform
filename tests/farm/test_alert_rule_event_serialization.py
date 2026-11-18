"""Actual event writer must JSON-normalize PostgreSQL forecast provenance before adapting Jsonb."""
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from huahai_iot_farm import alert_rule_worker as worker


def test_new_event_serializes_forecast_datetime_and_uuid_provenance(monkeypatch):
    now = datetime(2026, 11, 8, 22, tzinfo=UTC)
    org, unit, station, rule, batch = (uuid4() for _ in range(5))
    saved = []

    class Tx:
        def __init__(self):
            self.org = org

        def one(self, *args):
            return None

        def insert(self, table, values):
            assert table == 'pond_alert_events'
            payload = values['evidence'].obj
            json.dumps(payload)
            saved.append(payload)
            return values

    monkeypatch.setattr(worker, '_matched_sources', lambda *args: [])
    condition = {'op': 'compare', 'source': 'WEATHER_FORECAST', 'metric_code': 41101, 'statistic': 'MAX', 'comparison': 'GT', 'value': '30'}
    definition = {'title': 'LOCAL_SOFTWARE forecast', 'unit_ids': [str(unit)], 'severity': 'WARNING', 'condition': condition, 'sustain_seconds': 0, 'recovery_seconds': 0, 'stale_after_seconds': 300}
    result = {'truth': 'TRUE', 'condition': condition, 'observed_at': now.isoformat(), 'forecast_issued_at': now.isoformat(), 'source_versions': [{'forecast_batch_id': batch, 'issued_at': now, 'expires_at': now + timedelta(hours=24)}]}
    worker._event(Tx(), {'rule_id': rule, 'active_version': 2}, {'unit_id': unit, 'station_id': station, 'base_name': 'LOCAL_SOFTWARE base', 'name': 'A', 'code': 'A'}, result, 'OPEN', now, definition, {'mode': 'DISABLED'})
    assert saved[0]['source_versions'][0] == {'forecast_batch_id': str(batch), 'issued_at': now.isoformat(), 'expires_at': (now + timedelta(hours=24)).isoformat()}
