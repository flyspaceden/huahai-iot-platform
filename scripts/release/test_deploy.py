"""deploy.py 的少量单元测试：只测纯函数，不连任何服务器。

运行：python3 -m pytest scripts/release/test_deploy.py -q
  或：python3 -m unittest discover -s scripts/release -p 'test_*.py'
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deploy as d  # noqa: E402

CFG = d.Config()
NAMES = d.Names("fixx", "20261204", CFG)
RUN = "backend-20261204120000"
OLD_R = "/opt/huahai-iot-releases/farm-20261203-images/platform"
SHA_OLD = "a" * 40
SHA_NEW = "b" * 40


def fake_probe() -> d.Probe:
    last = {n: "zzzz-images-20261203.conf" for n in d.DROPIN_UNITS}
    last["huahai-iot-admin"] = "z" * 138 + "-images-20261203.conf"
    return d.Probe(
        online_release=OLD_R,
        online_sha=SHA_OLD,
        unit_wd={u: OLD_R for u in d.UNITS},
        dropin_last=last,
        online_envfile="/data/import/farm-20261107/release-20261203-images/api.env",
    )


def backend_script() -> str:
    probe = fake_probe()
    return d.render_backend_script(CFG, NAMES, probe, SHA_NEW, "c" * 64, d.plan_dropins(probe, NAMES), RUN)


def bash_syntax_ok(script: str) -> bool:
    return subprocess.run(["bash", "-n"], input=script.encode()).returncode == 0


KOI = "huahai-farm-koi-scoring"
KBR = "huahai-farm-kb-recognition"
AIR = "huahai-farm-ai-reports"
BIL = "huahai-billing"
CAM = "huahai-camera-intake"
CMR = "huahai-farm-camera-routine"
STK = "huahai-stock-recognition"
CMA = "huahai-farm-camera-ai"


def probe_with_optional(installed: bool, dropin: str = "zzzz-images-20261203.conf") -> d.Probe:
    p = fake_probe()
    p.optional_installed = {KOI: installed}
    p.dropin_last[KOI] = dropin
    return p


def script_for(probe: d.Probe) -> str:
    return d.render_backend_script(CFG, NAMES, probe, SHA_NEW, "c" * 64, d.plan_dropins(probe, NAMES), RUN)


def koi_lines_are_optional_only(script: str) -> bool:
    """评分单元只能出现在可选单元清单、failed 排除式和 drop-in 计划里，不进 UNITS（重启 / 核对 / journal）。"""
    return all(line.startswith(("OPT_SPEC=", "OPT_FAILED_RE=")) or "|" in line
               for line in script.splitlines() if KOI in line)


class UnitListTest(unittest.TestCase):
    def test_mandatory_units_unchanged(self):
        self.assertEqual(len(d.UNITS), 10)
        self.assertEqual(d.UNITS[0], "huahai-iot-admin")  # admin 第一个重启
        self.assertEqual(d.UNITS[-1], "huahai-farm-water-analysis")
        self.assertEqual(d.DROPIN_UNITS, d.UNITS + d.TEMPLATE_UNITS)
        self.assertEqual(d.OPTIONAL_UNITS, (KOI, KBR, AIR, BIL, CAM, CMR, STK, CMA))
        self.assertNotIn(KOI, d.DROPIN_UNITS)
        self.assertNotIn(KBR, d.DROPIN_UNITS)
        self.assertNotIn(AIR, d.DROPIN_UNITS)
        self.assertNotIn(BIL, d.DROPIN_UNITS)
        self.assertNotIn(CAM, d.DROPIN_UNITS)
        self.assertNotIn(CMR, d.DROPIN_UNITS)
        self.assertNotIn(STK, d.DROPIN_UNITS)
        self.assertNotIn(CMA, d.DROPIN_UNITS)
        self.assertEqual(d.OPTIONAL_UNIT_CODE[KBR], "src/huahai_iot_farm/kb_recognition_worker.py")
        self.assertEqual(d.OPTIONAL_UNIT_CODE[AIR], "src/huahai_iot_farm/ai_report_worker.py")
        self.assertEqual(d.OPTIONAL_UNIT_CODE[BIL], "src/huahai_billing/app.py")
        self.assertEqual(d.OPTIONAL_UNIT_CODE[CAM], "src/huahai_iot_farm/camera_intake_app.py")
        self.assertEqual(d.OPTIONAL_UNIT_CODE[CMR], "src/huahai_iot_farm/camera_routine.py")
        self.assertEqual(d.OPTIONAL_UNIT_CODE[STK], "src/huahai_iot_farm/stock_document_worker.py")
        self.assertEqual(d.OPTIONAL_UNIT_CODE[CMA], "src/huahai_iot_farm/camera_ai_worker.py")

    def test_host_without_optional_unit_releases_normally(self):
        for probe in (fake_probe(), probe_with_optional(False), probe_with_optional(True, "")):
            self.assertEqual(d.validate_probe(probe, CFG), [])
            plan = d.plan_dropins(probe, NAMES)
            self.assertEqual(len(plan), 11)
            s = script_for(probe)
            self.assertTrue(bash_syntax_ok(s))
            self.assertIn("DROPIN_COUNT=11", s)
            self.assertIn("OPT_SPEC=''", s)
            self.assertNotIn(f"{KOI}|zzzz", s)

    def test_installed_optional_unit_gets_dropin_but_is_never_a_gate(self):
        probe = probe_with_optional(True)
        plan = d.plan_dropins(probe, NAMES)
        self.assertEqual(len(plan), 12)
        self.assertEqual(plan[-1], (KOI, "zzzz-images-20261203.conf", "zzzzz-fixx-20261204.conf"))
        s = script_for(probe)
        self.assertTrue(bash_syntax_ok(s))
        self.assertIn("DROPIN_COUNT=12", s)
        self.assertIn('= "$DROPIN_COUNT" ] || die', s)
        self.assertIn(f"OPT_SPEC='{KOI}|src/huahai_iot_farm/koi_score_worker.py'", s)
        self.assertIn('systemctl try-restart --no-block "$u"', s)
        self.assertIn('optional_kick "$R"', s)
        self.assertIn("optional_state", s)
        self.assertIn('grep -Ev "$OPT_FAILED_RE"', s)
        self.assertTrue(koi_lines_are_optional_only(s))
        self.assertNotIn(KOI, [line for line in s.splitlines() if line.startswith("UNITS=")][0])

    def test_rollback_kicks_or_stops_optional_unit(self):
        rb = d.render_backend_rollback_script(CFG, NAMES, "rollback-backend-1")
        self.assertTrue(bash_syntax_ok(rb))
        self.assertIn('optional_kick "$OLD_R"', rb)
        self.assertIn('systemctl stop --no-block "$u"', rb)
        self.assertIn('[ ! -f "$want/$code" ]', rb)
        self.assertTrue(koi_lines_are_optional_only(rb))

    def test_probe_and_summary(self):
        self.assertIn("OPTIONAL_INSTALLED", d.render_probe_script(CFG))
        p = d.parse_probe({"ONLINE_RELEASE": OLD_R, f"OPTIONAL_INSTALLED.{KOI}": "1", f"DROPIN_LAST.{KOI}": "zz-a-20261201.conf"})
        self.assertEqual(d.managed_optional_units(p), (KOI,))
        self.assertEqual(d.managed_optional_units(probe_with_optional(True, "10-override.conf")), ())
        self.assertEqual(d.optional_state_lines({f"OPTIONAL_STATE.{KOI}": "failed"}),
                         [f"- 可选单元 {KOI}：failed（只报告，不作为闸门）"])
        self.assertEqual(d.backend_outcome({"RESULT": "OK", f"OPTIONAL_STATE.{KOI}": "failed"}),
                         d.backend_outcome({"RESULT": "OK"}))


class DropinNameTest(unittest.TestCase):
    def test_one_more_z(self):
        self.assertEqual(d.next_dropin_name("zzzz-images-20261203.conf", "fixx", "20261204"),
                         "zzzzz-fixx-20261204.conf")

    def test_sorts_after_last(self):
        last = "z" * 137 + "-species-20261203.conf"
        new = d.next_dropin_name(last, "a", "20261204")
        self.assertEqual(len(new) - len(new.lstrip("z")), 138)
        self.assertEqual(sorted([new, last])[-1], new)

    def test_rejects_unexpected_and_too_long(self):
        for last in ("", "10-override.conf", "z" * 240 + "-x-20261203.conf"):
            with self.assertRaises(d.DeployError):
                d.next_dropin_name(last, "x", "20261204")


class ClassifyTest(unittest.TestCase):
    def test_categories(self):
        c = d.classify_changes([
            "src/huahai_iot_farm/api.py", "scripts/x.py", "sql/080_x.sql", "uv.lock",
            "deploy/farm/nginx-farm-route-map.conf.example", "deploy/farm/farm-api.env.example",
            "admin-web/src/App.tsx", "docs/a.md", "scripts/ci/scope.py", "scripts/release/deploy.py",
            "src/huahai_iot_admin/data/crop_pest_knowledge.json", "",
        ])
        self.assertEqual(c.backend, ["src/huahai_iot_farm/api.py", "scripts/x.py",
                                     "src/huahai_iot_admin/data/crop_pest_knowledge.json"])
        self.assertEqual(c.web, ["admin-web/src/App.tsx", "src/huahai_iot_admin/data/crop_pest_knowledge.json"])
        self.assertEqual(c.migrations, ["sql/080_x.sql"])
        self.assertEqual(c.deps, ["uv.lock"])
        self.assertEqual(c.nginx, ["deploy/farm/nginx-farm-route-map.conf.example"])
        self.assertEqual(c.deploy_other, ["deploy/farm/farm-api.env.example"])
        self.assertEqual(c.ignored, ["docs/a.md", "scripts/ci/scope.py", "scripts/release/deploy.py"])

    def test_package_excludes_tool_dirs(self):
        specs = d.package_pathspecs()
        self.assertIn(":(exclude)scripts/release", specs)
        self.assertIn(":(exclude)scripts/ci", specs)


class GateTest(unittest.TestCase):
    def repo(self, **kw):
        base = dict(clean=True, head=SHA_NEW, origin_main=SHA_NEW, online_sha=SHA_OLD, online_is_ancestor=True)
        base.update(kw)
        return d.RepoState(**base)

    def test_dirty_and_not_origin_main(self):
        errs, _ = d.evaluate_gate("check", self.repo(clean=False, origin_main=SHA_OLD), d.Changes(), d.Flags())
        self.assertEqual(len(errs), 2)

    def test_online_not_ancestor(self):
        errs, _ = d.evaluate_gate("backend", self.repo(online_is_ancestor=False), d.Changes(), d.Flags())
        self.assertTrue(any("不是 HEAD 的祖先" in e for e in errs))

    def test_flags_required(self):
        c = d.classify_changes(["src/a.py", "sql/1.sql", "deploy/nginx-x.conf.example"])
        errs, _ = d.evaluate_gate("backend", self.repo(), c, d.Flags())
        self.assertEqual(len(errs), 2)
        errs, _ = d.evaluate_gate("backend", self.repo(), c, d.Flags(migrations_applied=True, nginx_done=True))
        self.assertEqual(errs, [])

    def test_deps_always_refused(self):
        c = d.classify_changes(["src/a.py", "pyproject.toml"])
        errs, _ = d.evaluate_gate("backend", self.repo(), c, d.Flags(True, True, True, True))
        self.assertTrue(any("依赖" in e for e in errs))

    def test_web_only_and_order(self):
        web_only = d.classify_changes(["admin-web/src/a.tsx", "docs/x.md"])
        self.assertTrue(d.evaluate_gate("backend", self.repo(), web_only, d.Flags())[0])
        self.assertEqual(d.evaluate_gate("web", self.repo(), web_only, d.Flags())[0], [])
        both = d.classify_changes(["admin-web/src/a.tsx", "src/a.py"])
        self.assertTrue(any("先发后端" in e for e in d.evaluate_gate("web", self.repo(), both, d.Flags())[0]))

    def test_l2_gate(self):
        c = d.classify_changes(["src/a.py"])
        errs, _ = d.evaluate_gate("backend", self.repo(), c, d.Flags(), ["src/a.py"])
        self.assertTrue(any("L2" in e and "src/a.py" in e for e in errs))
        self.assertEqual(d.evaluate_gate("backend", self.repo(), c, d.Flags(l2_approved=True), ["src/a.py"])[0], [])

    def test_l2_loader_falls_back_to_all(self):
        with tempfile.TemporaryDirectory() as t:
            hits, note = d.load_l2_hits(Path(t), ["src/a.py", "docs/b.md"])
            self.assertEqual(hits, ["src/a.py", "docs/b.md"])
            self.assertIsNotNone(note)
            (Path(t) / "scripts" / "ci").mkdir(parents=True)
            (Path(t) / "scripts" / "ci" / "scope.py").write_text(
                "def l2_hit(paths):\n    return [p for p in paths if p.startswith('src/')]\n")
            self.assertEqual(d.load_l2_hits(Path(t), ["src/a.py", "docs/b.md"]), (["src/a.py"], None))


class RealScopeTest(unittest.TestCase):
    """直接加载仓库里真实的 scripts/ci/scope.py（曾因未登记 sys.modules 而必定导入失败）。"""

    ROOT = Path(__file__).resolve().parents[2]

    def test_path_hits(self):
        hits, note = d.load_l2_hits(self.ROOT, ["docs/a.md", "sql/x.sql"])
        self.assertIsNone(note)
        self.assertEqual(hits, ["sql/x.sql"])

    def test_content_hits_from_diff(self):
        diff = ("diff --git a/src/huahai_iot_farm/overview.py b/src/huahai_iot_farm/overview.py\n"
                "--- a/src/huahai_iot_farm/overview.py\n+++ b/src/huahai_iot_farm/overview.py\n"
                "@@ -10 +9,0 @@\n-    service.require(user, 'pond:read', org)\n")
        hits, note = d.load_l2_hits(self.ROOT, ["src/huahai_iot_farm/overview.py", "docs/a.md"], diff)
        self.assertIsNone(note)
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].startswith("src/huahai_iot_farm/overview.py"))


class OutcomeTest(unittest.TestCase):
    def test_rollback_failed_hint_does_not_suggest_list_delete(self):
        hint = "\n".join(d.backend_manual_hint(CFG, NAMES, {"SWITCHED": "1", "ROLLBACK": "FAILED"}))
        self.assertNotIn("xargs rm", hint)
        self.assertIn("只重启 + 核对", hint)
        self.assertIn("xargs rm", "\n".join(d.backend_manual_hint(CFG, NAMES, {"SWITCHED": "1"})))

    def test_status_split_and_verdict(self):
        head, runs = d.split_status_events([
            ("CUR_WD", "/x"), ("RUN", "backend-20261204120000"), ("SWITCHED", "1"), ("RUNNING", "1"),
            ("RUN", "web-switch-20261204130000"), ("RESULT", "OK"),
        ])
        self.assertEqual(head, {"CUR_WD": "/x"})
        self.assertEqual(d.run_verdict(*runs[0]), "仍在执行")
        self.assertIn("服务器已换入口", d.run_verdict(*runs[1]))

    def test_backend(self):
        self.assertEqual(d.backend_outcome({"RESULT": "OK"}), ("成功", False))
        self.assertFalse(d.backend_outcome({"SWITCHED": "1", "ROLLBACK": "OK", "RESULT": "FAILED"})[1])
        self.assertTrue(d.backend_outcome({"SWITCHED": "1", "ROLLBACK": "FAILED"})[1])
        self.assertTrue(d.backend_outcome({"SWITCHED": "1"})[1])
        self.assertFalse(d.backend_outcome({"DROPINS_WRITTEN": "1", "DROPINS_REMOVED": "OK", "RESULT": "FAILED"})[1])
        self.assertTrue(d.backend_outcome({"DROPINS_WRITTEN": "1"})[1])
        self.assertIn("线上未变", d.backend_outcome({"RESULT": "FAILED"})[0])
        self.assertIn("未知", d.backend_outcome({})[0])  # 本机中断、没拿到结束标记

    def test_web(self):
        self.assertEqual(d.web_outcome({"RESULT": "OK"}, True, None), ("成功", False))
        self.assertFalse(d.web_outcome({"RESULT": "OK"}, False, {"ROLLBACK": "OK"})[1])
        self.assertTrue(d.web_outcome({"RESULT": "OK"}, False, {"ROLLBACK": "FAILED"})[1])
        self.assertTrue(d.web_outcome({"RESULT": "FAILED", "SWITCHED": "1", "ROLLBACK": "FAILED"}, None, None)[1])
        self.assertTrue(d.web_outcome({}, None, None)[1])


class ScriptTest(unittest.TestCase):
    def test_backend_script(self):
        self.assertEqual(d.validate_probe(fake_probe(), CFG), [])
        s = backend_script()
        self.assertTrue(bash_syntax_ok(s))
        self.assertTrue(s.rstrip().endswith("main </dev/null"))
        for key in (
            "set -euo pipefail", "flock -n 9", "/run/lock/huahai-release.lock", "local rc=$?; set +e",
            "sha256sum", "cmp \"$OLD_R/uv.lock\"", "PYTHONPATH=%s", "systemd-before.tgz", "contract-before.txt",
            "failed-before.txt", "systemctl daemon-reload", "DropInPaths", "restart_all", "healthz_ok",
            "journal_bad", "pgrep -fc 'runtime_tasks.*--task evaluate'", "huahai-history-indexer",
            "trap on_exit EXIT", "rollback_backend", "remove_new_dropins",
            "@@ DROPINS_WRITTEN=1", "@@ SWITCHED=1",
            "/opt/huahai-iot-releases/farm-20261204-fixx/platform",
            "/var/backups/huahai-release-20261204-fixx/dropins-fixx.txt",
            f"/var/backups/huahai-release-20261204-fixx/{RUN}.done",
            "huahai-farm-quality-reports@|zzzz-images-20261203.conf|zzzzz-fixx-20261204.conf",
            "z" * 139 + "-fixx-20261204.conf",
        ):
            self.assertIn(key, s, key)
        # 先把路径记进清单，再写文件（中途失败也能按清单删）
        self.assertLess(s.index('echo "$f" >> "$DROPIN_LIST"'), s.index("printf '[Service]"))
        # journal 只看本次单元
        self.assertNotIn("'huahai-farm-*'", s)

    def test_mutating_scripts_take_lock_and_parse(self):
        mutating = (
            d.render_backend_stage1(CFG, NAMES),
            backend_script(),
            d.render_backend_rollback_script(CFG, NAMES, "rollback-backend-1"),
            d.render_web_backup_script(CFG, NAMES, SHA_NEW),
            d.render_web_switch_script(CFG, NAMES, "assets/index-AbC_123.js", "web-switch-1"),
            d.render_web_rollback_script(CFG, NAMES, "rollback-web-1"),
        )
        for s in mutating:
            self.assertTrue(bash_syntax_ok(s))
            self.assertIn("flock -n 9", s)
        for s in (d.render_probe_script(CFG), d.render_follow_script(NAMES, RUN, 60),
                  d.render_status_script(CFG, NAMES, "backend"), d.render_status_script(CFG, NAMES, "web")):
            self.assertTrue(bash_syntax_ok(s))
            self.assertNotIn("flock", s)

    def test_rollback_checks_current_version(self):
        rb = d.render_backend_rollback_script(CFG, NAMES, "rollback-backend-1")
        self.assertIn('[ "$cur" = "$NEW_R" ]', rb)
        # 只有留下 rollback-failed 标记时才重试；否则直接退出、不重启
        self.assertIn('[ "$cur" = "$OLD_R" ] && [ "$left" = 0 ] && [ -f "$V/rollback-failed" ]', rb)
        self.assertIn("无需回滚（未重启任何单元）", rb)
        self.assertIn('touch "$V/rollback-failed"', d.render_backend_rollback_script(CFG, NAMES, "r"))
        wr = d.render_web_rollback_script(CFG, NAMES, "rollback-web-1")
        self.assertIn("web-entry-new.txt", wr)
        self.assertIn('[ "$cur" = "$want" ]', wr)
        self.assertIn("web-entry-new.txt", d.render_web_switch_script(CFG, NAMES, "assets/index-a.js", "w"))

    def test_launcher_detaches(self):
        launcher = d.render_launcher(NAMES, RUN, backend_script())
        self.assertTrue(bash_syntax_ok(launcher))
        self.assertIn("systemd-run --quiet --collect", launcher)
        self.assertIn("setsid nohup", launcher)
        self.assertIn("rollback_backend", launcher)  # 主脚本整段写进备份目录
        with self.assertRaises(d.DeployError):
            d.render_launcher(NAMES, RUN, "echo\n" + d.PAYLOAD_EOF + "\n")

    def test_two_hop_command(self):
        cmd = d.iot_cmd(CFG, d.IOT_BASH)
        self.assertEqual(cmd[-1].split()[-4:], ["sudo", "-n", "bash", "-s"])
        self.assertIn("ServerAliveInterval=15", cmd[-1])
        self.assertIn("ServerAliveInterval=15", cmd)
        self.assertNotIn("'", cmd[-1])
        with self.assertRaises(d.DeployError):
            d.iot_cmd(CFG, ["sh", "-c", "'a && b'"])


if __name__ == "__main__":
    unittest.main()


class RsyncChmodTest(unittest.TestCase):
    def test_chmod_uses_symbolic_modes_for_macos_rsync_269(self):
        # macOS 自带 rsync 2.6.9 不认数字写法（D755,F644 要 3.1+），只能用符号写法
        cmd = d.rsync_cmd(CFG, "dist/", "/var/www/x/", [])
        chmod = [a for a in cmd if a.startswith("--chmod=")]
        self.assertEqual(chmod, ["--chmod=Du=rwx,Dgo=rx,Fu=rw,Fgo=r"])
