"""历史试算的版本选择与证据恢复；不接受客户端历史快照，不修改采样。"""

from types import MappingProxyType

from huahai_iot.metric_catalog import MetricCatalogSnapshot, restore_binding_snapshot

from . import alert_rule_history as history
from .repository import digest, fail
from .rule_engine import validate_definition


class ReplayHistory:
    def __init__(self, bundle, unit_id):
        if str(bundle.get("unit_id")) != str(unit_id):
            fail("RESOURCE_NOT_FOUND", "历史依据不属于当前塘", 404)
        self.bundle = bundle
        self.as_was = bundle.get("mode", "AS_WAS") == "AS_WAS"
        self._metric_snapshots = {}

    def definitions(self, start_at, end_at):
        rows = self.bundle.get("rows", {}).get("rules", [])
        values = (
            history.definitions_between(rows, start_at, end_at)
            if self.as_was
            else [self.bundle.get("hypothesis")]
        )
        result = []
        for value in values:
            try:
                validate_definition(value)
            except (ValueError, TypeError, KeyError):
                continue
            if value not in result:
                result.append(value)
        return result

    def context(self, at):
        return history.context_at(self.bundle, at)

    def edges(self):
        return history.version_edges(self.bundle)

    def baseline_rows(self):
        return self.bundle.get("rows", {}).get("baselines", [])

    def baselines(self, context):
        return {
            (str(row["baseline_id"]), row["version"]): row
            for row in context.get("baseline_versions", {}).values()
        }

    def inputs(self, rows, context):
        weather = context.get("weather_source") or {}
        points = set(map(str, weather.get("observed_point_ids", [])))
        selected = []
        frozen = self.bundle.get("rows", {})
        if "point_profiles" in frozen or "point_bindings" in frozen:
            from .point_profiles import project_rows

            water = [row for row in rows if row.get("input_source", row.get("source", "WATER")) == "WATER"]
            other = [row for row in rows if row.get("input_source", row.get("source", "WATER")) != "WATER"]
            rows = [*project_rows(self.bundle["unit_id"], water, {
                "changes": frozen.get("point_profiles", []), "legacy_bindings": frozen.get("point_bindings", []),
            }), *other]
        for row in rows:
            source = row.get("input_source", row.get("source", "WATER"))
            if source == "WATER":
                selected.append(row)
                continue
            if type(row.get("source_version")) is not int or row["source_version"] != weather.get("version"):
                continue
            if source == "WEATHER_OBSERVED" and str(row.get("point_id")) in points:
                selected.append(row)
            elif source == "WEATHER_FORECAST" and weather.get("provider"):
                station = row.get("station_id", row.get("point_id"))
                if str(station) == str(self.bundle["station_id"]):
                    selected.append(row)
        return selected

    def metric_snapshot(self, context):
        """只从server保存的完整freeze恢复，缺失/坏版本不回退现在或静态目录。"""
        version = context.get("rule_version")
        if version in self._metric_snapshots:
            snapshot, issues = self._metric_snapshots[version]
            return snapshot, list(issues)
        bindings, issues, hashes, ambiguous = {}, [], [], set()
        for frozen in context.get("metric_bindings") or []:
            try:
                restored = restore_binding_snapshot(frozen)
                for code, binding in restored.bindings.items():
                    if code in bindings and bindings[code] != binding:
                        ambiguous.add(code)
                    else:
                        bindings[code] = binding
                    hashes.append((code, frozen["binding_hash"]))
            except (ValueError, TypeError, KeyError):
                issues.append("METRIC_HISTORY_BINDING_INVALID")
        for code in ambiguous:
            bindings.pop(code, None)
            issues.append("METRIC_HISTORY_BINDING_CONFLICT")
        if not bindings:
            issues.append("METRIC_HISTORY_BINDINGS_MISSING")
        snapshot = MetricCatalogSnapshot(digest(sorted(hashes)), MappingProxyType(bindings))
        issues = sorted(set(issues))
        self._metric_snapshots[version] = snapshot, tuple(issues)
        return snapshot, issues
