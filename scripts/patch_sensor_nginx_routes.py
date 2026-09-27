"""Pure, fail-closed Nginx route transforms; the CLI only reports hashes."""

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import textwrap
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024
MAP_RE = re.compile(r'(?m)^[ \t]*map[ \t]+"\$request_method:\$uri"[ \t]+\$huahai_admin_route_allowed[ \t]*\{')
MQTT_ROUTE_RE = re.compile(r'^\s*"~\^[A-Z]+:/api/iot/admin/v1/mqtt/')
DOC_LOCATION_RE = re.compile(r"(?m)^[ \t]*location[ \t]+=[ \t]+/api/iot/admin/v1/sensor-documents[ \t]*\{")
CONTROL_LOCATION_RE = re.compile(r'(?m)^[ \t]*location[ \t]+~[ \t]+"\^/api/iot/control/v1/devices/')
ADMIN_ANCHOR_RE = re.compile(r"(?m)^[ \t]*location(?:[ \t]+\^~)?[ \t]+/api/iot/admin/v1/[ \t]*\{")
CONTROL_FALLBACK_RE = re.compile(r"(?m)^[ \t]*location[ \t]+/api/iot/control/[ \t]*\{")
CONTROL_FALLBACK_ANY_RE = re.compile(r"(?m)^[ \t]*location(?:[ \t]+\^~)?[ \t]+/api/iot/control/[ \t]*\{")
ADMIN_FALLBACK_RE = re.compile(r"(?m)^[ \t]*location(?:[ \t]+\^~)?[ \t]+/api/iot/admin/[ \t]*\{")
STATION_RE = re.compile(
    r'(?m)^(?P<prefix>[ \t]*location[ \t]+~[ \t]+"\^/api/iot/v1/stations/.*/\()'
    r'(?P<alternatives>[^)]+)(?P<suffix>\)\$"[ \t]*\{[ \t]*)$'
)


class PatchError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _fail(code):
    raise PatchError(code)


def _newline(text):
    return "\r\n" if "\r\n" in text else "\n"


def _find_open(text, start):
    quote = None
    comment = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if comment:
            if char == "\n":
                comment = False
            continue
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char == "#":
            comment = True
        elif char in "\"'":
            quote = char
        elif char == "{":
            return index
    _fail("BRACE_OPEN_NOT_FOUND")


def _find_close(text, opening):
    depth = 0
    quote = None
    comment = False
    escaped = False
    for index in range(opening, len(text)):
        char = text[index]
        if comment:
            if char == "\n":
                comment = False
            continue
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char == "#":
            comment = True
        elif char in "\"'":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
            if depth < 0:
                break
    _fail("BRACE_CLOSE_NOT_FOUND")


def _line_start(text, position):
    return text.rfind("\n", 0, position) + 1


def _lines(text, start, end):
    result = []
    cursor = start
    for value in text[start:end].splitlines(True):
        result.append((value.rstrip("\r\n"), cursor, cursor + len(value)))
        cursor += len(value)
    return result


def _unique_match(text, pattern, code):
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        _fail(code)
    return matches[0]


def _map_span(text):
    match = _unique_match(text, MAP_RE, "ADMIN_MAP_ANCHOR_AMBIGUOUS")
    opening = _find_open(text, match.start())
    return opening, _find_close(text, opening)


def _sensor_route_lines(candidate):
    opening, closing = _map_span(candidate)
    body_lines = _lines(candidate, opening + 1, closing)
    mqtt_index = next((index for index, item in enumerate(body_lines) if MQTT_ROUTE_RE.match(item[0])), None)
    if mqtt_index is None:
        _fail("CANDIDATE_MQTT_ANCHOR_MISSING")
    routes = [item[0].strip() for item in body_lines[:mqtt_index] if item[0].strip().startswith('"~')]
    if not routes or len(routes) != len(set(routes)):
        _fail("CANDIDATE_SENSOR_ROUTES_INVALID")
    return routes


