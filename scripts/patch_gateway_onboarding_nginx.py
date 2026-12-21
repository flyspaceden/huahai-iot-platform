"""Pure, bounded gateway onboarding additions to existing edge/relay configs."""

import re

from patch_sensor_nginx_routes import ADMIN_ANCHOR_RE, _find_close, _find_open, _map_span, _unique_match

UUID_PATTERN = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
PREFIX = "/api/iot/admin/v1/"
ROUTES = (
    ("GET", "gateway-install-bundles"),
    ("GET", "gateway-onboardings"),
    ("POST", "gateway-onboardings"),
    ("GET", "gateway-onboardings/" + UUID_PATTERN),
) + tuple(
    ("POST", "gateway-onboardings/" + UUID_PATTERN + "/" + action)
    for action in ("probe", "prepare", "delivery", "installation-report", "cancel")
)
LINES = tuple('"~^' + method + ":" + PREFIX + path + '$" 1;' for method, path in ROUTES)
DELIVERY_MARKER = "# Private first-install delivery: no response cache or access log."
PORTAL_BLOCK = """    location = /gateway-onboarding {
        limit_except GET HEAD { deny all; }
        try_files /index.html =404;
    }

"""


def delivery_block(expected):
    return f"""
        {DELIVERY_MARKER}
        location ~ "^/api/iot/admin/v1/gateway-onboardings/{UUID_PATTERN}/delivery$" {{
            if ($huahai_admin_route_allowed = 0) {{ return 404; }}
            limit_except POST {{ deny all; }}
            client_max_body_size 1k;
            access_log off;
            proxy_cache off;
            proxy_buffering off;
            proxy_max_temp_file_size 0;
            proxy_pass {expected};
            proxy_read_timeout 30s;
            proxy_send_timeout 30s;
        }}
"""


def patch_routes(text):
    opening, closing = _map_span(text)
    present = [
        line.strip()
        for line in text[opening + 1 : closing].splitlines()
        if "gateway-onboard" in line or "gateway-install-bundles" in line
    ]
    if present:
        if present == list(LINES):
            return text
        raise ValueError("GATEWAY_ROUTES_PARTIAL_OR_CHANGED")
    block = "\n    # Optional gateway onboarding; authentication and API flag remain required.\n"
    return text[: opening + 1] + block + "\n".join("    " + line for line in LINES) + text[opening + 1 :]


def patch_delivery(text, *, edge=False):
    expected = "http://172.17.228.115:18081" if edge else "http://127.0.0.1:8081"
    block = delivery_block(expected)
    if DELIVERY_MARKER in text:
        if text.count(block) != 1 or (edge and text.count(PORTAL_BLOCK) != 1):
            raise ValueError("GATEWAY_DELIVERY_BLOCK_CHANGED")
        return text
    if "gateway-onboardings" in text:
        raise ValueError("GATEWAY_DELIVERY_UNKNOWN_BASELINE")
    match = _unique_match(text, ADMIN_ANCHOR_RE, "GATEWAY_ADMIN_PROXY_ANCHOR")
    opening = _find_open(text, match.start())
    closing = _find_close(text, opening)
    parent = text[opening + 1 : closing]
    upstreams = re.findall(r"(?m)^\s*proxy_pass\s+(http://[^;\s]+);", parent)
    if set(upstreams) != {expected}:
        raise ValueError("GATEWAY_PROXY_TARGET_CHANGED")
    result = text[: opening + 1] + block + text[opening + 1 :]
    if edge:
        if re.search(r"location\s*=\s*/gateway-onboarding\s*\{", result):
            raise ValueError("GATEWAY_PORTAL_UNKNOWN_BASELINE")
        match = _unique_match(result, ADMIN_ANCHOR_RE, "GATEWAY_ADMIN_PROXY_ANCHOR")
        line_start = result.rfind("\n", 0, match.start()) + 1
        result = result[:line_start] + PORTAL_BLOCK + result[line_start:]
    return result
