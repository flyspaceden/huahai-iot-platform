"""The vendor MicroPython image does not expose built-in error __init__."""

import ast
import importlib.util
from pathlib import Path

import pytest

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware" / "ed1_v2"
ERRORS = (
    ("application", "ApplicationError", ValueError),
    ("network_runtime", "NetworkRuntimeError", OSError),
    ("control_runtime", "ControlRuntimeError", ValueError),
    ("config_store", "ConfigStoreError", ValueError),
    ("scheduler", "SchedulerError", ValueError),
    ("app_slots", "AppSlotsError", ValueError),
    ("mqtt_outbox", "OutboxError", ValueError),
    ("template_codec", "TemplateCodecError", ValueError),
)


@pytest.mark.parametrize("filename,class_name,base", ERRORS)
def test_device_error_construction_never_calls_missing_builtin_init(filename, class_name, base, monkeypatch):
    path = FIRMWARE / f"{filename}.py"
    monkeypatch.syspath_prepend(str(FIRMWARE))
    tree = ast.parse(path.read_text(encoding="utf-8"))
    klass = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    constructor = next(
        node for node in klass.body if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    for node in ast.walk(constructor):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr == "__init__" and isinstance(node.func.value, ast.Name):
            assert node.func.value.id not in {"ValueError", "OSError", "Exception"}

    spec = importlib.util.spec_from_file_location(f"_ed1_error_{filename}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    error = getattr(module, class_name)("SAFE_REASON")
    assert isinstance(error, base)
    assert error.reason_code == "SAFE_REASON"
    assert str(error) == "SAFE_REASON"