def _route_occurrences(body_lines, routes):
    normalized = [item[0].strip() for item in body_lines]
    matches = []
    width = len(routes)
    for index in range(len(normalized) - width + 1):
        if normalized[index : index + width] == routes:
            matches.append(index)
    signatures = set(_route_signature(route) for route in routes)
    present = [_route_signature(line) for line in normalized if _route_signature(line) in signatures]
    return matches, present, {signature: present.count(signature) for signature in signatures}


def _route_signature(line):
    return re.sub(r"\s+[01];$", "", line.strip())


def patch_route_map(text, candidate):
    """Insert the reviewed sensor entries before the existing MQTT entries."""
    opening, closing = _map_span(text)
    routes = _sensor_route_lines(candidate)
    body_lines = _lines(text, opening + 1, closing)
    matches, present, counts = _route_occurrences(body_lines, routes)
    if len(matches) > 1:
        _fail("SENSOR_ROUTE_BLOCK_DUPLICATE")
    if present:
        if len(present) == len(routes) and len(matches) == 1 and all(value == 1 for value in counts.values()):
            return text
        additions = {
            '"~^POST:/api/iot/admin/v1/sensor-documents/[A-Za-z0-9_.:-]{1,128}/parse$" 1;',
            '"~^GET:/api/iot/admin/v1/sensor-documents/[A-Za-z0-9_.:-]{1,128}/preview-page/'
            '[0-9]{1,2}$" 1;',
            '"~^POST:/api/iot/admin/v1/sensor-model-templates/drafts/[A-Za-z0-9_.:-]{1,128}/discard$" 1;',
            '"~^POST:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/diagnostic-reads$" 1;',
            '"~^GET:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/diagnostic-reads/'
            '[A-Za-z0-9_.:-]{1,128}$" 1;',
            '"~^POST:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/diagnostic-reads/'
            '[A-Za-z0-9_.:-]{1,128}/preview$" 1;',
            '"~^GET:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/address-changes$" 1;',
            '"~^POST:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/address-changes$" 1;',
            '"~^GET:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/address-changes/'
            '[A-Za-z0-9_.:-]{1,128}$" 1;',
            '"~^POST:/api/iot/admin/v1/gateways/[A-Za-z0-9_.:-]{1,128}/address-changes/'
            '[A-Za-z0-9_.:-]{1,128}/reconcile$" 1;',
        }
        missing = [route for route in routes if counts[_route_signature(route)] == 0]
        legacy = [route for route in routes if route not in missing]
        legacy_matches, _, _ = _route_occurrences(body_lines, legacy)
        if (
            missing
            and set(missing) <= additions
            and len(legacy_matches) == 1
            and all(value <= 1 for value in counts.values())
        ):
            start = legacy_matches[0]
            first, last = body_lines[start], body_lines[start + len(legacy) - 1]
            indent = re.match(r"[ \t]*", first[0]).group(0)
            block = "".join(indent + route + _newline(text) for route in routes)
            return text[: first[1]] + block + text[last[2] :]
        _fail("SENSOR_ROUTE_BLOCK_PARTIAL")
    anchor = next((item for item in body_lines if MQTT_ROUTE_RE.match(item[0])), None)
    if anchor is None:
        defaults = [item for item in body_lines if item[0].strip() == "default 0;"]
        if len(defaults) != 1:
            _fail("ADMIN_ROUTE_INSERT_ANCHOR_AMBIGUOUS")
        anchor = defaults[0]
    indent = re.match(r"[ \t]*", anchor[0]).group(0)
    line_break = _newline(text)
    insert = "".join(indent + route + line_break for route in routes)
    position = _line_start(text, anchor[1])
    return text[:position] + insert + text[position:]


def _location_span(text, pattern, code):
    match = _unique_match(text, pattern, code)
    opening = _find_open(text, match.start())
    closing = _find_close(text, opening)
    return _line_start(text, match.start()), closing + 1


def _normalized_block(block):
    return "\n".join(line.strip() for line in block.strip().splitlines())


def _candidate_location(candidate, pattern, code, required):
    start, end = _location_span(candidate, pattern, code)
    block = candidate[start:end]
    if any(value not in block for value in required):
        _fail("CANDIDATE_LOCATION_INVALID")
    return block


