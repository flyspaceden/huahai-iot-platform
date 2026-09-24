import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "install_ed1_v2_edge_header_fix", ROOT / "scripts/install_ed1_v2_edge_header_fix.py"
)
PATCH = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(PATCH)
EDGE = (ROOT / "deploy/nginx-admin-edge-vhost.conf.example").read_bytes()


def test_patches_only_control_download_location():
    old = EDGE.replace(PATCH.DIRECTIVE.encode(), b"")
    candidate = PATCH.patched(old)
    assert candidate == EDGE
    with pytest.raises(ValueError, match="CONTROL_LOCATION_CHANGED"):
        PATCH.patched(candidate)


def test_rejects_missing_edge_header_and_ambiguous_control_location():
    old = EDGE.replace(PATCH.DIRECTIVE.encode(), b"")
    with pytest.raises(ValueError, match="EDGE_NOSNIFF_MISSING"):
        PATCH.patched(old.replace(b'add_header X-Content-Type-Options "nosniff" always;', b""))
    marker = PATCH.CONTROL_MARKER.encode()
    with pytest.raises(ValueError, match="CONTROL_LOCATION_NOT_UNIQUE"):
        PATCH.patched(old + b"\n" + marker)
