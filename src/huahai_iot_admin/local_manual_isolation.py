"""Bounded local parser subprocess. No credentials or model provider are passed."""

import base64
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from .sensor_documents import MAX_DOCUMENT_BYTES, SensorDocumentError

_SLOTS = threading.BoundedSemaphore(2)
_CHILD = r"""
import base64, dataclasses, json, resource, socket, ssl, sys
resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
if sys.platform == "linux":
    resource.setrlimit(resource.RLIMIT_AS, (768 * 1024 * 1024, 768 * 1024 * 1024))
def deny_network(*args, **kwargs):
    raise RuntimeError("LOCAL_NETWORK_DISABLED")
socket.socket = deny_network
socket.create_connection = deny_network
socket.getaddrinfo = deny_network
sys.path.insert(0, sys.argv[1])
try:
    from huahai_iot_admin.local_manual_parser import parse_manual, LocalParseError
    payload = json.loads(sys.stdin.buffer.read(12 * 1024 * 1024))
    result = parse_manual(base64.b64decode(payload["data"], validate=True), payload["media_type"])
    output = dataclasses.asdict(result)
    output = {key: output[key] for key in ("pages", "unreadable_pages", "truncated", "needs_review")}
    print(json.dumps({"result": output}, ensure_ascii=False))
except ImportError:
    print(json.dumps({"error": "LOCAL_PARSER_UNAVAILABLE"}))
except LocalParseError as error:
    print(json.dumps({"error": error.code}))
except Exception:
    print(json.dumps({"error": "LOCAL_DOCUMENT_INVALID"}))
"""


def _privilege_options():
    if sys.platform == "linux" and os.geteuid() == 0:
        import pwd

        account = pwd.getpwnam("nobody")
        return {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}
    return {}


def parse_isolated(content: bytes, media_type: str) -> dict:
    if type(content) is not bytes or not 0 < len(content) <= MAX_DOCUMENT_BYTES:
        raise SensorDocumentError("DOCUMENT_SIZE_INVALID")
    if not _SLOTS.acquire(blocking=False):
        raise SensorDocumentError("LOCAL_PARSER_BUSY")
    try:
        payload = json.dumps({"data": base64.b64encode(content).decode(), "media_type": media_type}).encode()
        child = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _CHILD, str(Path(__file__).resolve().parents[1])],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": os.defpath, "LANG": "C.UTF-8"},
            cwd="/",
            timeout=8,
            check=False,
            **_privilege_options(),
        )
        if child.returncode or len(child.stdout) > 512 * 1024:
            raise SensorDocumentError("LOCAL_DOCUMENT_PARSE_FAILED")
        response = json.loads(child.stdout)
        if "error" in response:
            code = response["error"]
            code = {
                "PDF_PARSER_UNAVAILABLE": "LOCAL_PARSER_UNAVAILABLE",
                "UNSUPPORTED_MEDIA_TYPE": "LOCAL_DOCUMENT_UNSUPPORTED",
                "ENCRYPTED_DOCUMENT": "LOCAL_DOCUMENT_ENCRYPTED",
                "UNSUPPORTED_EXTERNAL_CONTENT": "LOCAL_DOCUMENT_UNSAFE",
                "UNSUPPORTED_EXTERNAL_RELATIONSHIP": "LOCAL_DOCUMENT_UNSAFE",
                "UNSUPPORTED_EMBEDDED_CONTENT": "LOCAL_DOCUMENT_UNSAFE",
                "UNSAFE_XML": "LOCAL_DOCUMENT_UNSAFE",
                "ZIP_ENTRY_LIMIT": "LOCAL_DOCUMENT_LIMIT",
                "ZIP_DECOMPRESSED_LIMIT": "LOCAL_DOCUMENT_LIMIT",
                "ZIP_COMPRESSION_RATIO_LIMIT": "LOCAL_DOCUMENT_LIMIT",
                "INPUT_TOO_LARGE": "LOCAL_DOCUMENT_LIMIT",
                "PAGE_LIMIT": "LOCAL_DOCUMENT_LIMIT",
                "PAGE_LIMIT_EXCEEDED": "LOCAL_DOCUMENT_LIMIT",
                "MALFORMED_MEDIA": "LOCAL_DOCUMENT_INVALID",
            }.get(code, code)
            allowed = {
                "LOCAL_PARSER_UNAVAILABLE",
                "LOCAL_DOCUMENT_NO_TEXT",
                "LOCAL_DOCUMENT_INVALID",
                "LOCAL_DOCUMENT_UNSUPPORTED",
                "LOCAL_DOCUMENT_ENCRYPTED",
                "LOCAL_DOCUMENT_LIMIT",
                "LOCAL_DOCUMENT_UNSAFE",
            }
            raise SensorDocumentError(code if code in allowed else "LOCAL_DOCUMENT_PARSE_FAILED")
        value = response.get("result")
        if not isinstance(value, dict) or not isinstance(value.get("pages"), list):
            raise SensorDocumentError("LOCAL_DOCUMENT_PARSE_FAILED")
        return value
    except subprocess.TimeoutExpired as error:
        raise SensorDocumentError("LOCAL_PARSER_TIMEOUT") from error
    except SensorDocumentError:
        raise
    except Exception as error:
        raise SensorDocumentError("LOCAL_DOCUMENT_PARSE_FAILED") from error
    finally:
        _SLOTS.release()
