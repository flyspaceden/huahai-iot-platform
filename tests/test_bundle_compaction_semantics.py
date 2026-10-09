import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "network_bundle_builder", ROOT / "scripts/build_ed1_v2_bundle.py"
)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@pytest.mark.parametrize(
    "source,call",
    [
        (
            "def example(callback=lambda long_name: long_name):\n long_name=7\n return long_name+long_name+long_name\n",
            lambda n: n["example"](),
        ),
        (
            "long_global=17\ndef example():\n values=[long_global*2 for long_global in range(3)]\n return values,long_global\n",
            lambda n: n["example"](),
        ),
        (
            "def example(long_parameter,*,other_parameter=2):\n local_value=long_parameter+other_parameter\n return long_parameter+local_value+local_value\n",
            lambda n: n["example"](long_parameter=5, other_parameter=9),
        ),
        (
            "def example(long_parameter):\n holder=[long_parameter]\n def nested():\n  return holder[0]+long_parameter\n return nested()\n",
            lambda n: n["example"](7),
        ),
        (
            "def example(long_parameter):\n local_value=long_parameter+1\n return locals()\n",
            lambda n: n["example"](7),
        ),
        (
            "def example(long_parameter):\n values=[long_parameter+index for index in range(4)]\n return values,long_parameter\n",
            lambda n: n["example"](7),
        ),
    ],
)
def test_compacted_code_preserves_scopes_keywords_and_reflective_locals(source, call):
    original = {}
    compacted = {}
    exec(source, original)
    raw, _ = builder.compact_application_source(source.encode())
    exec(raw, compacted)
    assert call(original) == call(compacted)
