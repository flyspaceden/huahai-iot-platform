#!/usr/bin/env python3
"""CI 改动分流与判档（只用标准库，docs-only 时不需要装任何依赖）。

输出：
- scope：docs-only / web / python / both（决定 CI 跑哪些 job）
- tier：L0 / L1 / L2（机器初筛，规则见 docs/operations/release-tiers.md；人只能往高调）
- l2_hits：命中的 L2 路径
- web_files：admin-web 下改动的文件（给 vitest related 用）；web_full=true 时全跑 vitest

用法（CI）：python3 scripts/ci/scope.py --base <sha> --head <sha> --event pull_request|push
本地试判：python3 scripts/ci/scope.py --files a.py docs/x.md
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field

IMAGE = re.compile(r"\.(?:png|jpe?g|webp|gif|svg)$", re.I)

# L2：命中任一即高风险（与 docs/operations/release-tiers.md 的清单保持一致）
L2_PREFIXES = (
    "sql/", "deploy/", "firmware/", ".github/", "scripts/release/", "scripts/ci/",
)
L2_EXACT = {
    "pyproject.toml", "uv.lock", "admin-web/package.json", "admin-web/package-lock.json",
    "AGENTS.md", "CLAUDE.md", "REVIEW.md", "docs/operations/release-tiers.md",
}
# 代码文件名里出现这些词：权限/IAM/登录/会话/鉴权、设备与网关接入、会给真人发消息的通知
L2_NAME = re.compile(
    r"(?:auth|iam|login|session|permission|security|credential|password|role|access|"
    r"mqtt|gateway|wechat|notif|alert_delivery|alert_channels|oa_binding|phone_runtime|sms|insurer)",
    re.I,
)
# 新增或删除的代码行里出现这些鉴权特征也算 L2（文件名看不出来的权限改动；删掉一道权限检查同样危险）。
# require( 含 _require(（alert_rule_history._require 是鉴权包装）；宁可多判也不漏判
L2_CONTENT = re.compile(
    r"(?<![A-Za-z0-9])_?require\(|\.require\(|permission_code|_FORBIDDEN|organization_scopes|station_scopes|INSURER_"
)
CODE = re.compile(r"\.(?:py|ts|tsx|js|mjs|cjs|sh|sql|conf|service|example|json|toml|lock|ya?ml)$", re.I)
# admin-web 里改动后需要全跑 vitest 的配置文件
WEB_FULL = re.compile(r"^admin-web/(?:package(?:-lock)?\.json|vite\.config\.ts|tsconfig[^/]*\.json|src/test/)")


def is_doc(path: str) -> bool:
    """文档：任意 .md，或 docs/ 下的图片。"""
    return path.endswith(".md") or (path.startswith("docs/") and bool(IMAGE.search(path)))


# admin-web 直接 import 的仓库外目录（知识库数据、病原图片、测试夹具）
WEB_SHARED = ("src/huahai_iot_admin/data/", "tests/fixtures/")


def is_web(path: str) -> bool:
    return path.startswith("admin-web/")


def _l2_path(path: str) -> bool:
    if path in L2_EXACT or path.startswith(L2_PREFIXES):
        return True
    if is_doc(path) or IMAGE.search(path):
        return False
    name = path.rsplit("/", 1)[-1]
    return bool(CODE.search(path) and L2_NAME.search(name))


def l2_hit(paths) -> list[str]:
    """只按路径判 L2，返回命中的路径（保持顺序、去重）。供 scripts/release/deploy.py 导入，签名保持稳定。"""
    if isinstance(paths, str):
        paths = [paths]
    return [p for p in dict.fromkeys(paths) if _l2_path(p)]


def l2_content_hit(added_lines: dict[str, str]) -> list[str]:
    """按改动行内容判 L2：added_lines 为 {文件: 该文件全部新增和删除行}，返回命中的文件。
    供 scripts/release/deploy.py 导入，签名保持稳定。"""
    # 测试文件里断言权限码很常见，不据此升档
    return [p for p, text in added_lines.items()
            if not is_doc(p) and CODE.search(p) and not _is_test(p) and L2_CONTENT.search(text)]


def _is_test(path: str) -> bool:
    return path.startswith("tests/") or bool(re.search(r"\.(?:test|spec)\.[jt]sx?$|(?:^|/)test_[^/]*\.py$", path))


def l0_file(path: str) -> bool:
    """L0 候选：文档、图片、admin-web 样式。"""
    return is_doc(path) or bool(IMAGE.search(path)) or (is_web(path) and path.endswith(".css"))


@dataclass
class Scope:
    scope: str
    tier: str
    web: bool
    python: bool
    web_full: bool = False
    web_tests: str = "none"
    web_files: list[str] = field(default_factory=list)
    l2_hits: list[str] = field(default_factory=list)
    reason: str = ""


def classify(files, *, added=(), deleted=(), docs_referenced_by=(), added_lines=None,
             force_full=False, reason="") -> Scope:
    """纯函数：按改动文件判出 scope 与档位。

    docs_referenced_by：读取了改动文档的代码/测试路径；added_lines：{文件: 新增和删除行文本}，用于按内容判 L2。
    """
    files = sorted(set(files))
    added, deleted = set(added), set(deleted)
    if force_full or not files:
        return Scope("both", "L2", True, True, True, "full", [], [], reason or "无法确定改动范围，按全量检查")
    hits = l2_hit(files)
    hits += [f"{f}（改动行含鉴权特征）" for f in l2_content_hit(added_lines or {}) if f not in hits]
    web_files = [f for f in files if is_web(f)]
    web = (bool(web_files) or any(f.startswith(WEB_SHARED) for f in files)
           or any(is_web(r) for r in docs_referenced_by))
    python = any(not is_doc(f) and not is_web(f) for f in files) or any(
        not is_web(r) for r in docs_referenced_by)
    # CI 自身或分流脚本改了：两边都跑，确认流水线本身可用
    if any(f.startswith((".github/", "scripts/ci/")) for f in files):
        web = python = True
    # 改了被网页读取的文档：web_files 可能为空，直接全跑 vitest，保证读取方测试真的执行
    web_full = (any(WEB_FULL.search(f) or f.startswith((".github/", "scripts/ci/") + WEB_SHARED) for f in files)
                or any(is_web(r) for r in docs_referenced_by))
    scope = "both" if web and python else "web" if web else "python" if python else "docs-only"

    if hits:
        tier = "L2"
    elif (len(files) <= 10 and all(l0_file(f) for f in files)
          and not any(f in added and not (is_doc(f) or IMAGE.search(f)) for f in files)
          and not any(f in deleted and not is_doc(f) for f in files)):
        tier = "L0"
    else:
        tier = "L1"
    # 网页单测：full 全跑 / related 只跑受影响 / none 不跑（L0 且无需全跑）
    web_tests = "none" if not web else "full" if web_full else "none" if tier == "L0" else "related"
    return Scope(scope, tier, web, python, web_full, web_tests, web_files, hits, reason)


def _git(*args: str) -> str:
    # 在仓库根目录执行，路径参数一律相对仓库根
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], check=True, capture_output=True,
                         text=True).stdout.strip()
    return subprocess.run(["git", "-C", top, *args], check=True, capture_output=True, text=True).stdout


def _names(*args: str) -> list[str]:
    return [n for n in _git("diff", "--no-renames", "--name-only", "-z", *args).split("\0") if n]


def parse_changed_lines(diff_text: str) -> dict[str, str]:
    """从 `git diff --unified=0` 输出取每个文件的新增行和删除行（跳过 ---/+++ 文件头）。
    纯函数，供 scripts/release/deploy.py 导入。删除的文件按 --- a/ 的路径记。"""
    result: dict[str, list[str]] = {}
    current = None
    in_header = False
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            current, in_header = None, True
        elif in_header and line.startswith("--- "):
            if line.startswith("--- a/"):
                current = line[6:]
        elif in_header and line.startswith("+++ "):
            if line.startswith("+++ b/"):
                current = line[6:]
        elif line.startswith("@@"):
            in_header = False
        elif not in_header and current and line[:1] in ("+", "-"):
            result.setdefault(current, []).append(line[1:])
    return {path: "\n".join(lines) for path, lines in result.items()}


def _added_lines(start: str, head: str, files: list[str]) -> dict[str, str]:
    """取每个代码文件在 diff 里的新增行和删除行。"""
    if not files:
        return {}
    return parse_changed_lines(_git("diff", "--no-renames", "--unified=0", start, head, "--", *files))


def from_git(base: str, head: str, event: str) -> Scope:
    try:
        if not re.fullmatch(r"[0-9a-f]{40}", base or "") or re.fullmatch(r"0{40}", base):
            raise ValueError("缺少比较基线（新分支或首次推送）")
        start = _git("merge-base", base, head).strip() if event == "pull_request" else base
        files = _names(start, head)
        added = _names("--diff-filter=A", start, head)
        deleted = _names("--diff-filter=D", start, head)
        # 被代码或测试读取的文档改了，也要跑读取方的检查
        readers: list[str] = []
        docs = [f for f in files if is_doc(f)]
        if docs:
            # 完整路径，或带引号的文件名（测试常写成 ROOT / "docs" / "DEPLOYMENT.md"）
            pats = [x for d in docs for x in ("-e", d, "-e", '"' + d.rsplit("/", 1)[-1] + '"')]
            try:
                out = _git("grep", "-l", "-F", *pats, head, "--", ".", ":!*.md")
                readers = [line.split(":", 1)[1] for line in out.splitlines() if ":" in line]
            except subprocess.CalledProcessError:
                readers = []
        return classify(files, added=added, deleted=deleted, docs_referenced_by=readers,
                        added_lines=_added_lines(start, head, [f for f in files if not is_doc(f)]))
    except (subprocess.CalledProcessError, ValueError) as error:
        return classify([], force_full=True, reason=f"无法比较改动（{error}），按全量检查")


def summary_markdown(result: Scope) -> str:
    lines = [
        "## 改动分流与判档",
        "",
        f"- 机器判档：**{result.tier}**（初筛，只能往高调；规则见 `docs/operations/release-tiers.md`）",
        f"- 检查范围：`{result.scope}`（网页：{'是' if result.web else '否'}，Python：{'是' if result.python else '否'}）",
    ]
    if result.web:
        label = {"full": "全跑 vitest", "related": "vitest related（只跑受影响用例）", "none": "不跑单测（L0）"}
        lines.append(f"- 网页测试：{label[result.web_tests]}")
    if result.reason:
        lines.append(f"- 说明：{result.reason}")
    if result.l2_hits:
        lines += ["", "命中的 L2 路径：", ""] + [f"- `{h}`" for h in result.l2_hits]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base")
    parser.add_argument("--head")
    parser.add_argument("--event", default="pull_request")
    parser.add_argument("--files", nargs="*")
    args = parser.parse_args(argv)
    result = classify(args.files) if args.files is not None else from_git(args.base, args.head, args.event)

    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"scope={result.scope}\ntier={result.tier}\n")
            fh.write(f"web={str(result.web).lower()}\npython={str(result.python).lower()}\n")
            fh.write(f"web_full={str(result.web_full).lower()}\nweb_tests={result.web_tests}\n")
            fh.write(f"web_files={json.dumps(result.web_files, ensure_ascii=False)}\n")
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(summary_markdown(result))
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