def _insert_location(text, block, target_pattern, anchor_pattern, signature):
    matches = list(target_pattern.finditer(text))
    if len(matches) > 1:
        _fail(signature + "_DUPLICATE")
    if matches:
        start, end = _location_span(text, target_pattern, signature + "_AMBIGUOUS")
        if _normalized_block(text[start:end]) == _normalized_block(block):
            if len(list(anchor_pattern.finditer(text))) != 1:
                _fail(signature + "_ANCHOR_AMBIGUOUS")
            return text
        _fail(signature + "_PARTIAL")
    anchor_start, _ = _location_span(text, anchor_pattern, signature + "_ANCHOR_AMBIGUOUS")
    anchor_line = text[
        anchor_start : text.find("\n", anchor_start) if "\n" in text[anchor_start:] else len(text)
    ]
    indent = re.match(r"[ \t]*", anchor_line).group(0)
    normalized = textwrap.dedent(block).strip("\r\n").splitlines()
    line_break = _newline(text)
    insert = line_break.join(indent + line if line else "" for line in normalized) + line_break
    return text[:anchor_start] + insert + text[anchor_start:]


def patch_vhost(text, candidate):
    """Insert exact candidate document/control locations before generic denies."""
    document = _candidate_location(
        candidate,
        DOC_LOCATION_RE,
        "CANDIDATE_DOCUMENT_LOCATION_AMBIGUOUS",
        ("client_max_body_size 12m;", "proxy_pass "),
    )
    control = _candidate_location(
        candidate,
        CONTROL_LOCATION_RE,
        "CANDIDATE_CONTROL_LOCATION_AMBIGUOUS",
        ("limit_except GET { deny all; }", "proxy_pass ", "access_log off;"),
    )
    control_fallback = _candidate_location(
        candidate, CONTROL_FALLBACK_RE, "CANDIDATE_CONTROL_FALLBACK_AMBIGUOUS", ("return 404;",)
    )
    patched = _insert_location(text, document, DOC_LOCATION_RE, ADMIN_ANCHOR_RE, "DOCUMENT_LOCATION")
    return _patch_control(patched, control, control_fallback)


def _format_block(block, indent, line_break):
    lines = textwrap.dedent(block).strip("\r\n").splitlines()
    return line_break.join(indent + line if line else "" for line in lines) + line_break


def _patch_control(text, control, fallback):
    control_matches = list(CONTROL_LOCATION_RE.finditer(text))
    if len(control_matches) > 1:
        _fail("CONTROL_LOCATION_DUPLICATE")
    fallback_matches = list(CONTROL_FALLBACK_ANY_RE.finditer(text))
    if len(fallback_matches) > 1:
        _fail("CONTROL_FALLBACK_DUPLICATE")
    control_exact = False
    fallback_exact = False
    control_start = fallback_start = None
    if control_matches:
        start, end = _location_span(text, CONTROL_LOCATION_RE, "CONTROL_LOCATION_AMBIGUOUS")
        if _normalized_block(text[start:end]) != _normalized_block(control):
            _fail("CONTROL_LOCATION_PARTIAL")
        control_exact = True
        control_start = start
    if fallback_matches:
        start, end = _location_span(text, CONTROL_FALLBACK_ANY_RE, "CONTROL_FALLBACK_AMBIGUOUS")
        if _normalized_block(text[start:end]) != _normalized_block(fallback):
            _fail("CONTROL_FALLBACK_PARTIAL")
        fallback_exact = True
        fallback_start = start
    admin_matches = list(ADMIN_FALLBACK_RE.finditer(text))
    if len(admin_matches) != 1:
        _fail("CONTROL_FALLBACK_ANCHOR_AMBIGUOUS")
    admin_start = _line_start(text, admin_matches[0].start())
    if control_exact and fallback_exact and not (control_start < fallback_start < admin_start):
        _fail("CONTROL_BLOCK_ORDER_INVALID")
    if control_exact and not fallback_exact and control_start > admin_start:
        _fail("CONTROL_BLOCK_ORDER_INVALID")
    if fallback_exact and not control_exact and fallback_start > admin_start:
        _fail("CONTROL_BLOCK_ORDER_INVALID")
    if control_exact and fallback_exact:
        return text
    if fallback_exact and not control_exact:
        anchor_start = _line_start(text, fallback_matches[0].start())
    else:
        anchor_start = admin_start
    anchor_line = text[
        anchor_start : text.find("\n", anchor_start) if "\n" in text[anchor_start:] else len(text)
    ]
    indent = re.match(r"[ \t]*", anchor_line).group(0)
    line_break = _newline(text)
    pieces = []
    if not control_exact:
        pieces.append(_format_block(control, indent, line_break))
    if not fallback_exact:
        pieces.append(_format_block(fallback, indent, line_break))
    return text[:anchor_start] + "".join(pieces) + text[anchor_start:]


