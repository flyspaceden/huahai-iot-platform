import ast
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/ed1_v2_vendor_boot_readonly.py'
spec = importlib.util.spec_from_file_location('vendor_boot_probe', SCRIPT)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

def test_startup_call_shape_survives_but_unrelated_literals_and_sensitive_lines_do_not():
    assert probe.redact_source("exec(open('main.py').read(), {'__name__': 'main'})") == "exec(open('main.py').read(), {'__name__': 'main'})"
    assert probe.redact_source('lte.connect("private-value")') == 'lte.connect("<literal>")'
    assert probe.redact_source('main.run() # hidden-comment') == 'main.run() '
    assert probe.redact_source('password = 123456; main.run()') == '<sensitive line omitted>'
    assert probe.redact_source('main_config = "escaped\\\"value"') == 'main_config = "<literal>"'

def test_probe_does_not_execute_vendor_code_or_change_device_state():
    tree = ast.parse(SCRIPT.read_text())
    forbidden = {'exec', 'eval', 'reset', 'connect', 'connect_unb', 'active', 'UART', 'write', 'remove', 'rename', 'mkdir', '__import__'}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise AssertionError('probe must not import device startup modules')
        if isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ''
            assert name not in forbidden
            if name == 'open':
                assert isinstance(node.args[1], ast.Constant) and node.args[1].value == 'rb'

def test_entrypoint_after_hundreds_of_factory_helpers_is_always_included():
    lines = ['if True:'] * 600 + ["exec(open('main.py').read())"] + ['factory_tick()'] * 100
    selected, references = probe.focused_lines(lines)
    assert references == 1
    assert 600 in selected  # Outside the final 80 lines, but still retained.
    assert 700 in selected  # The file's actual final calls also remain visible.
    assert 0 not in selected
