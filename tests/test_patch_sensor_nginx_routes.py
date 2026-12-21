import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "patch_sensor_nginx_routes", ROOT / "scripts/patch_sensor_nginx_routes.py"
)
PATCH = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(PATCH)

DEPLOY = ROOT / "deploy"
ROUTE = (DEPLOY / "nginx-admin-route-map.conf.example").read_text()
RELAY = (DEPLOY / "nginx-admin-relay-vhost.conf.example").read_text()
EDGE = (DEPLOY / "nginx-admin-edge-vhost.conf.example").read_text()
API = (DEPLOY / "nginx-api-locations.conf.example").read_text()


def test_existing_sensor_routes_can_gain_only_document_parse_and_discard():
    before = (
        "\n".join(
            line for line in ROUTE.splitlines()
            if "/v1/sensor-" not in line or "/parse$" not in line and "/discard$" not in line
        )
        + "\n"
    )
    after = PATCH.patch_route_map(before, ROUTE)
    assert after == ROUTE
    assert PATCH.patch_route_map(after, ROUTE) == after
    unexpected_partial = "\n".join(line for line in before.splitlines() if "/publish$" not in line) + "\n"
    with pytest.raises(PATCH.PatchError, match="PARTIAL"):
        PATCH.patch_route_map(unexpected_partial, ROUTE)


def _git_text(path):
    return subprocess.check_output(["git", "show", "aa418d9:" + path], cwd=ROOT).decode()


def _without_sensor_routes(text):
    routes = set(PATCH._sensor_route_lines(text))
    return (
        "\n".join(
            line
            for line in text.splitlines()
            if line.strip() not in routes and "Optional sensor-management routes" not in line
        )
        + "\n"
    )


def _without_vhost_blocks(text):
    spans = [
        PATCH._location_span(text, pattern, "test")
        for pattern in (PATCH.DOC_LOCATION_RE, PATCH.CONTROL_LOCATION_RE)
    ]
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + text[end:]
    return text


def test_route_map_inserts_only_reviewed_sensor_entries_before_mqtt_and_is_idempotent():
    live = _without_sensor_routes(ROUTE)
    patched = PATCH.patch_route_map(live, ROUTE)
    assert patched != live
    first_sensor = patched.index("/api/iot/admin/v1/sensor-document-batches")
    first_mqtt = patched.index("/api/iot/admin/v1/mqtt/")
    assert first_sensor < first_mqtt
    assert patched.count("sensor-document-batches") == ROUTE.count("sensor-document-batches")
    assert PATCH.patch_route_map(patched, ROUTE) == patched
    assert "~^GET:/api/iot/admin/v1/aquaculture$" in patched


def test_route_map_rejects_partial_duplicate_and_ambiguous_blocks():
    routes = PATCH._sensor_route_lines(ROUTE)
    partial = _without_sensor_routes(ROUTE).replace("default 0;", routes[0] + "\n    default 0;", 1)
    with pytest.raises(PATCH.PatchError, match="SENSOR_ROUTE_BLOCK_PARTIAL"):
        PATCH.patch_route_map(partial, ROUTE)
    duplicate = ROUTE.replace(
        "    default 0;", "\n".join("    " + route for route in routes) + "\n    default 0;", 1
    )
    with pytest.raises(PATCH.PatchError, match="SENSOR_ROUTE_BLOCK_DUPLICATE"):
        PATCH.patch_route_map(duplicate, ROUTE)
    altered = ROUTE.replace(" 1;", " 0;", 1)
    with pytest.raises(PATCH.PatchError, match="SENSOR_ROUTE_BLOCK_PARTIAL"):
        PATCH.patch_route_map(altered, ROUTE)
    with pytest.raises(PATCH.PatchError, match="ADMIN_MAP_ANCHOR_AMBIGUOUS"):
        PATCH.patch_route_map(ROUTE + "\n" + ROUTE, ROUTE)


@pytest.mark.parametrize("candidate", [RELAY, EDGE])
def test_vhost_inserts_exact_locations_and_preserves_custom_content(candidate):
    live = _without_vhost_blocks(candidate)
    live = live.replace("server {", "# custom ACME/auth content\nserver {", 1)
    patched = PATCH.patch_vhost(live, candidate)
    assert patched.count("location = /api/iot/admin/v1/sensor-documents") == 1
    assert patched.count('location ~ "^/api/iot/control/v1/devices/') == 1
    assert "# custom ACME/auth content" in patched
    assert "ssl_certificate" in patched or "listen 172.17.228.115:18081;" in patched
    assert PATCH.patch_vhost(patched, candidate) == patched


