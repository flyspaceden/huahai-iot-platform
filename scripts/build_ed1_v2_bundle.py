"""Build a reviewable ED1 V2 manual-install bundle.

The script copies only repository-reviewed source files and the public CA
certificate.  It does not read device credentials, contact a network, flash
firmware, or install files onto a board.  The generated app manifest excludes
the stable root launcher and all protected credential/queue files.
"""

import argparse
import ast
import collections
import copy
import hashlib
import io
import json
import shutil
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "release" / "ed1-v2-manual-bundle"
PACKAGE_FILES = (
    "application.py",
    "control_runtime.py",
    "mqtt_outbox.py",
    "network_runtime.py",
    "scheduler.py",
    "template_codec.py",
)
ED1_MODELS = ("ED1-V1", "ED1-V2")
# 只打进这个型号的文件
MODEL_FILES = {
    "ED2-V1": (
        "board_ed2.py", "multi_bus.py", "segment_outbox.py",
        "camera_store.py", "camera_dahua.py", "camera_hw.py", "camera_uplink.py", "camera_worker.py",
        "camera_ptz.py", "net_link.py", "net_switch.py",
    ),
}
ROOT_FILES = ("main.py", "app_slots.py", "config_store.py", "config.example.py")
V1_SUPPORT_FILES = ("hh_mqtt_base.py", "wifi_runtime.py", "telemetry_clock.py", "UMQTT_LICENSE")
V2_SUPPORT_FILES = ("credential_store.py",)  # controlled identity-maintenance install, outside OTA
PUBLIC_CA_FILE = "isrgrootx1.pem"
PACKAGE_SCHEMA = "HH-APP-PACKAGE-v1"
MAX_FILE_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 128 * 1024  # 没有单独列出的型号都用这个
PACKAGE_LIMITS = {"ED2-V1": 256 * 1024}


class BundleError(ValueError):
    pass


class _StripDocs(ast.NodeTransformer):
    def visit_Module(self, node):
        self.generic_visit(node)
        if (
            node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            node.body.pop(0)
        if not node.body:
            node.body.append(ast.Pass())
        return node

    visit_FunctionDef = visit_Module
    visit_AsyncFunctionDef = visit_Module
    visit_ClassDef = visit_Module


def _pool_repeated_strings(tree):
    """Share repeated literals without changing their values or source ABI.

    The generated package is verified by expanding every pool reference back
    to its original literal before comparison with the reviewed source AST.
    F-string fragments and match patterns are intentionally left alone.
    """

    class Collector(ast.NodeVisitor):
        def __init__(self):
            self.counts = collections.Counter()

        def visit_Constant(self, node):
            if isinstance(node.value, str):
                self.counts[node.value] += 1

        def visit_JoinedStr(self, node):
            return None

        def visit_MatchValue(self, node):
            return None

    collector = Collector()
    collector.visit(tree)
    occupied = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    occupied.update(node.arg for node in ast.walk(tree) if isinstance(node, ast.arg))
    literals = {}
    for value, count in collector.counts.items():
        index = len(literals)
        name = f"_s{index}"
        while name in occupied:
            index += 1
            name = f"_s{index}"
        # Account for one assignment and keep a useful margin for unparse.
        if count * (len(repr(value)) - len(name)) <= len(repr(value)) + len(name) + 4:
            continue
        literals[value] = name
        occupied.add(name)
    if not literals:
        return tree

    class Pooler(ast.NodeTransformer):
        def visit_Constant(self, node):
            if isinstance(node.value, str) and node.value in literals:
                return ast.copy_location(ast.Name(id=literals[node.value], ctx=ast.Load()), node)
            return node

        def visit_JoinedStr(self, node):
            return node

        def visit_MatchValue(self, node):
            return node

    original = copy.deepcopy(tree)
    tree = Pooler().visit(tree)
    assignments = [
        ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=ast.Constant(value=value))
        for value, name in literals.items()
    ]
    insert_at = 0
    while (insert_at < len(tree.body) and isinstance(tree.body[insert_at], ast.ImportFrom)
           and tree.body[insert_at].module == "__future__"):
        insert_at += 1
    tree.body[insert_at:insert_at] = assignments
    ast.fix_missing_locations(tree)

    restored = copy.deepcopy(tree)
    del restored.body[insert_at:insert_at + len(assignments)]
    reverse = {name: value for value, name in literals.items()}

    class Restore(ast.NodeTransformer):
        def visit_Name(self, node):
            if isinstance(node.ctx, ast.Load) and node.id in reverse:
                return ast.copy_location(ast.Constant(value=reverse[node.id]), node)
            return node

    if ast.dump(Restore().visit(restored)) != ast.dump(original):
        raise BundleError("STRING_POOL_CHANGED_EXECUTABLE_AST")
    return tree


