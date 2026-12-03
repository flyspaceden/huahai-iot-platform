"""deploy.py 的少量单元测试：只测纯函数，不连任何服务器。

运行：python3 -m pytest scripts/release/test_deploy.py -q
  或：python3 -m unittest discover -s scripts/release -p 'test_*.py'
"""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deploy as d  # noqa: E402

CFG = d.Config()
NAMES = d.Names("fixx", "20261204", CFG)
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


def bash_syntax_ok(script: str) -> bool:
    return subprocess.run(["bash", "-n"], input=script.encode()).returncode == 0


class DropinNameTest(unittest.TestCase):
    def test_one_more_z(self):
        self.assertEqual(d.next_dropin_name("zzzz-images-20261203.conf", "fixx", "20261204"),
                         "zzzzz-fixx-20261204.conf")

    def test_sorts_after_last(self):
        last = "z" * 137 + "-species-20261203.conf"
        new = d.next_dropin_name(last, "a", "20261204")
        self.assertEqual(len(new) - len(new.lstrip("z")), 138)
        self.assertEqual(sorted([new, last])[-1], new)

    def test_rejects_unexpected(self):
        with self.assertRaises(d.DeployError):
            d.next_dropin_name("", "x", "20261204")
        with self.assertRaises(d.DeployError):
            d.next_dropin_name("10-override.conf", "x", "20261204")


class ClassifyTest(unittest.TestCase):
    def test_categories(self):
        c = d.classify_changes([
            "src/huahai_iot_farm/api.py", "scripts/x.py", "sql/080_x.sql", "uv.lock",
            "deploy/farm/nginx-farm-route-map.conf.example", "deploy/farm/farm-api.env.example",
            "admin-web/src/App.tsx", "docs/a.md", "tests/test_a.py", "",
        ])
        self.assertEqual(c.backend, ["src/huahai_iot_farm/api.py", "scripts/x.py"])
        self.assertEqual(c.migrations, ["sql/080_x.sql"])
        self.assertEqual(c.deps, ["uv.lock"])
        self.assertEqual(c.nginx, ["deploy/farm/nginx-farm-route-map.conf.example"])
        self.assertEqual(c.deploy_other, ["deploy/farm/farm-api.env.example"])
        self.assertEqual(c.web, ["admin-web/src/App.tsx"])
        self.assertEqual(c.ignored, ["docs/a.md", "tests/test_a.py"])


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
        errs, _ = d.evaluate_gate("backend", self.repo(), c, d.Flags(True, True, True))
        self.assertTrue(any("依赖" in e for e in errs))

    def test_web_only_and_order(self):
        web_only = d.classify_changes(["admin-web/src/a.tsx", "docs/x.md"])
        self.assertTrue(d.evaluate_gate("backend", self.repo(), web_only, d.Flags())[0])
        self.assertEqual(d.evaluate_gate("web", self.repo(), web_only, d.Flags())[0], [])
        both = d.classify_changes(["admin-web/src/a.tsx", "src/a.py"])
        self.assertTrue(any("先发后端" in e for e in d.evaluate_gate("web", self.repo(), both, d.Flags())[0]))

    def test_backend_already_online(self):
        errs, _ = d.evaluate_gate("backend", self.repo(online_sha=SHA_NEW), d.Changes(), d.Flags())
        self.assertTrue(any("已是 HEAD" in e for e in errs))


class ScriptTest(unittest.TestCase):
    def test_backend_script(self):
        probe = fake_probe()
        self.assertEqual(d.validate_probe(probe, CFG), [])
        plan = d.plan_dropins(probe, NAMES)
        s = d.render_backend_script(CFG, NAMES, probe, SHA_NEW, "c" * 64, plan)
        self.assertTrue(bash_syntax_ok(s))
        self.assertTrue(s.rstrip().endswith("main </dev/null"))
        for key in (
            "set -euo pipefail", "sha256sum", "cmp \"$OLD_R/uv.lock\"", "PYTHONPATH=%s",
            "install -d -m 700 \"$V\"", "systemd-before.tgz", "contract-before.txt",
            "systemctl daemon-reload", "DropInPaths", "restart_all", "healthz_ok",
            "pgrep -fc 'runtime_tasks.*--task evaluate'", "huahai-history-indexer",
            "trap on_exit EXIT", "rollback_backend", "rm -v -- \"$f\"",
            "/opt/huahai-iot-releases/farm-20261204-fixx/platform",
            "/data/import/farm-20261107/release-20261204-fixx/api.env",
            "/var/backups/huahai-release-20261204-fixx/dropins-fixx.txt",
            "huahai-farm-quality-reports@|zzzz-images-20261203.conf|zzzzz-fixx-20261204.conf",
            "z" * 139 + "-fixx-20261204.conf",
        ):
            self.assertIn(key, s, key)

    def test_rollback_and_web_scripts(self):
        for s in (
            d.render_probe_script(CFG),
            d.render_backend_stage1(NAMES),
            d.render_backend_rollback_script(CFG, NAMES),
            d.render_web_backup_script(CFG, NAMES, SHA_NEW),
            d.render_web_switch_script(CFG, NAMES, "assets/index-AbC_123.js"),
            d.render_web_rollback_script(CFG, NAMES),
        ):
            self.assertTrue(bash_syntax_ok(s))
        rb = d.render_backend_rollback_script(CFG, NAMES)
        self.assertIn("release-before.txt", rb)
        self.assertIn("rollback_backend", rb)
        sw = d.render_web_switch_script(CFG, NAMES, "assets/index-AbC_123.js")
        self.assertIn('mv -f "$W/index.html.new" "$W/index.html"', sw)
        self.assertIn("restore_web_index", sw)
        self.assertIn("web-index.before.html", d.render_web_rollback_script(CFG, NAMES))

    def test_two_hop_command_has_no_nested_quotes(self):
        cmd = d.iot_cmd(CFG, d.IOT_BASH)
        self.assertEqual(cmd[-1].split()[-4:], ["sudo", "-n", "bash", "-s"])
        self.assertNotIn("'", cmd[-1])
        self.assertNotIn('"', cmd[-1])
        with self.assertRaises(d.DeployError):
            d.iot_cmd(CFG, ["sh", "-c", "'a && b'"])


if __name__ == "__main__":
    unittest.main()
