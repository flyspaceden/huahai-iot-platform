#!/usr/bin/env python3
"""华海农业物联网平台固定发布脚本（后端 systemd drop-in 切换 + 后台网页增量发布）。

用法（在仓库根目录）：
    python3 scripts/release/deploy.py check [--migrations-applied] [--nginx-done] [--deploy-reviewed]
    python3 scripts/release/deploy.py backend --name <短名> [--date YYYYMMDD] [--yes]
    python3 scripts/release/deploy.py web --name <短名> [--date YYYYMMDD] [--yes]
    python3 scripts/release/deploy.py rollback backend --name <短名> [--date YYYYMMDD] [--yes]
    python3 scripts/release/deploy.py rollback web --name <短名> [--date YYYYMMDD] [--yes]

说明见 docs/operations/deploy-script.md。只用 Python 3 标准库。
所有远程命令都是“本机生成好的 bash 脚本经 stdin 传给 bash -s”，不拼多层引号。
默认只打印将执行的远程脚本（dry-run），加 --yes 才真正执行。
本脚本不读取、不输出任何密码或密钥内容（只引用 ssh 私钥路径，由 ssh 自己读取）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import os
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# 配置常量（均可用同名环境变量覆盖；这里没有任何密码）
# ---------------------------------------------------------------------------


def _env(key: str, default: str) -> str:
    return os.environ.get(key, default)


@dataclass(frozen=True)
class Config:
    # 第一跳：边缘服务器（nginx + 后台网页静态文件）
    edge_host: str = _env("HUAHAI_EDGE_HOST", "8.163.16.32")
    edge_user: str = _env("HUAHAI_EDGE_USER", "root")
    edge_key: str = _env("HUAHAI_EDGE_KEY", "~/.ssh/aimaimai_deploy")
    # 第二跳：物联网服务器（从边缘登录，再 sudo -n）
    iot_host: str = _env("HUAHAI_IOT_HOST", "172.17.228.115")
    iot_user: str = _env("HUAHAI_IOT_USER", "huahai-ops")
    iot_key: str = _env("HUAHAI_IOT_KEY", "/etc/huahai-ops-ssh/id_ed25519")
    # 后台公网域名（见 RELEASE_20261203_SPECIES_RUNBOOK.md B4/B5）
    admin_domain: str = _env("HUAHAI_ADMIN_DOMAIN", "iot-admin.huahainongke.com")
    # 物联网服务器路径
    releases_root: str = _env("HUAHAI_RELEASES_ROOT", "/opt/huahai-iot-releases")
    import_root: str = _env("HUAHAI_IMPORT_ROOT", "/data/import/farm-20261107")
    venv_python: str = _env(
        "HUAHAI_VENV_PYTHON", "/opt/huahai-iot-releases/farm-20261107/.venv/bin/python"
    )
    healthz_url: str = _env("HUAHAI_HEALTHZ_URL", "http://127.0.0.1:8081/healthz")
    pg_container: str = _env("HUAHAI_PG_CONTAINER", "huahai-iot-postgres-1")
    # 边缘服务器路径
    web_root: str = _env("HUAHAI_WEB_ROOT", "/var/www/huahai-iot-admin/dist/api")
    # 两台共用
    backup_root: str = _env("HUAHAI_BACKUP_ROOT", "/var/backups")
    # 重启后等待秒数 / 稳定性复查等待秒数
    settle_seconds: int = int(_env("HUAHAI_SETTLE_SECONDS", "15"))
    stable_seconds: int = int(_env("HUAHAI_STABLE_SECONDS", "30"))


# 要切换并重启的 10 个单元（顺序照 runbook B3.1，admin 第一个重启）
UNITS: Tuple[str, ...] = (
    "huahai-iot-admin",
    "huahai-farm-evaluate",
    "huahai-farm-notifications",
    "huahai-farm-quality-reports",
    "huahai-farm-weather",
    "huahai-farm-lab-documents",
    "huahai-farm-pond-map",
    "huahai-farm-koi-routine",
    "huahai-farm-market-export",
    "huahai-farm-water-analysis",
)
# 只加 drop-in、不重启的模板（没有实例在跑）
TEMPLATE_UNITS: Tuple[str, ...] = ("huahai-farm-quality-reports@",)
DROPIN_UNITS: Tuple[str, ...] = UNITS + TEMPLATE_UNITS

# git archive 精简包里的顶层路径（与 runbook B1 相同）
PACKAGE_PATHS: Tuple[str, ...] = (
    "deploy", "pyproject.toml", "README.md", "scripts", "sql", "src", "uv.lock",
)

# 切换后 journal 里不允许出现的字样（runbook B3.3 / B7）
JOURNAL_BAD_PATTERN = "CONTRACT_REQUIRED|MIGRATION_REQUIRED|Traceback|KNOWLEDGE_UNAVAILABLE"

ENTRY_RE = re.compile(r'assets/index-[^"\'\s]*\.js')
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
DATE_RE = re.compile(r"^20\d{6}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
# 允许出现在远程命令行（非脚本体）里的字符；用来防止两跳 ssh 的引号问题
SAFE_ARG_RE = re.compile(r"^[A-Za-z0-9._/@~:=-]+$")


class DeployError(Exception):
    """发布前置条件不满足或执行失败。"""


def say(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# 纯函数：命名、改动分类、闸门
# ---------------------------------------------------------------------------


def validate_name(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise DeployError(f"--name 只能是小写字母/数字/短横线，1–31 个字符：{name!r}")
    return name


def validate_date(date: str) -> str:
    if not DATE_RE.match(date or ""):
        raise DeployError(f"--date 必须是 YYYYMMDD：{date!r}")
    return date


@dataclass(frozen=True)
class Names:
    """一次发布在服务器上用到的所有名字。tag = <日期>-<短名>，与以往发布一致。"""

    name: str
    date: str
    cfg: Config

    @property
    def tag(self) -> str:
        return f"{self.date}-{self.name}"

    @property
    def release_dir(self) -> str:  # /opt/huahai-iot-releases/farm-<日期>-<名>
        return f"{self.cfg.releases_root}/farm-{self.tag}"

    @property
    def release_platform(self) -> str:
        return f"{self.release_dir}/platform"

    @property
    def upload_dir(self) -> str:  # /data/import/farm-20261107/release-<日期>-<名>
        return f"{self.cfg.import_root}/release-{self.tag}"

    @property
    def api_env(self) -> str:
        return f"{self.upload_dir}/api.env"

    @property
    def backup_dir(self) -> str:  # /var/backups/huahai-release-<日期>-<名>
        return f"{self.cfg.backup_root}/huahai-release-{self.tag}"

    @property
    def dropin_list(self) -> str:
        return f"{self.backup_dir}/dropins-{self.name}.txt"

    @property
    def dropin_suffix(self) -> str:
        return f"-{self.name}-{self.date}.conf"


def next_dropin_name(last_file: Optional[str], name: str, date: str) -> str:
    """新 drop-in 文件名 = 目录里排序最后那个文件的前导 z 串再多一个 z + -<名>-<日期>.conf。

    systemd 按文件名字节序合并 drop-in，后者覆盖前者；'z'(0x7a) > '-'(0x2d)，
    所以多一个 z 的文件一定排在最后。
    """
    if not last_file:
        raise DeployError("drop-in 目录为空，不符合预期（以往每个目录都有上一版文件），停止")
    zs = len(last_file) - len(last_file.lstrip("z"))
    if zs == 0:
        raise DeployError(f"drop-in 目录最后一个文件不以 z 开头：{last_file}，不符合约定，停止")
    new = "z" * (zs + 1) + f"-{name}-{date}.conf"
    if not new > last_file:  # Python 字符串比较 = 字节序（均为 ASCII）
        raise DeployError(f"新文件 {new} 排序不在 {last_file} 之后，停止")
    return new


@dataclass
class Changes:
    """线上提交..HEAD 的改动分类。"""

    backend: List[str] = field(default_factory=list)        # src/、scripts/：需要换后端
    migrations: List[str] = field(default_factory=list)     # sql/：迁移需人工按文档执行
    deps: List[str] = field(default_factory=list)           # pyproject.toml / uv.lock：拒绝
    nginx: List[str] = field(default_factory=list)          # deploy/ 下 nginx 相关：人工
    deploy_other: List[str] = field(default_factory=list)   # deploy/ 下其他（单元/env 示例）：人工核对
    web: List[str] = field(default_factory=list)            # admin-web/
    ignored: List[str] = field(default_factory=list)        # 文档、测试等，不进安装包、不影响线上

    @property
    def needs_backend(self) -> bool:
        return bool(self.backend)

    @property
    def needs_web(self) -> bool:
        return bool(self.web)


def classify_changes(paths: Sequence[str]) -> Changes:
    c = Changes()
    for p in paths:
        p = p.strip()
        if not p:
            continue
        if p in ("pyproject.toml", "uv.lock"):
            c.deps.append(p)
        elif p.startswith("sql/"):
            c.migrations.append(p)
        elif p.startswith("deploy/"):
            (c.nginx if "nginx" in p.lower() else c.deploy_other).append(p)
        elif p.startswith(("src/", "scripts/")):
            c.backend.append(p)
        elif p.startswith("admin-web/"):
            c.web.append(p)
        else:
            c.ignored.append(p)
    return c


@dataclass
class RepoState:
    clean: bool
    head: str
    origin_main: str
    online_sha: Optional[str]
    online_is_ancestor: bool


@dataclass
class Flags:
    migrations_applied: bool = False
    nginx_done: bool = False
    deploy_reviewed: bool = False


def evaluate_gate(target: str, repo: RepoState, changes: Changes, flags: Flags) -> Tuple[List[str], List[str]]:
    """返回 (阻止继续的错误列表, 提示列表)。target 是 check / backend / web。"""
    errors: List[str] = []
    notes: List[str] = []
    if not repo.clean:
        errors.append("工作区不干净（git status --porcelain 非空），先提交或清理")
    if repo.head != repo.origin_main:
        errors.append(f"HEAD {repo.head[:12]} 不等于 origin/main {repo.origin_main[:12]}，只能发布 origin/main")
    if not repo.online_sha:
        errors.append("读不到线上 RELEASE-SHA")
    elif not repo.online_is_ancestor:
        errors.append(
            f"线上 {repo.online_sha[:12]} 不是 HEAD 的祖先：线上有 main 里没有的改动，先把它合进 main 再发布"
        )
    if errors:
        return errors, notes

    same = repo.online_sha == repo.head
    if changes.deps:
        errors.append("依赖文件有变化（" + "、".join(changes.deps) + "）：共用 venv 不能自动更新，拒绝，请人工处理")
    if changes.migrations and not flags.migrations_applied:
        errors.append("sql/ 有变化：先按 DEPLOYMENT.md 对应章节人工执行迁移，再加 --migrations-applied")
    if changes.nginx and not flags.nginx_done:
        errors.append("deploy/ 下 nginx 配置有变化：先人工改两层 nginx（或确认无需改），再加 --nginx-done")
    if changes.deploy_other and not flags.deploy_reviewed:
        errors.append("deploy/ 下单元/环境示例有变化：先人工核对线上单元文件和 env，再加 --deploy-reviewed")

    if target == "backend":
        if same:
            errors.append("线上后端已是 HEAD，无需发布后端")
        elif not changes.needs_backend:
            errors.append("线上..HEAD 没有 src/ 或 scripts/ 改动，不需要换后端（只改网页请用 web）")
    elif target == "web":
        if changes.needs_backend:
            errors.append("还有后端改动没上线：按 DEPLOYMENT.md §15.3 顺序先发后端，再发网页")
        if same:
            notes.append("线上后端已是 HEAD；网页无法从提交判断是否最新，将按 HEAD 重新构建并增量发布")
        elif not changes.needs_web:
            notes.append("线上..HEAD 没有 admin-web/ 改动，网页发布可能没有必要")
    return errors, notes


def describe_plan(repo: RepoState, changes: Changes) -> List[str]:
    lines = [
        f"本机 HEAD = origin/main = {repo.head}",
        f"线上后端 RELEASE-SHA     = {repo.online_sha}",
    ]
    if repo.online_sha == repo.head:
        lines.append("线上后端已是 HEAD，没有后端改动。")
        return lines

    def block(title: str, items: List[str]) -> None:
        if items:
            lines.append(f"{title}（{len(items)}）：")
            lines.extend(f"  - {p}" for p in items[:40])
            if len(items) > 40:
                lines.append(f"  …… 另有 {len(items) - 40} 个")

    block("后端代码", changes.backend)
    block("数据库迁移 sql/（人工执行）", changes.migrations)
    block("依赖文件（拒绝）", changes.deps)
    block("nginx 配置（人工）", changes.nginx)
    block("deploy/ 其他（人工核对）", changes.deploy_other)
    block("后台网页 admin-web/", changes.web)
    block("不影响线上（文档/测试等）", changes.ignored)
    steps = []
    if changes.migrations:
        steps.append("人工执行迁移（DEPLOYMENT.md 对应章节）")
    if changes.nginx:
        steps.append("人工改两层 nginx（白名单先加无害：旧代码对新路径返回 404）")
    if changes.needs_backend:
        steps.append("python3 scripts/release/deploy.py backend --name <短名> --yes")
    if changes.needs_web:
        steps.append("python3 scripts/release/deploy.py web --name <短名> --yes")
    lines.append("本次计划：" + (" → ".join(steps) if steps else "无需发布"))
    return lines


# ---------------------------------------------------------------------------
# 远程执行：两跳 ssh，脚本走 stdin
# ---------------------------------------------------------------------------


def _check_safe(*args: str) -> None:
    for a in args:
        if not SAFE_ARG_RE.match(a):
            raise DeployError(f"远程命令参数含不安全字符：{a!r}")


def edge_ssh(cfg: Config) -> List[str]:
    _check_safe(cfg.edge_key, cfg.edge_user, cfg.edge_host)
    return [
        "ssh", "-i", os.path.expanduser(cfg.edge_key), "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes", f"{cfg.edge_user}@{cfg.edge_host}",
    ]


def edge_cmd(cfg: Config, remote: Sequence[str]) -> List[str]:
    _check_safe(*remote)
    return edge_ssh(cfg) + [" ".join(remote)]


def iot_cmd(cfg: Config, remote: Sequence[str]) -> List[str]:
    """本机 → 边缘 → 物联网。remote 每段只允许安全字符，整体用空格拼接，无引号嵌套。"""
    _check_safe(cfg.iot_key, cfg.iot_user, cfg.iot_host, *remote)
    inner = [
        "ssh", "-i", cfg.iot_key, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
        f"{cfg.iot_user}@{cfg.iot_host}", *remote,
    ]
    return edge_ssh(cfg) + [" ".join(inner)]


IOT_BASH = ("sudo", "-n", "bash", "-s")
EDGE_BASH = ("bash", "-s")

MARKER = "@@ "


def run_script(cmd: List[str], script: str) -> Tuple[int, Dict[str, str]]:
    """执行远程脚本，原样打印输出，并收集以 '@@ KEY=VALUE' 开头的标记行。"""
    markers: Dict[str, str] = {}
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert proc.stdin and proc.stdout
    proc.stdin.write(script.encode())
    proc.stdin.close()
    for raw in proc.stdout:
        line = raw.decode(errors="replace").rstrip("\n")
        if line.startswith(MARKER) and "=" in line:
            k, v = line[len(MARKER):].split("=", 1)
            markers[k.strip()] = v.strip()
        print("  │ " + line, flush=True)
    return proc.wait(), markers


def wrap_main(body: str) -> str:
    """整段脚本包进 main()，最后 `main </dev/null`：
    bash 先读完整个函数定义再执行，子进程（docker exec 等）读不到后面的脚本内容。"""
    return "main() {\n" + body.rstrip() + "\n}\nmain </dev/null\n"


def bash_vars(pairs: Sequence[Tuple[str, str]]) -> str:
    return "\n".join(f"{k}={shlex.quote(v)}" for k, v in pairs) + "\n"


# 远程公用函数（物联网服务器）
IOT_COMMON = r'''
set -euo pipefail
export LC_ALL=C
step() { echo; echo "== $* =="; }
die()  { echo "错误：$*" >&2; exit 1; }
unit_pid() { systemctl show -p MainPID --value "$1"; }
unit_cwd() { local p; p=$(unit_pid "$1"); [ "$p" != 0 ] && readlink "/proc/$p/cwd" 2>/dev/null || echo -; }
unit_pp()  { local p; p=$(unit_pid "$1"); tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null | grep '^PYTHONPATH=' || true; }
units() {
  for u in $UNITS; do
    echo "$u $(systemctl is-active "$u" || true) restarts=$(systemctl show -p NRestarts --value "$u") $(unit_cwd "$u") $(unit_pp "$u")"
  done
}
contract() {
  docker exec "$PG_CONTAINER" sh -c 'PGPASSWORD="$(cat "$POSTGRES_PASSWORD_FILE")" exec psql -X -U huahai_owner -d huahai_iot -v ON_ERROR_STOP=1 -Atc "SELECT farm._history_contract_ok(), farm._history_contract_hash()"'
}
restart_all() {
  systemctl restart huahai-iot-admin
  local rest=""; for u in $UNITS; do [ "$u" = huahai-iot-admin ] || rest="$rest $u"; done
  # shellcheck disable=SC2086
  systemctl restart $rest
}
healthz_ok() {
  local i code
  for i in 1 2 3 4 5 6 7 8 9 10; do
    code=$(curl -s -o /dev/null -w '%{http_code}' "$HEALTHZ_URL" || true)
    [ "$code" = 200 ] && { echo "healthz 200"; return 0; }
    sleep 3
  done
  echo "healthz 最后一次返回 $code"; return 1
}
# 核对 10 个单元都在 $1 这个 release 上、都 active；$2 非空时还比对 NRestarts 不涨
verify_units_on() {
  local want="$1" restarts_file="${2:-}" bad=0 u cwd pp st n0 n1
  for u in $UNITS; do
    st=$(systemctl is-active "$u" || true)
    cwd=$(unit_cwd "$u"); pp=$(unit_pp "$u")
    [ "$st" = active ] || { echo "  $u 不是 active（$st）"; bad=1; }
    [ "$cwd" = "$want" ] || { echo "  $u 工作目录 $cwd ≠ $want"; bad=1; }
    case "$pp" in *"$want/src"*) ;; *) echo "  $u PYTHONPATH 不含 $want/src：$pp"; bad=1;; esac
    if [ -n "$restarts_file" ]; then
      n0=$(awk -v u="$u" '$1==u{print $2}' "$restarts_file"); n1=$(systemctl show -p NRestarts --value "$u")
      [ "$n0" = "$n1" ] || { echo "  $u NRestarts $n0 → $n1（在重启循环）"; bad=1; }
    fi
  done
  return $bad
}
'''


# ---------------------------------------------------------------------------
# 远程脚本生成（纯函数，可单测）
# ---------------------------------------------------------------------------


def render_probe_script(cfg: Config) -> str:
    """只读探测：线上 release、RELEASE-SHA、每个 drop-in 目录排序最后的文件、当前 api.env。"""
    body = bash_vars([
        ("UNITS", " ".join(UNITS)),
        ("DROPIN_UNITS", " ".join(DROPIN_UNITS)),
        ("PG_CONTAINER", cfg.pg_container),
        ("HEALTHZ_URL", cfg.healthz_url),
    ]) + IOT_COMMON + r'''
wd=$(systemctl show -p WorkingDirectory --value huahai-iot-admin)
echo "@@ ONLINE_RELEASE=$wd"
echo "@@ ONLINE_SHA=$(cat "$wd/RELEASE-SHA.txt" 2>/dev/null || echo MISSING)"
for u in $UNITS; do echo "@@ UNIT_WD.$u=$(systemctl show -p WorkingDirectory --value "$u")"; done
for n in $DROPIN_UNITS; do
  d="/etc/systemd/system/$n.service.d"
  last=$(ls -1 "$d" 2>/dev/null | grep '\.conf$' | sort | tail -n1 || true)
  echo "@@ DROPIN_LAST.$n=$last"
done
last_admin=$(ls -1 /etc/systemd/system/huahai-iot-admin.service.d | grep '\.conf$' | sort | tail -n1)
envf=$(sed -n 's/^EnvironmentFile=-\{0,1\}//p' "/etc/systemd/system/huahai-iot-admin.service.d/$last_admin" | tail -n1)
echo "@@ ONLINE_ENVFILE=$envf"
echo "@@ SERVER_TIME=$(date '+%F %T %Z')"
'''
    return wrap_main(body)


def render_edge_probe_script(cfg: Config) -> str:
    body = bash_vars([("W", cfg.web_root)]) + r'''
set -euo pipefail
echo "@@ WEB_ENTRY=$(grep -o 'assets/index-[^"]*\.js' "$W/index.html" | head -n1)"
echo "@@ EDGE_TIME=$(date '+%F %T %Z')"
df -h / | tail -n1
'''
    return wrap_main(body)


@dataclass
class Probe:
    online_release: str            # .../farm-xxx/platform
    online_sha: str
    unit_wd: Dict[str, str]
    dropin_last: Dict[str, str]
    online_envfile: str


def parse_probe(markers: Dict[str, str]) -> Probe:
    unit_wd = {k.split(".", 1)[1]: v for k, v in markers.items() if k.startswith("UNIT_WD.")}
    last = {k.split(".", 1)[1]: v for k, v in markers.items() if k.startswith("DROPIN_LAST.")}
    p = Probe(
        online_release=markers.get("ONLINE_RELEASE", ""),
        online_sha=markers.get("ONLINE_SHA", ""),
        unit_wd=unit_wd,
        dropin_last=last,
        online_envfile=markers.get("ONLINE_ENVFILE", ""),
    )
    return p


def validate_probe(p: Probe, cfg: Config) -> List[str]:
    errs = []
    if not SHA_RE.match(p.online_sha):
        errs.append(f"线上 RELEASE-SHA 不是 40 位提交号：{p.online_sha!r}")
    if not (p.online_release.startswith(cfg.releases_root + "/") and p.online_release.endswith("/platform")):
        errs.append(f"huahai-iot-admin 工作目录不在 {cfg.releases_root}/*/platform：{p.online_release!r}")
    for u in UNITS:
        if p.unit_wd.get(u) != p.online_release:
            errs.append(f"{u} 工作目录 {p.unit_wd.get(u)!r} 与 admin 不一致，线上不是同一个 release")
    for n in DROPIN_UNITS:
        if not p.dropin_last.get(n):
            errs.append(f"{n}.service.d 没有 .conf 文件")
    if not p.online_envfile.startswith(cfg.import_root + "/"):
        errs.append(f"admin 最后一个 drop-in 的 EnvironmentFile 不在 {cfg.import_root}：{p.online_envfile!r}")
    return errs


def plan_dropins(p: Probe, names: Names) -> List[Tuple[str, str, str]]:
    """[(单元名, 目录里最后的文件, 新文件名)]"""
    return [(n, p.dropin_last[n], next_dropin_name(p.dropin_last[n], names.name, names.date)) for n in DROPIN_UNITS]


def render_backend_stage1(names: Names) -> str:
    """建上传目录（只加文件）。"""
    body = bash_vars([("I", names.upload_dir), ("RD", names.release_dir), ("V", names.backup_dir)]) + r'''
set -euo pipefail
[ ! -e "$RD" ] || { echo "错误：release 目录已存在 $RD（同名发布做过？换 --name）" >&2; exit 1; }
[ ! -e "$V" ]  || { echo "错误：备份目录已存在 $V（同名发布做过？换 --name）" >&2; exit 1; }
[ ! -e "$I" ]  || { echo "错误：上传目录已存在 $I（同名发布做过？换 --name）" >&2; exit 1; }
install -d -m 755 -o root -g root "$I"
echo "上传目录已建：$I"
'''
    return wrap_main(body)


def upload_remote_cmd(names: Names) -> List[str]:
    return ["sudo", "-n", "dd", f"of={names.upload_dir}/release-slim.tgz.part", "bs=1M", "status=none"]


def render_backend_script(cfg: Config, names: Names, probe: Probe, head: str, pkg_sha256: str,
                          plan: List[Tuple[str, str, str]]) -> str:
    dropin_plan = "\n".join(f"{u}|{last}|{new}" for u, last, new in plan)
    header = bash_vars([
        ("UNITS", " ".join(UNITS)),
        ("PG_CONTAINER", cfg.pg_container),
        ("HEALTHZ_URL", cfg.healthz_url),
        ("VENV_PY", cfg.venv_python),
        ("NAME", names.name),
        ("HEAD_SHA", head),
        ("PKG_SHA256", pkg_sha256),
        ("I", names.upload_dir),
        ("RD", names.release_dir),
        ("R", names.release_platform),
        ("NEW_ENV", names.api_env),
        ("V", names.backup_dir),
        ("DROPIN_LIST", names.dropin_list),
        ("OLD_R", probe.online_release),
        ("OLD_SHA", probe.online_sha),
        ("OLD_ENV", probe.online_envfile),
        ("DROPIN_PLAN", dropin_plan),
        ("SETTLE", str(cfg.settle_seconds)),
        ("STABLE", str(cfg.stable_seconds)),
        ("BAD_RE", JOURNAL_BAD_PATTERN),
        ("PKG_TOP", " ".join(sorted(PACKAGE_PATHS + ("RELEASE-SHA.txt",)))),
    ])
    body = header + IOT_COMMON + BACKEND_BODY
    return wrap_main(body)


# 回滚函数：删除本次新 drop-in → daemon-reload → 重启 10 单元 → 核对回到旧 release
BACKEND_ROLLBACK_FN = r'''
rollback_backend() {
  set +e
  echo; echo "== 回滚后端：删除本次新 drop-in（清单 $DROPIN_LIST） =="
  if [ -f "$DROPIN_LIST" ]; then
    while IFS= read -r f; do
      case "$f" in
        /etc/systemd/system/huahai-*.service.d/*.conf) [ -e "$f" ] && rm -v -- "$f" ;;
        "") ;;
        *) echo "  跳过不在约定位置的路径：$f" ;;
      esac
    done < "$DROPIN_LIST"
  else
    echo "  没有清单文件，未删除任何 drop-in"
  fi
  systemctl daemon-reload
  restart_all
  sleep "$SETTLE"
  units
  if verify_units_on "$OLD_R" && healthz_ok; then
    echo "@@ ROLLBACK=OK"
    echo "回滚完成：10 个单元回到 $OLD_R（$(cat "$OLD_R/RELEASE-SHA.txt" 2>/dev/null)）"
    return 0
  fi
  echo "@@ ROLLBACK=FAILED"
  echo "回滚后核对仍不通过，需要人工处理（见 docs/operations/deploy-script.md 手动回滚）"
  return 1
}
'''

BACKEND_BODY = BACKEND_ROLLBACK_FN + r'''
DROPINS_WRITTEN=0
SWITCHED=0
on_exit() {
  local rc=$?
  trap - EXIT
  if [ "$rc" -ne 0 ]; then
    if [ "$SWITCHED" = 1 ]; then
      echo "!! 切换后检查失败，开始自动回滚"
      rollback_backend || true
    elif [ "$DROPINS_WRITTEN" = 1 ]; then
      echo "!! 重启前失败，删除已写入的新 drop-in（服务未重启）"
      [ -f "$DROPIN_LIST" ] && while IFS= read -r f; do [ -n "$f" ] && rm -fv -- "$f"; done < "$DROPIN_LIST"
      systemctl daemon-reload
    fi
    echo "@@ RESULT=FAILED"
  fi
  exit "$rc"
}
trap on_exit EXIT

step "1/9 核对线上与探测时一致"
[ "$(systemctl show -p WorkingDirectory --value huahai-iot-admin)" = "$OLD_R" ] || die "线上工作目录已变化，有人在发版？"
[ "$(cat "$OLD_R/RELEASE-SHA.txt")" = "$OLD_SHA" ] || die "线上 RELEASE-SHA 已变化"
while IFS='|' read -r n last new; do
  d="/etc/systemd/system/$n.service.d"
  cur=$(ls -1 "$d" | grep '\.conf$' | sort | tail -n1)
  [ "$cur" = "$last" ] || die "$d 最后一个文件已从 $last 变成 $cur"
  [ ! -e "$d/$new" ] || die "$d/$new 已存在"
done <<< "$DROPIN_PLAN"
[ ! -e "$RD" ] || die "release 目录已存在 $RD"
[ ! -e "$V" ]  || die "备份目录已存在 $V"
[ -f "$I/release-slim.tgz.part" ] || die "没有上传的安装包 $I/release-slim.tgz.part"
[ -x "$VENV_PY" ] || die "共用 venv 不在 $VENV_PY"
systemctl show -p ExecStart --value huahai-iot-admin | grep -q "$(dirname "$(dirname "$VENV_PY")")" \
  || echo "  提示：huahai-iot-admin 的 ExecStart 里没看到 $VENV_PY 所在 venv，请人工确认"
echo "线上 $OLD_SHA @ $OLD_R，未变化"

step "2/9 校验安装包"
mv "$I/release-slim.tgz.part" "$I/release-slim.tgz"
chmod 644 "$I/release-slim.tgz"
got=$(sha256sum "$I/release-slim.tgz" | cut -d' ' -f1)
[ "$got" = "$PKG_SHA256" ] || die "安装包 sha256 不一致：本机 $PKG_SHA256，服务器 $got"
echo "sha256 一致：$got"

step "3/9 解包到 $R"
install -d -m 755 -o root -g root "$RD" "$R"
tar -xzf "$I/release-slim.tgz" -C "$R" --no-same-owner
echo "$HEAD_SHA" > "$R/RELEASE-SHA.txt"
chown -R root:root "$R"; find "$R" -type d -exec chmod 755 {} +; find "$R" -type f -exec chmod 644 {} +
top=$(ls -1 "$R" | sort | tr '\n' ' ' | sed 's/ $//')
[ "$top" = "$PKG_TOP" ] || die "release 顶层内容不符：$top"
[ "$(find "$R" \( -name '__pycache__' -o -name '._*' \) | wc -l)" = 0 ] || die "release 里有 __pycache__ 或 ._* 文件"
[ "$(find "$R" ! -user root | wc -l)" = 0 ] || die "release 里有非 root 文件"
echo "RELEASE-SHA $(cat "$R/RELEASE-SHA.txt")"

step "4/9 共用 venv：依赖文件必须与线上相同"
cmp "$OLD_R/uv.lock" "$R/uv.lock" || die "uv.lock 与线上不同，共用 venv 不能直接用，请人工处理"
cmp "$OLD_R/pyproject.toml" "$R/pyproject.toml" || die "pyproject.toml 与线上不同，请人工处理"
echo "venv-same"

step "5/9 写新 api.env（只有 PYTHONPATH 一行）"
[ -f "$OLD_ENV" ] || die "线上 api.env 不存在：$OLD_ENV"
other=$(grep -v '^[[:space:]]*$' "$OLD_ENV" | grep -v '^[[:space:]]*#' | grep -vc '^PYTHONPATH=' || true)
[ "$other" = 0 ] || die "线上 api.env 里除 PYTHONPATH 外还有 $other 个键，脚本不会自动搬运，请人工处理"
printf 'PYTHONPATH=%s\n' "$R/src" > "$NEW_ENV"
chown root:root "$NEW_ENV"; chmod 644 "$NEW_ENV"
cat "$NEW_ENV"

step "6/9 预检：共用 venv 导入新代码（不连库、不写 __pycache__）"
env -i PYTHONPATH="$R/src" "$VENV_PY" -B -c '
import os, huahai_iot_admin.production, huahai_iot_farm.runtime_tasks, huahai_iot_farm.market_export, huahai_iot_farm.water_analysis
import huahai_iot_admin
want = os.environ["PYTHONPATH"]
assert huahai_iot_admin.__file__.startswith(want), huahai_iot_admin.__file__
print("PREFLIGHT_OK", huahai_iot_admin.__file__)'
[ "$(find "$R" -name '__pycache__' | wc -l)" = 0 ] || die "预检后出现 __pycache__"

step "7/9 备份到 $V"
( umask 077; install -d -m 700 "$V" )
find /etc/systemd/system -path '*huahai*' -name '*.conf' | sort > "$V/dropins-before.txt"
tar -czf "$V/systemd-before.tgz" /etc/systemd/system/huahai-* 2>/dev/null
units > "$V/units-before.txt"
for u in $UNITS; do echo "$u $(systemctl show -p NRestarts --value "$u")"; done > "$V/nrestarts-before.txt"
contract > "$V/contract-before.txt"
printf 'OLD_R=%s\nOLD_SHA=%s\nOLD_ENV=%s\nNEW_R=%s\nNEW_SHA=%s\n' "$OLD_R" "$OLD_SHA" "$OLD_ENV" "$R" "$HEAD_SHA" > "$V/release-before.txt"
: > "$DROPIN_LIST"
chmod 600 "$V"/*
cat "$V/units-before.txt"
echo "契约（切换前）：$(cat "$V/contract-before.txt")"

step "8/9 写 11 个新 drop-in，daemon-reload，核对排序"
DROPINS_WRITTEN=1
while IFS='|' read -r n last new; do
  d="/etc/systemd/system/$n.service.d"; f="$d/$new"
  printf '[Service]\nWorkingDirectory=%s\nEnvironmentFile=%s\n' "$R" "$NEW_ENV" > "$f"
  chown root:root "$f"; chmod 644 "$f"
  echo "$f" >> "$DROPIN_LIST"
  [ "$(ls -1 "$d" | grep '\.conf$' | sort | tail -n1)" = "$new" ] || die "$f 不是目录里排序最后的文件"
  echo "  $n z=$(expr "$new" : 'z*') $new"
done <<< "$DROPIN_PLAN"
[ "$(wc -l < "$DROPIN_LIST")" = 11 ] || die "新 drop-in 不是 11 个"
systemctl daemon-reload
while IFS='|' read -r n last new; do
  case "$n" in *@) continue ;; esac
  lastpath=$(systemctl show -p DropInPaths --value "$n" | tr ' ' '\n' | grep -v '^$' | tail -n1)
  [ "$lastpath" = "/etc/systemd/system/$n.service.d/$new" ] || die "$n 生效的最后一个 drop-in 是 $lastpath，不是本次新文件"
  [ "$(systemctl show -p WorkingDirectory --value "$n")" = "$R" ] || die "$n daemon-reload 后 WorkingDirectory 不是 $R"
done <<< "$DROPIN_PLAN"
echo "10 个单元的 DropInPaths 最后一项都是本次新文件，WorkingDirectory 都是 $R"

step "9/9 重启 10 个单元并核对（失败自动回滚）"
SWITCHED=1
T0=$(date '+%F %T')
echo "@@ RESTART_AT=$T0 $(date +%Z)"
restart_all
# 手动 restart 可能清零 NRestarts，所以以“刚重启完”的值为基准，之后不许再涨（涨 = 崩溃循环）
for u in $UNITS; do echo "$u $(systemctl show -p NRestarts --value "$u")"; done > "$V/nrestarts-after-restart.txt"
chmod 600 "$V/nrestarts-after-restart.txt"
sleep "$SETTLE"
units
verify_units_on "$R" "$V/nrestarts-after-restart.txt" || die "单元状态不符"
healthz_ok || die "healthz 不是 200"
bad=$(journalctl -u huahai-iot-admin -u 'huahai-farm-*' --since "$T0" --no-pager | grep -E "$BAD_RE" | head -n 5 || true)
[ -z "$bad" ] || { echo "$bad"; die "journal 出现 $BAD_RE"; }
failed=$(systemctl --failed --no-legend | grep huahai || true)
[ -z "$failed" ] || { echo "$failed"; die "有失败的 huahai 单元"; }
ev=$(pgrep -fc 'runtime_tasks.*--task evaluate' || true)
[ "$ev" = 1 ] || die "evaluate 进程数 $ev ≠ 1"
[ "$(systemctl is-active huahai-history-indexer || true)" = active ] || die "huahai-history-indexer 不是 active"
c1=$(contract)
[ "$c1" = "$(cat "$V/contract-before.txt")" ] || die "契约前后不一致：$c1"
echo "第一轮通过；等待 ${STABLE}s 复查是否稳定"
sleep "$STABLE"
verify_units_on "$R" "$V/nrestarts-after-restart.txt" || die "复查：单元不稳定"
healthz_ok || die "复查：healthz 不是 200"
bad=$(journalctl -u huahai-iot-admin -u 'huahai-farm-*' --since "$T0" --no-pager | grep -E "$BAD_RE" | head -n 5 || true)
[ -z "$bad" ] || { echo "$bad"; die "复查：journal 出现 $BAD_RE"; }
units > "$V/units-after.txt"; chmod 600 "$V/units-after.txt"
echo "@@ RESULT=OK"
echo "后端已切到 $HEAD_SHA（$R）"
'''


def render_backend_rollback_script(cfg: Config, names: Names) -> str:
    """rollback backend：按备份目录里的清单还原。旧 release 从 release-before.txt 读。"""
    header = bash_vars([
        ("UNITS", " ".join(UNITS)),
        ("PG_CONTAINER", cfg.pg_container),
        ("HEALTHZ_URL", cfg.healthz_url),
        ("V", names.backup_dir),
        ("DROPIN_LIST", names.dropin_list),
        ("SETTLE", str(cfg.settle_seconds)),
    ])
    body = header + IOT_COMMON + BACKEND_ROLLBACK_FN + r'''
[ -f "$V/release-before.txt" ] || die "没有 $V/release-before.txt，找不到回滚目标"
[ -f "$DROPIN_LIST" ] || die "没有 drop-in 清单 $DROPIN_LIST"
OLD_R=$(sed -n 's/^OLD_R=//p' "$V/release-before.txt")
[ -d "$OLD_R" ] || die "旧 release 目录不存在：$OLD_R"
echo "回滚目标：$OLD_R（$(cat "$OLD_R/RELEASE-SHA.txt")）"
echo "将删除："; cat "$DROPIN_LIST"
T0=$(date '+%F %T')
echo "@@ RESTART_AT=$T0 $(date +%Z)"
rollback_backend || die "回滚后核对不通过"
echo "契约：$(contract)（切换前 $(cat "$V/contract-before.txt")）"
'''
    return wrap_main(body)


def render_web_backup_script(cfg: Config, names: Names, head: str) -> str:
    body = bash_vars([("W", cfg.web_root), ("V", names.backup_dir), ("HEAD_SHA", head)]) + r'''
set -euo pipefail
export LC_ALL=C
[ -f "$W/index.html" ] || { echo "错误：$W/index.html 不存在" >&2; exit 1; }
[ ! -e "$V/web-index.before.html" ] || { echo "错误：$V/web-index.before.html 已存在（同名发布做过？换 --name）" >&2; exit 1; }
[ ! -e "$W/index.html.new" ] || { echo "错误：残留 $W/index.html.new，先人工看是什么" >&2; exit 1; }
( umask 077; install -d -m 700 "$V" )
cp -p "$W/index.html" "$V/web-index.before.html"
( cd "$W" && find . -type f | sort ) > "$V/web-files-before.txt"
grep -o 'assets/index-[^"]*\.js' "$V/web-index.before.html" | head -n1 > "$V/web-entry-before.txt"
echo "$HEAD_SHA" > "$V/web-release.txt"
chmod 600 "$V"/*
echo "@@ OLD_WEB_ENTRY=$(cat "$V/web-entry-before.txt")"
echo "备份完成：$V（文件 $(wc -l < "$V/web-files-before.txt") 个）"
df -h / | tail -n1
'''
    return wrap_main(body)


def render_web_switch_script(cfg: Config, names: Names, new_entry: str) -> str:
    body = bash_vars([("W", cfg.web_root), ("V", names.backup_dir), ("NEW_ENTRY", new_entry)]) + WEB_RESTORE_FN + r'''
set -euo pipefail
export LC_ALL=C
die() { echo "错误：$*" >&2; exit 1; }
SWITCHED=0
on_exit() {
  local rc=$?; trap - EXIT
  if [ "$rc" -ne 0 ]; then
    [ "$SWITCHED" = 1 ] && { echo "!! 换入口后失败，自动放回旧 index.html"; restore_web_index || true; }
    rm -f "$W/index.html.new"
    echo "@@ RESULT=FAILED"
  fi
  exit "$rc"
}
trap on_exit EXIT
[ -f "$W/index.html.new" ] || die "没有上传的 index.html.new"
cmp -s "$W/index.html" "$V/web-index.before.html" || die "index.html 在备份之后被改过，停止"
find "$W" \( ! -user root -o ! -group root \) -exec chown root:root {} +   # rsync 会带本机属主，改回 root
n_dot=$(find "$W" -name '._*' | wc -l)
[ "$n_dot" = 0 ] || die "目录里有 $n_dot 个 ._* 文件"
added=$( (cd "$W" && find . -type f | sort) | comm -13 "$V/web-files-before.txt" - | grep -vc '^./index.html.new$' || true)
echo "@@ WEB_ADDED=$added"
echo "本次新增文件 $added 个"
for a in $(grep -o 'assets/[^"]*' "$W/index.html.new" | sort -u); do
  [ -f "$W/$a" ] || die "新 index.html 引用的 $a 不存在"
done
got=$(grep -o 'assets/index-[^"]*\.js' "$W/index.html.new" | head -n1)
[ "$got" = "$NEW_ENTRY" ] || die "上传的 index.html.new 入口 $got ≠ 本机构建 $NEW_ENTRY"
chown root:root "$W/index.html.new"; chmod 644 "$W/index.html.new"
SWITCHED=1
mv -f "$W/index.html.new" "$W/index.html"
now=$(grep -o 'assets/index-[^"]*\.js' "$W/index.html" | head -n1)
[ "$now" = "$NEW_ENTRY" ] || die "换入口后 index.html 入口是 $now"
echo "@@ RESULT=OK"
echo "index.html 已换为 $NEW_ENTRY"
'''
    return wrap_main(body)


WEB_RESTORE_FN = r'''
restore_web_index() {
  [ -f "$V/web-index.before.html" ] || { echo "错误：没有备份 $V/web-index.before.html" >&2; return 1; }
  cp "$V/web-index.before.html" "$W/index.html.rollback"
  chown root:root "$W/index.html.rollback"; chmod 644 "$W/index.html.rollback"
  mv -f "$W/index.html.rollback" "$W/index.html"
  echo "@@ ROLLBACK=OK"
  echo "已放回旧 index.html，入口 $(grep -o 'assets/index-[^"]*\.js' "$W/index.html" | head -n1)"
}
'''


def render_web_rollback_script(cfg: Config, names: Names) -> str:
    body = bash_vars([("W", cfg.web_root), ("V", names.backup_dir)]) + WEB_RESTORE_FN + r'''
set -euo pipefail
echo "当前入口 $(grep -o 'assets/index-[^"]*\.js' "$W/index.html" | head -n1)"
restore_web_index
echo "@@ OLD_WEB_ENTRY=$(cat "$V/web-entry-before.txt" 2>/dev/null)"
'''
    return wrap_main(body)


# ---------------------------------------------------------------------------
# 本机：git、打包、构建、公网核对
# ---------------------------------------------------------------------------


def repo_root() -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
    return Path(out.stdout.strip())


def git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=check)


def is_clean(root: Path) -> bool:
    return git(root, "status", "--porcelain").stdout.strip() == ""


def collect_repo_state(root: Path, online_sha: Optional[str]) -> Tuple[RepoState, List[str]]:
    say("· git fetch origin main")
    git(root, "fetch", "--quiet", "origin", "main")
    head = git(root, "rev-parse", "HEAD").stdout.strip()
    origin = git(root, "rev-parse", "origin/main").stdout.strip()
    ancestor = False
    paths: List[str] = []
    if online_sha and SHA_RE.match(online_sha):
        if git(root, "cat-file", "-e", f"{online_sha}^{{commit}}", check=False).returncode == 0:
            ancestor = git(root, "merge-base", "--is-ancestor", online_sha, "HEAD", check=False).returncode == 0
            if ancestor:
                paths = git(root, "diff", "--name-only", online_sha, "HEAD").stdout.split("\n")
    return RepoState(is_clean(root), head, origin, online_sha, ancestor), [p for p in paths if p]


def build_package(root: Path, head: str) -> Tuple[Path, str, int]:
    tmp = Path(tempfile.mkdtemp(prefix="huahai-release-"))
    pkg = tmp / "release-slim.tgz"
    git(root, "archive", "--format=tar.gz", "-o", str(pkg), head, *PACKAGE_PATHS)
    with tarfile.open(pkg) as tf:
        names = tf.getnames()
    bad = [n for n in names if "/._" in "/" + n or "__pycache__" in n or n.startswith((".git", "admin-web"))]
    if bad:
        raise DeployError(f"安装包里有不该有的文件：{bad[:5]}")
    tops = {n.split("/", 1)[0] for n in names}
    if tops != set(PACKAGE_PATHS):
        raise DeployError(f"安装包顶层不符：{sorted(tops)}")
    digest = hashlib.sha256(pkg.read_bytes()).hexdigest()
    return pkg, digest, pkg.stat().st_size


def extract_entry(html: str) -> Optional[str]:
    m = ENTRY_RE.search(html)
    return m.group(0) if m else None


def build_web(root: Path) -> Tuple[Path, str]:
    web = root / "admin-web"
    say("· npm ci")
    subprocess.run(["npm", "ci"], cwd=web, check=True)
    say("· npm run build:api（VITE_ADMIN_MODE=api，含 CSS 顺序与地图资源检查）")
    dist = web / "dist" / "api"
    subprocess.run(["rm", "-rf", str(dist)], check=True)
    subprocess.run(["npm", "run", "build:api"], cwd=web, check=True)
    if not is_clean(root):
        raise DeployError("构建后工作区变脏（npm ci / build 改了受版本控制的文件），停止")
    junk = [p for p in dist.rglob("*") if p.name.startswith("._") or p.name == ".DS_Store"]
    if junk:
        raise DeployError(f"构建产物里有 ._* / .DS_Store：{[str(p) for p in junk[:5]]}")
    entry = extract_entry((dist / "index.html").read_text(encoding="utf-8"))
    if not entry or not (dist / entry).is_file():
        raise DeployError(f"构建产物入口不对：{entry}")
    return dist, entry


def public_entry(cfg: Config) -> Tuple[Optional[str], int]:
    """公网取后台首页，返回 (入口 js, 入口 js 的 HTTP 状态码)。"""
    base = f"https://{cfg.admin_domain}"
    req = urllib.request.Request(f"{base}/?_={int(time.time())}", headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=20) as r:
        html = r.read().decode("utf-8", errors="replace")
    entry = extract_entry(html)
    if not entry:
        return None, 0
    try:
        with urllib.request.urlopen(f"{base}/{entry}", timeout=20) as r:
            return entry, r.status
    except urllib.error.HTTPError as e:
        return entry, e.code


def rsync_cmd(cfg: Config, src: str, dest: str, extra: Sequence[str]) -> List[str]:
    _check_safe(cfg.edge_user, cfg.edge_host, dest)
    ssh = f"ssh -i {shlex.quote(os.path.expanduser(cfg.edge_key))} -o IdentitiesOnly=yes -o BatchMode=yes"
    return ["rsync", "-rlptv", *extra, "-e", ssh, src, f"{cfg.edge_user}@{cfg.edge_host}:{dest}"]


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------


def print_script(title: str, cmd: List[str], script: Optional[str]) -> None:
    say(f"\n----- {title} -----")
    say("本机命令：" + " ".join(shlex.quote(c) for c in cmd))
    if script is not None:
        say("经 stdin 传入的脚本：")
        say(script)
    say(f"----- {title} 结束 -----")


def run_probe(cfg: Config) -> Probe:
    say("· 只读探测物联网服务器（线上 release、RELEASE-SHA、drop-in 目录）")
    rc, markers = run_script(iot_cmd(cfg, IOT_BASH), render_probe_script(cfg))
    if rc != 0:
        raise DeployError("探测物联网服务器失败")
    probe = parse_probe(markers)
    errs = validate_probe(probe, cfg)
    if errs:
        raise DeployError("线上状态不符合约定：\n  " + "\n  ".join(errs))
    return probe


def do_check(cfg: Config, target: str, flags: Flags) -> Tuple[RepoState, Changes, Probe]:
    root = repo_root()
    say("【检查】只读：本机 git 状态 + 线上版本")
    probe = run_probe(cfg)
    repo, paths = collect_repo_state(root, probe.online_sha)
    changes = classify_changes(paths)
    for line in describe_plan(repo, changes):
        say(line)
    say(f"线上 release：{probe.online_release}")
    errors, notes = evaluate_gate(target, repo, changes, flags)
    for n in notes:
        say("提示：" + n)
    if errors:
        raise DeployError("不能继续：\n  - " + "\n  - ".join(errors))
    say("检查通过。")
    return repo, changes, probe


def summary(lines: List[str]) -> None:
    say("\n===== 可贴进部署记录的摘要（不含任何密钥） =====")
    for line in lines:
        say(line)
    say("===== 摘要结束 =====")


def cmd_backend(cfg: Config, names: Names, flags: Flags, yes: bool) -> int:
    repo, changes, probe = do_check(cfg, "backend", flags)
    root = repo_root()
    say("\n【打包】git archive 精简包")
    pkg, digest, size = build_package(root, repo.head)
    say(f"安装包 {pkg}（{size} 字节） sha256 {digest}")
    plan = plan_dropins(probe, names)
    for u, last, new in plan:
        say(f"  drop-in {u}: {last} → {new}")
    stage1 = render_backend_stage1(names)
    upload = iot_cmd(cfg, upload_remote_cmd(names))
    main_script = render_backend_script(cfg, names, probe, repo.head, digest, plan)
    if not yes:
        print_script("第 1 步 建上传目录（物联网）", iot_cmd(cfg, IOT_BASH), stage1)
        print_script("第 2 步 上传安装包（stdin = 安装包）", upload + ["<", str(pkg)], None)
        print_script("第 3 步 解包、备份、切换、检查、失败自动回滚（物联网）", iot_cmd(cfg, IOT_BASH), main_script)
        say("\n以上为 dry-run，未改动任何服务器。确认无误后加 --yes 执行。")
        return 0

    say("\n【1/3】建上传目录")
    rc, _ = run_script(iot_cmd(cfg, IOT_BASH), stage1)
    if rc != 0:
        raise DeployError("建上传目录失败（未改动线上）")
    say("【2/3】上传安装包")
    with open(pkg, "rb") as fh:
        if subprocess.run(upload, stdin=fh).returncode != 0:
            raise DeployError(f"上传失败（未改动线上）；可删除 {names.upload_dir} 后重试")
    say("【3/3】解包、备份、切换、检查")
    rc, markers = run_script(iot_cmd(cfg, IOT_BASH), main_script)
    ok = rc == 0 and markers.get("RESULT") == "OK"
    rollback = f"python3 scripts/release/deploy.py rollback backend --name {names.name} --date {names.date} --yes"
    lines = [
        f"## {markers.get('RESTART_AT', '(未到重启)')} 后端发布 {names.tag}（deploy.py backend；结果：{'成功' if ok else '失败'}）",
        f"- 提交：{repo.head}（线上原为 {probe.online_sha}，{probe.online_release}）",
        f"- 安装包：{names.upload_dir}/release-slim.tgz（{size} 字节，sha256 {digest}）",
        f"- release：{names.release_platform}；api.env：{names.api_env}",
        f"- 备份：物联网 {names.backup_dir}/（drop-in 清单 {names.dropin_list}）",
        f"- 新 drop-in：" + "，".join(f"{u} z={len(n) - len(n.lstrip('z'))}" for u, _, n in plan),
    ]
    if ok:
        lines.append(f"- 检查：10 单元 active、NRestarts 不涨、cwd/PYTHONPATH 在新目录、healthz 200、journal 无报错、"
                     f"evaluate 1 个、history-indexer active、契约前后一致")
        lines.append(f"- 回滚（未执行）：{rollback}")
    else:
        lines.append(f"- 自动回滚：{markers.get('ROLLBACK', '未进入切换阶段，线上未变')}")
        lines.append(f"- 如需再次回滚：{rollback}")
    summary(lines)
    return 0 if ok else 1


def cmd_web(cfg: Config, names: Names, flags: Flags, yes: bool) -> int:
    repo, _changes, _probe = do_check(cfg, "web", flags)
    root = repo_root()
    rc, em = run_script(edge_cmd(cfg, EDGE_BASH), render_edge_probe_script(cfg))
    if rc != 0:
        raise DeployError("探测边缘服务器失败")
    old_entry = em.get("WEB_ENTRY", "")
    say(f"线上网页入口：{old_entry}")
    backup = render_web_backup_script(cfg, names, repo.head)
    rs_assets_extra = ["--ignore-existing", "--exclude", "/index.html", "--exclude", "._*", "--exclude", ".DS_Store"]
    if not yes:
        placeholder = "assets/index-<构建后得到>.js"
        dist = root / "admin-web" / "dist" / "api"
        say("\n（dry-run 不构建；--yes 时先 npm ci && npm run build:api）")
        print_script("第 1 步 备份 index.html 与文件清单（边缘）", edge_cmd(cfg, EDGE_BASH), backup)
        print_script("第 2 步 增量上传（不覆盖、不传 index.html、排除 ._*）",
                     ["COPYFILE_DISABLE=1"] + rsync_cmd(cfg, f"{dist}/", cfg.web_root + "/", rs_assets_extra), None)
        print_script("第 3 步 上传 index.html.new",
                     rsync_cmd(cfg, f"{dist}/index.html", cfg.web_root + "/index.html.new", []), None)
        print_script("第 4 步 核对并换入口（边缘，失败自动放回）", edge_cmd(cfg, EDGE_BASH),
                     render_web_switch_script(cfg, names, placeholder))
        say(f"第 5 步 本机公网取 https://{cfg.admin_domain}/ 确认入口 = 新构建；不符则自动执行：")
        print_script("自动回滚脚本（边缘）", edge_cmd(cfg, EDGE_BASH), render_web_rollback_script(cfg, names))
        say("\n以上为 dry-run，未改动任何服务器。确认无误后加 --yes 执行。")
        return 0

    say("\n【1/5】本机干净构建")
    dist, entry = build_web(root)
    n_files = sum(1 for p in dist.rglob("*") if p.is_file())
    say(f"新入口 {entry}，共 {n_files} 个文件")
    say("【2/5】备份边缘 index.html")
    rc, bm = run_script(edge_cmd(cfg, EDGE_BASH), backup)
    if rc != 0:
        raise DeployError("备份失败（未改动线上）")
    say("【3/5】增量上传静态资源 + index.html.new")
    env = dict(os.environ, COPYFILE_DISABLE="1")
    if subprocess.run(rsync_cmd(cfg, f"{dist}/", cfg.web_root + "/", rs_assets_extra), env=env).returncode != 0:
        raise DeployError("rsync 失败（旧入口未变，可重跑；--ignore-existing 可重复）")
    if subprocess.run(rsync_cmd(cfg, f"{dist}/index.html", cfg.web_root + "/index.html.new", []), env=env).returncode != 0:
        raise DeployError("上传 index.html.new 失败（旧入口未变）")
    say("【4/5】换入口")
    rc, sm = run_script(edge_cmd(cfg, EDGE_BASH), render_web_switch_script(cfg, names, entry))
    ok = rc == 0 and sm.get("RESULT") == "OK"
    auto_rollback = "未换入口，线上未变" if not ok else ""
    if ok:
        say("【5/5】公网核对入口")
        got, code = None, 0
        for _ in range(5):
            try:
                got, code = public_entry(cfg)
            except Exception as e:  # 网络异常按不通过处理
                say(f"  公网读取失败：{e}")
            if got == entry and code == 200:
                break
            time.sleep(3)
        say(f"  公网入口 {got}，入口 js HTTP {code}")
        if got != entry or code != 200:
            ok = False
            say("!! 公网入口与新构建不符，自动放回旧 index.html")
            rc2, rm = run_script(edge_cmd(cfg, EDGE_BASH), render_web_rollback_script(cfg, names))
            auto_rollback = "已放回旧 index.html" if rc2 == 0 and rm.get("ROLLBACK") == "OK" else "放回失败，需人工处理"
    rollback = f"python3 scripts/release/deploy.py rollback web --name {names.name} --date {names.date} --yes"
    lines = [
        f"## {_dt.datetime.now():%Y-%m-%d %H:%M}（本机时间）后台网页发布 {names.tag}（deploy.py web；结果：{'成功' if ok else '失败'}）",
        f"- 提交：{repo.head}；构建 npm run build:api，{n_files} 个文件",
        f"- 入口：{bm.get('OLD_WEB_ENTRY', old_entry)} → {entry}；本次新增文件 {sm.get('WEB_ADDED', '?')} 个",
        f"- 备份：边缘 {names.backup_dir}/web-index.before.html（及 web-files-before.txt）",
    ]
    if ok:
        lines.append(f"- 公网 https://{cfg.admin_domain}/ 入口已是 {entry}，入口 js 200")
        lines.append(f"- 回滚（未执行）：{rollback}")
    else:
        lines.append(f"- 自动处理：{auto_rollback}")
        lines.append(f"- 如需再次回滚：{rollback}")
    summary(lines)
    return 0 if ok else 1


def cmd_rollback(cfg: Config, kind: str, names: Names, yes: bool) -> int:
    if kind == "backend":
        cmd, script = iot_cmd(cfg, IOT_BASH), render_backend_rollback_script(cfg, names)
        where = f"物联网 {names.backup_dir}"
    else:
        cmd, script = edge_cmd(cfg, EDGE_BASH), render_web_rollback_script(cfg, names)
        where = f"边缘 {names.backup_dir}"
    if not yes:
        print_script(f"回滚 {kind}（按 {where} 的备份）", cmd, script)
        say("\n以上为 dry-run，未改动任何服务器。确认无误后加 --yes 执行。")
        return 0
    say(f"【回滚 {kind}】按 {where} 的备份还原")
    rc, markers = run_script(cmd, script)
    ok = rc == 0 and markers.get("ROLLBACK") == "OK"
    extra = ""
    if kind == "web" and ok:
        want = markers.get("OLD_WEB_ENTRY")
        try:
            got, code = public_entry(cfg)
            extra = f"；公网入口 {got}（HTTP {code}），期望 {want}"
            ok = got == want and code == 200
        except Exception as e:
            extra = f"；公网核对失败：{e}"
            ok = False
    summary([
        f"## {markers.get('RESTART_AT', _dt.datetime.now().strftime('%Y-%m-%d %H:%M 本机时间'))} 回滚 {kind} {names.tag}"
        f"（deploy.py rollback；结果：{'成功' if ok else '失败，需人工处理'}）",
        f"- 依据备份：{where}{extra}",
    ])
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="华海农业物联网平台发布脚本（详见 docs/operations/deploy-script.md）")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_flags(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--migrations-applied", action="store_true", help="sql/ 有变化时：确认已人工执行迁移")
        sp.add_argument("--nginx-done", action="store_true", help="deploy/ nginx 有变化时：确认已人工改好两层 nginx")
        sp.add_argument("--deploy-reviewed", action="store_true", help="deploy/ 其他变化：确认已人工核对线上单元/env")

    def add_name(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--name", required=True, help="短名，如 species、images（小写字母/数字/短横线）")
        sp.add_argument("--date", default=_dt.date.today().strftime("%Y%m%d"), help="YYYYMMDD，默认今天")

    add_flags(sub.add_parser("check", help="只读检查并打印计划"))
    for k in ("backend", "web"):
        sp = sub.add_parser(k, help=f"发布{'后端' if k == 'backend' else '后台网页'}（默认 dry-run）")
        add_name(sp)
        add_flags(sp)
        sp.add_argument("--yes", action="store_true", help="真正执行")
    rb = sub.add_parser("rollback", help="按备份回滚（默认 dry-run）")
    rb.add_argument("kind", choices=("backend", "web"))
    add_name(rb)
    rb.add_argument("--yes", action="store_true", help="真正执行")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = Config()
    try:
        if args.cmd == "check":
            do_check(cfg, "check", Flags(args.migrations_applied, args.nginx_done, args.deploy_reviewed))
            return 0
        names = Names(validate_name(args.name), validate_date(args.date), cfg)
        if args.cmd == "rollback":
            return cmd_rollback(cfg, args.kind, names, args.yes)
        flags = Flags(args.migrations_applied, args.nginx_done, args.deploy_reviewed)
        if args.cmd == "backend":
            return cmd_backend(cfg, names, flags, args.yes)
        return cmd_web(cfg, names, flags, args.yes)
    except DeployError as e:
        say(f"\n停止：{e}")
        return 2
    except subprocess.CalledProcessError as e:
        say(f"\n停止：命令失败 {e.cmd}（退出码 {e.returncode}）")
        return 2


if __name__ == "__main__":
    sys.exit(main())
