"""盒子上的 MicroPython 没有内置错误类的 __init__（2026-12-14 ED2 实物验出）。

一调用就变成 AttributeError，专门接住这种错误的恢复步骤就不会走到。
"""

import ast
import builtins
from pathlib import Path

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware"


def _native_errors():
    errors = vars(builtins).items()
    return {name for name, value in errors if isinstance(value, type) and issubclass(value, BaseException)}


def test_firmware_never_calls_init_of_a_builtin_error():
    native = _native_errors()
    found = []
    files = (
        sorted((FIRMWARE / "ed1_v2").glob("*.py"))
        + sorted((FIRMWARE / "ed1_v1").glob("*.py"))
        + sorted((FIRMWARE / "ed2_checks").glob("*.py"))
    )
    assert files
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "__init__"
                and isinstance(node.value, ast.Name)
                and node.value.id in native
            ):
                found.append(f"{path.name}:{node.lineno}")
    assert found == []


def test_firmware_never_uses_string_methods_the_box_does_not_have():
    """`isascii` 在盒子上没有：一只探头读失败，整份运行报告就发不出去。"""
    missing = ("isascii", "isalnum", "isidentifier", "isprintable", "removeprefix", "removesuffix", "casefold")
    found = []
    for path in sorted((FIRMWARE / "ed1_v2").glob("*.py")) + sorted((FIRMWARE / "ed2_checks").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr in missing:
                found.append(f"{path.name}:{node.lineno}")
    assert found == []