def _shorten_nonreflective_locals(tree):
    """Shorten only ordinary local bindings, with an exact inverse-AST check.

    Public parameter names, globals, nested/closure scopes and functions that
    inspect their local namespace are left untouched. The shipped Python keeps
    the same executable tree after reversing these private spelling changes.
    """
    original = copy.deepcopy(tree)
    inverse = {}
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body_nodes = [node for statement in function.body for node in ast.walk(statement)]
        if any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef))
            for node in body_nodes
        ):
            continue
        if any(isinstance(node, (ast.Global, ast.Nonlocal, ast.Match,
                                 ast.Import, ast.ImportFrom, ast.AnnAssign)) for node in body_nodes):
            continue
        if any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in {"locals", "globals", "vars", "eval", "exec"}
            for node in body_nodes
        ):
            continue
        parameters = {
            arg.arg for arg in (*function.args.posonlyargs, *function.args.args,
                                *function.args.kwonlyargs)
        }
        if function.args.vararg:
            parameters.add(function.args.vararg.arg)
        if function.args.kwarg:
            parameters.add(function.args.kwarg.arg)
        exception_names = {node.name for node in body_nodes if isinstance(node, ast.ExceptHandler)}
        occupied = ({node.id for node in body_nodes if isinstance(node, ast.Name)}
                    | parameters | exception_names)
        loads = collections.Counter(node.id for node in body_nodes if isinstance(node, ast.Name))
        bound = {
            node.id for node in body_nodes
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
        }
        mapping = {}
        for name in sorted(bound, key=lambda item: (-(len(item) - 1) * loads[item], item)):
            if (len(name) < 4 or loads[name] < 2 or name in parameters
                    or name in exception_names or name.startswith("__")):
                continue
            alias = next((letter for letter in alphabet if letter not in occupied), None)
            if alias is None:
                break
            mapping[name] = alias
            occupied.add(alias)
        if not mapping:
            continue
        for node in body_nodes:
            if isinstance(node, ast.Name) and node.id in mapping:
                node.id = mapping[node.id]
        inverse[(function.lineno, function.name)] = {
            alias: name for name, alias in mapping.items()
        }

    restored = copy.deepcopy(tree)
    for function in ast.walk(restored):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        mapping = inverse.get((function.lineno, function.name), {})
        for node in (item for statement in function.body for item in ast.walk(statement)):
            if isinstance(node, ast.Name) and node.id in mapping:
                node.id = mapping[node.id]
    if ast.dump(restored) != ast.dump(original):
        raise BundleError("LOCAL_RENAME_CHANGED_EXECUTABLE_AST")
    return tree