def test_vhost_rejects_partial_duplicate_and_missing_generic_anchors():
    live = _without_vhost_blocks(EDGE)
    document = PATCH._candidate_location(
        EDGE, PATCH.DOC_LOCATION_RE, "test", ("client_max_body_size 12m;", "proxy_pass ")
    )
    altered = live.replace(
        "location ^~ /api/iot/admin/v1/ {",
        document.replace("12m", "11m") + "\n    location ^~ /api/iot/admin/v1/ {",
        1,
    )
    with pytest.raises(PATCH.PatchError, match="DOCUMENT_LOCATION_PARTIAL"):
        PATCH.patch_vhost(altered, EDGE)
    duplicated = EDGE + "\n" + document
    with pytest.raises(PATCH.PatchError, match="DOCUMENT_LOCATION_DUPLICATE"):
        PATCH.patch_vhost(duplicated, EDGE)
    missing_anchor = live.replace(
        "location ^~ /api/iot/admin/v1/ {", "location /api/iot/admin/v1/custom {", 1
    )
    with pytest.raises(PATCH.PatchError, match="DOCUMENT_LOCATION_ANCHOR_AMBIGUOUS"):
        PATCH.patch_vhost(missing_anchor, EDGE)
    control_variant = (
        _without_vhost_blocks(EDGE)
        .replace("    location /api/iot/control/ { return 404; }\n", "", 1)
        .replace(
            "location ^~ /api/iot/admin/ {",
            "location ^~ /api/iot/control/ { return 404; }\n\n    location ^~ /api/iot/admin/ {",
            1,
        )
    )
    with pytest.raises(PATCH.PatchError, match="CONTROL_FALLBACK_PARTIAL"):
        PATCH.patch_vhost(control_variant, EDGE)


def test_public_station_regex_appends_channels_preserving_all_existing_alternatives():
    live = API.replace("|channels", "", 1)
    patched = PATCH.append_station_channels(live)
    assert "(latest|series|inspections|decision-advice|aquaculture|channels)" in patched
    assert PATCH.append_station_channels(patched) == patched
    ambiguous = live + "\n" + next(line for line in live.splitlines() if "/stations/" in line)
    with pytest.raises(PATCH.PatchError, match="STATION_REGEX_AMBIGUOUS"):
        PATCH.append_station_channels(ambiguous)
    duplicate = live.replace("aquaculture)", "aquaculture|channels|channels)", 1)
    with pytest.raises(PATCH.PatchError, match="STATION_CHANNELS_DUPLICATE"):
        PATCH.append_station_channels(duplicate)


def test_dry_run_cli_reports_hashes_without_writing(tmp_path, capsys):
    files = {
        "route": (ROUTE, ROUTE),
        "relay": (RELAY, RELAY),
        "edge": (EDGE, EDGE),
    }
    paths = {}
    for name, (live, candidate) in files.items():
        source = tmp_path / (name + ".conf")
        review = tmp_path / (name + ".candidate.conf")
        source.write_text(_without_sensor_routes(live) if name == "route" else _without_vhost_blocks(live))
        review.write_text(candidate)
        paths[name] = (source, review)
    api = tmp_path / "api.conf"
    api_candidate = tmp_path / "api.candidate.conf"
    api.write_text(API.replace("|channels", "", 1))
    api_candidate.write_text(API)
    before = {path: path.read_bytes() for pair in paths.values() for path in pair}
    rc = PATCH.main(
        [
            "--route-map",
            str(paths["route"][0]),
            "--route-map-candidate",
            str(paths["route"][1]),
            "--relay",
            str(paths["relay"][0]),
            "--relay-candidate",
            str(paths["relay"][1]),
            "--edge",
            str(paths["edge"][0]),
            "--edge-candidate",
            str(paths["edge"][1]),
            "--api-locations",
            str(api),
            "--api-locations-candidate",
            str(api_candidate),
        ]
    )
    assert rc == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "DRY_RUN"
    assert result["safe_to_apply"] is True
    assert {entry["name"] for entry in result["files"]} == {
        "admin_route_map",
        "iot_relay_vhost",
        "edge_vhost",
        "public_api_locations",
    }
    assert all(path.read_bytes() == value for path, value in before.items())


def test_aa418d9_baselines_gain_control_fallback_without_touching_other_bytes():
    old_route = _git_text("deploy/nginx-admin-route-map.conf.example")
    route = PATCH.patch_route_map(old_route, ROUTE)
    assert route.index("sensor-document-batches") < route.index("/api/iot/admin/v1/mqtt/")
    assert PATCH.patch_route_map(route, ROUTE) == route

    for relative, candidate in (
        ("deploy/nginx-admin-relay-vhost.conf.example", RELAY),
        ("deploy/nginx-admin-edge-vhost.conf.example", EDGE),
    ):
        old = _git_text(relative)
        patched = PATCH.patch_vhost(old, candidate)
        assert patched.count("location = /api/iot/admin/v1/sensor-documents") == 1
        assert patched.count('location ~ "^/api/iot/control/v1/devices/') == 1
        assert patched.count("location /api/iot/control/ { return 404; }") == 1
        assert patched.index("/api/iot/control/v1/devices/") < patched.index("location /api/iot/control/")
        assert patched.index("location /api/iot/control/") < patched.index("location ^~ /api/iot/admin/ {")
        if "edge" in relative:
            assert (
                "ssl_certificate /etc/letsencrypt/live/iot-admin.huahainongke.com/fullchain.pem;" in patched
            )
        else:
            assert "listen 172.17.228.115:18081;" in patched
        assert PATCH.patch_vhost(patched, candidate) == patched

    old_api = _git_text("deploy/nginx-api-locations.conf.example")
    patched_api = PATCH.append_station_channels(old_api)
    assert "aquaculture|channels" in patched_api
    assert PATCH.append_station_channels(patched_api) == patched_api
