import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("phec5_release", ROOT / "scripts/build_phec5_release.py")
RELEASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RELEASE)


def test_only_existing_parser_and_registry_are_staged_with_all_importing_consumers():
    assert len(RELEASE.BEFORE) == 2 and all(RELEASE.BEFORE.values())
    wrapper = RELEASE.runtime_wrapper("a" * 64)
    compile(wrapper, "phec5-wrapper", "exec")
    assert "huahai-iot.service" in wrapper and "huahai-iot-admin.service" in wrapper
    assert "huahai-mqtt-ingest.service" in wrapper and "huahai-document-worker.service" in wrapper
    assert "mkdir(mode=0o700,exist_ok=True)" in wrapper
    assert "if '--apply' in sys.argv" in wrapper
    assert not any("firmware" in path for path in RELEASE.BEFORE)
