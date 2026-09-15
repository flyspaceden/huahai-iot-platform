import importlib.util
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('routepatch', Path(__file__).resolve().parents[1] / 'scripts/patch_mqtt_admin_route_map.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_patch_preserves_other_routes_and_is_idempotent():
    base = module.MARKER + '\n    default 0;\n    "~^GET:/api/iot/admin/v1/aquaculture-real$" 1;\n}\n'
    result = module.patch(base)
    assert result.replace('\n' + '\n'.join(module.ROUTES), '', 1) == base
    assert module.patch(result) == result


def test_partial_rules_are_not_overwritten():
    with pytest.raises(ValueError):
        module.patch(module.MARKER + '\n default 0;\n "~^GET:/mqtt/anything" 1;\n}')