def append_station_channels(text):
    """Append exactly one ``channels`` alternative to the public station regex."""
    matches = list(STATION_RE.finditer(text))
    if len(matches) != 1:
        _fail("STATION_REGEX_AMBIGUOUS")
    match = matches[0]
    alternatives = match.group("alternatives").split("|")
    if alternatives.count("channels") > 1:
        _fail("STATION_CHANNELS_DUPLICATE")
    if "channels" in alternatives:
        return text
    replacement = match.group("prefix") + match.group("alternatives") + "|channels" + match.group("suffix")
    return text[: match.start()] + replacement + text[match.end() :]


patch_api_locations = append_station_channels


def _read(path):
    path = Path(path)
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise PatchError("INPUT_UNREADABLE") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        _fail("INPUT_NOT_REGULAR")
    if info.st_size > MAX_BYTES:
        _fail("INPUT_TOO_LARGE")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PatchError("INPUT_UNREADABLE") from exc


def _entry(name, source, candidate, transform):
    before = _read(source)
    candidate_text = _read(candidate)
    after = transform(before, candidate_text)
    return {
        "name": name,
        "source": str(Path(source).absolute()),
        "candidate": str(Path(candidate).absolute()),
        "before_sha256": hashlib.sha256(before.encode("utf-8")).hexdigest(),
        "after_sha256": hashlib.sha256(after.encode("utf-8")).hexdigest(),
        "candidate_sha256": hashlib.sha256(candidate_text.encode("utf-8")).hexdigest(),
        "changed": before != after,
    }


def _api_transform(before, candidate):
    if append_station_channels(candidate) != candidate:
        _fail("CANDIDATE_STATION_CHANNELS_MISSING")
    return append_station_channels(before)


def dry_run(
    route_map, route_map_candidate, relay, relay_candidate, edge, edge_candidate, api_locations, api_candidate
):
    entries = [
        _entry("admin_route_map", route_map, route_map_candidate, patch_route_map),
        _entry("iot_relay_vhost", relay, relay_candidate, patch_vhost),
        _entry("edge_vhost", edge, edge_candidate, patch_vhost),
    ]
    entries.append(_entry("public_api_locations", api_locations, api_candidate, _api_transform))
    return {"status": "DRY_RUN", "safe_to_apply": True, "files": entries}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route-map", "--admin-route-map", dest="route_map", required=True, type=Path)
    parser.add_argument(
        "--route-map-candidate",
        "--admin-route-map-candidate",
        dest="route_map_candidate",
        required=True,
        type=Path,
    )
    parser.add_argument("--relay", "--relay-vhost", dest="relay", required=True, type=Path)
    parser.add_argument(
        "--relay-candidate", "--relay-vhost-candidate", dest="relay_candidate", required=True, type=Path
    )
    parser.add_argument("--edge", "--edge-vhost", dest="edge", required=True, type=Path)
    parser.add_argument(
        "--edge-candidate", "--edge-vhost-candidate", dest="edge_candidate", required=True, type=Path
    )
    parser.add_argument("--api-locations", required=True, type=Path)
    parser.add_argument(
        "--api-locations-candidate",
        "--api-candidate",
        dest="api_locations_candidate",
        required=True,
        type=Path,
    )
    args = parser.parse_args(argv)
    try:
        result = dry_run(
            args.route_map,
            args.route_map_candidate,
            args.relay,
            args.relay_candidate,
            args.edge,
            args.edge_candidate,
            args.api_locations,
            args.api_locations_candidate,
        )
    except PatchError as exc:
        print(json.dumps({"status": "BLOCKED", "reason": exc.code}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