def compact_application_source(raw):
    """Remove only comments/docs/optional whitespace, verifying executable AST.

    Source remains readable in Git. The small deployable copy is still Python,
    not architecture/version-specific .mpy bytecode. Firmware using __doc__
    introspection is rejected rather than silently changing its behavior.
    """
    tree = ast.parse(raw.decode("utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "__doc__"
            or isinstance(node, ast.Name)
            and node.id == "__doc__"
            or isinstance(node, ast.Constant)
            and node.value == "__doc__"
        ):
            raise BundleError("DOCSTRING_INTROSPECTION_NOT_COMPACTABLE")
    tree = _pool_repeated_strings(_shorten_nonreflective_locals(_StripDocs().visit(tree)))
    canonical = ast.unparse(tree)
    result, depth, beginning, previous = [], 0, True, None
    words = {tokenize.NAME, tokenize.NUMBER, tokenize.STRING, getattr(tokenize, "FSTRING_START", -1)}
    for token in tokenize.generate_tokens(io.StringIO(canonical).readline):
        kind, value = token.type, token.string
        if kind == tokenize.INDENT:
            depth += 1
            continue
        if kind == tokenize.DEDENT:
            depth -= 1
            continue
        if kind in (tokenize.NL, tokenize.COMMENT, tokenize.ENCODING, tokenize.ENDMARKER):
            continue
        if kind == tokenize.NEWLINE:
            result.append("\n")
            beginning, previous = True, None
            continue
        if beginning:
            result.append(" " * depth)
            beginning = False
        if previous in words and kind in words:
            result.append(" ")
        result.append(value)
        previous = kind
    # Consecutive simple statements in the same suite can share one physical
    # line. This saves repeated indentation without renaming any identifier or
    # altering values/imports. Compound suites are never flattened.
    compact_text = "".join(result)
    interim = ast.parse(compact_text)
    simple_types = (
        ast.Assign,
        ast.AnnAssign,
        ast.AugAssign,
        ast.Expr,
        ast.Return,
        ast.Raise,
        ast.Assert,
        ast.Import,
        ast.ImportFrom,
        ast.Delete,
        ast.Pass,
        ast.Break,
        ast.Continue,
        ast.Global,
        ast.Nonlocal,
    )
    simple_lines = {
        node.lineno
        for node in ast.walk(interim)
        if isinstance(node, simple_types) and node.lineno == node.end_lineno
    }
    combined = []
    last_indent = None
    last_simple = False
    for number, line in enumerate(compact_text.splitlines(), 1):
        indent = len(line) - len(line.lstrip(" "))
        is_simple = number in simple_lines
        if combined and is_simple and last_simple and indent == last_indent:
            combined[-1] += ";" + line.lstrip(" ")
        else:
            combined.append(line)
        last_indent, last_simple = indent, is_simple
    # A one-line suite also permits ``if condition:return value``. Keep all
    # compound bodies otherwise intact; the final AST equivalence gate is
    # mandatory and rejects any transformation that changes Python semantics.
    flattened = []
    index = 0
    while index < len(combined):
        line = combined[index]
        indent = len(line) - len(line.lstrip(" "))
        if index + 1 < len(combined) and line.endswith(":"):
            body = combined[index + 1]
            body_indent = len(body) - len(body.lstrip(" "))
            next_indent = (
                -1
                if index + 2 == len(combined)
                else len(combined[index + 2]) - len(combined[index + 2].lstrip(" "))
            )
            if body_indent > indent and next_indent <= indent and not body.endswith(":"):
                # Compound statements cannot inhabit a simple suite.
                try:
                    body_ast = ast.parse(body.lstrip(" "))
                except SyntaxError:
                    body_ast = None
                if body_ast is not None and all(isinstance(n, simple_types) for n in body_ast.body):
                    flattened.append(line + body.lstrip(" "))
                    index += 2
                    continue
        flattened.append(line)
        index += 1
    compact = ("\n".join(flattened) + "\n").encode("utf-8")
    parsed = ast.parse(compact)
    if ast.dump(tree) != ast.dump(parsed):
        raise BundleError("COMPACTION_CHANGED_EXECUTABLE_AST")
    line_map = {}
    for old, new in zip(ast.walk(tree), ast.walk(parsed), strict=True):
        if isinstance(old, ast.stmt) and hasattr(old, "lineno") and hasattr(new, "lineno"):
            mapped = line_map.setdefault(str(new.lineno), [])
            if old.lineno not in mapped:
                mapped.append(old.lineno)
    return compact, line_map


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _portable_manifest(manifest):
    # This host-side builder emits the same deterministic raw bytes that are
    # written into manifest.json and later supplied unchanged to the device.
    return json.dumps(manifest, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def _copy(source, target):
    if not source.is_file() or source.is_symlink():
        raise BundleError("SOURCE_NOT_REGULAR:" + str(source))
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def build_bundle(
    output_dir=DEFAULT_OUTPUT,
    source_root=ROOT,
    version="1.0.0",
    target_hardware="ED1-V1",
    vendor_firmware_min="1.0.9",
    vendor_firmware_max="1.0.9",
    config_schema="HH-CONFIG-v1",
    min_launcher_version="1.0.0",
    config_template="config.example.py",
):
    """Create a bundle directory and return its manifest/paths.

    ``output_dir`` is a caller-selected build artifact directory.  Existing
    content is rejected so the script cannot silently overwrite a prior
    release or a user's credentials.
    """
    if target_hardware not in ED1_MODELS and target_hardware not in MODEL_FILES:
        raise BundleError("TARGET_HARDWARE_UNSUPPORTED")
    if target_hardware in MODEL_FILES and config_template == "config.example.py":
        # 旧模板的 validate 只认 ED1，打进去要到盒子上才发现。
        raise BundleError("CONFIG_TEMPLATE_UNSUPPORTED")
    output_dir = Path(output_dir)
    source_root = Path(source_root)
    if output_dir.exists():
        if any(output_dir.iterdir()):
            raise BundleError("OUTPUT_DIRECTORY_NOT_EMPTY")
    else:
        output_dir.mkdir(parents=True)
    app_dir = output_dir / "apps" / "candidate"
    root_dir = output_dir / "root"
    support_dir = output_dir / "support"
    app_entries = []
    source_map = {}
    for name in PACKAGE_FILES + MODEL_FILES.get(target_hardware, ()):
        source = source_root / "firmware" / "ed1_v2" / name
        target = app_dir / name
        if not source.is_file() or source.is_symlink():
            raise BundleError("SOURCE_NOT_REGULAR:" + str(source))
        original = source.read_bytes()
        data, line_map = compact_application_source(original)
        if len(data) > MAX_FILE_BYTES:
            raise BundleError("APPLICATION_FILE_EXCEEDS_DEVICE_LIMIT:" + name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        source_map[name] = {
            "source_sha256": _sha256(original),
            "deployed_sha256": _sha256(data),
            "source_lines_by_deployed_line": line_map,
        }
        app_entries.append({"path": name, "size": len(data), "sha256": _sha256(data)})
    app_entries.sort(key=lambda item: item["path"])
    if sum(item["size"] for item in app_entries) > PACKAGE_LIMITS.get(
        target_hardware, MAX_PACKAGE_BYTES
    ):
        raise BundleError("APPLICATION_PACKAGE_EXCEEDS_DEVICE_LIMIT")
    manifest = {
        "schema": PACKAGE_SCHEMA,
        "version": version,
        "target_hardware": target_hardware,
        "vendor_firmware_min": vendor_firmware_min,
        "vendor_firmware_max": vendor_firmware_max,
        "config_schema_min": config_schema,
        "config_schema_max": config_schema,
        "min_launcher_version": min_launcher_version,
        "files": app_entries,
        "total_size": sum(item["size"] for item in app_entries),
    }
    manifest_raw = _portable_manifest(manifest)
    (output_dir / "manifest.json").write_bytes(manifest_raw)
    (output_dir / "manifest.sha256").write_text(_sha256(manifest_raw) + "\n")
    (output_dir / "source-map.json").write_text(json.dumps(source_map, sort_keys=True), encoding="utf-8")
    for name in ROOT_FILES:
        # 模板不管用哪一份，包里都叫 config.example.py。
        source_name = config_template if name == "config.example.py" else name
        _copy(source_root / "firmware" / "ed1_v2" / source_name, root_dir / name)
    for name in V2_SUPPORT_FILES:
        _copy(source_root / "firmware" / "ed1_v2" / name, support_dir / name)
    _copy(source_root / "firmware/ed1_v2/capability_probe.py", output_dir / "preflight/capability_probe.py")
    for name in V1_SUPPORT_FILES:
        _copy(source_root / "firmware" / "ed1_v1" / name, support_dir / name)
    _copy(source_root / "firmware" / "ed1_v1" / PUBLIC_CA_FILE, support_dir / PUBLIC_CA_FILE)
    # V1's verified MQTT context resolves this certificate from device root.
    # Keep an explicit root copy instead of relying on cwd/import search paths.
    _copy(source_root / "firmware" / "ed1_v1" / PUBLIC_CA_FILE, root_dir / PUBLIC_CA_FILE)

    def labelled(text):
        # 说明里的型号跟着包走；ED1 的说明一个字不变。
        if target_hardware in ED1_MODELS:
            return text
        return text.replace("ED1 V2", "ED2 V1").replace("ED1", "ED2")

    (output_dir / "INSTALL.txt").write_text(labelled(
        "ED1 V2 manual bundle. Back up the existing root launcher, V1 config, and queues first.\n"
        "Install the stable root files once, then place only manifest-listed files "
        "in the inactive app slot.\n"
        "Fill a private device_config.py from config.example.py; this bundle "
        "contains no device credentials.\n"
        "Do not flash vendor firmware and do not upload main.py as an application package.\n"),
        encoding="utf-8",
    )
    (output_dir / "安装说明.md").write_text(labelled(
        "# ED1 V2 候选安装包（尚需实机验收）\n\n"
        "此包不含设备密码或控制密钥；不得刷写厂商底层固件。保留原系统运行，先备份再安装。\n\n"
        "0. 先单独运行preflight/capability_probe.py，不要命名为main.py。"
        "它只报告固件、空间和HMAC自检，不改串口或网络；将结果用于首次能力登记。\n"
        "1. 用Thonny连接盒子，把原main.py、device_config.py、依赖和队列完整下载到受保护的电脑目录。"
        "不要清空队列。\n"
        "2. root目录内的文件复制到盒子根目录 `/`，包括公开CA `isrgrootx1.pem`。不删除boot.py或factory.py。\n"
        "3. support目录复制到盒子 `/ed1/support/`；apps/candidate目录复制到 `/ed1/apps/candidate/`。\n"
        "4. manifest.json复制到 `/ed1/manifest.json`。启动器按清单核验后初始化应用槽，不手改槽状态文件。\n"
        "5. 依据config.example.py在本地生成私有 `/device_config.py`，保留既有Wi-Fi和MQTT信息，"
        "加入本设备独立control key及实测固件版本。不要把此文件放入Git或聊天。\n"
        "6. 未完成兼容性核验时保持UPLOAD_ENABLED=False；核验后再启用。"
        "服务端须先部署V2接收、配置服务和本设备精确主题ACL。\n"
        "7. 首次运行检查hello、目标/实际版本、逐通道读取及STORED。"
        "关闭Thonny、拔掉电脑USB，用独立电源冷启动再验收。\n\n"
        "应用文件经过仅删除文档字符串/注释/可省空白的确定性压缩，构建器核对可执行AST一致。"
        "source-map.json对应源代码和部署版hash及行号；容量上限没有扩大。\n"
        "固件兼容、掉电恢复、看门狗和容量仍需在实际ED1上验证，电脑测试不能代替。\n"),
        encoding="utf-8",
    )
    return {
        "output_dir": output_dir,
        "manifest": manifest,
        "manifest_raw": manifest_raw,
        "manifest_sha256": _sha256(manifest_raw),
        "app_dir": app_dir,
        "root_dir": root_dir,
        "support_dir": support_dir,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the ED1 V2 manual-install bundle")
    parser.add_argument("output", nargs="?", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--version", default="1.0.0")
    parser.add_argument("--target-hardware", default="ED1-V1")
    parser.add_argument("--vendor-firmware", default="1.0.9", help="只认这一个厂家固件版本")
    parser.add_argument("--config-template", default="config.example.py")
    args = parser.parse_args(argv)
    result = build_bundle(
        Path(args.output),
        version=args.version,
        target_hardware=args.target_hardware,
        vendor_firmware_min=args.vendor_firmware,
        vendor_firmware_max=args.vendor_firmware,
        config_template=args.config_template,
    )
    print("ED1_V2_BUNDLE_READY", result["output_dir"])
    print("MANIFEST_SHA256", result["manifest_sha256"])
    print("TARGET", args.target_hardware, "TOTAL_SIZE", result["manifest"]["total_size"])
    print("NO_DEVICE_FLASH_NO_SECRETS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
