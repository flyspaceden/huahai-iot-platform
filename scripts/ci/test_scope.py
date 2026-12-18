"""scope.py 的少量单测（只用标准库；CI 用 python3 -m unittest 跑，不需要装依赖）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scope import classify, l2_content_hit, l2_hit, parse_changed_lines, summary_markdown  # noqa: E402


class ClassifyTest(unittest.TestCase):
    def test_docs_only_is_l0_and_runs_nothing(self):
        r = classify(["docs/FOO.md", "docs/img/a.png", "plan.md"], added=["docs/img/a.png"])
        self.assertEqual((r.scope, r.tier, r.web, r.python), ("docs-only", "L0", False, False))

    def test_doc_read_by_tests_runs_python(self):
        r = classify(["docs/DEPLOYMENT.md"], docs_referenced_by=["tests/test_x.py"])
        self.assertEqual(r.scope, "python")

    def test_web_css_is_l0_and_tsx_is_l1(self):
        self.assertEqual(classify(["admin-web/src/AdminSidebar.css"]).tier, "L0")
        r = classify(["admin-web/src/HarvestReport.tsx"])
        self.assertEqual((r.scope, r.tier, r.web_full), ("web", "L1", False))
        self.assertEqual(r.web_files, ["admin-web/src/HarvestReport.tsx"])

    def test_new_code_file_or_too_many_files_is_not_l0(self):
        self.assertEqual(classify(["admin-web/src/New.css"], added=["admin-web/src/New.css"]).tier, "L1")
        self.assertEqual(classify([f"docs/d{i}.md" for i in range(11)]).tier, "L1")

    def test_l2_paths(self):
        for path in [
            "sql/postgresql/migrations/090_x.sql", "deploy/nginx/farm-oa-binding-routes.conf",
            "firmware/ed1_v2/main.py", ".github/workflows/ci.yml", "scripts/release/deploy.py", "scripts/ci/scope.py",
            "pyproject.toml", "uv.lock", "admin-web/package-lock.json", "AGENTS.md", "REVIEW.md",
            "docs/operations/release-tiers.md", "src/huahai_iot_admin/phone_auth.py",
            "src/huahai_iot_farm/permissions.py", "src/huahai_iot/mqtt_ingest.py",
            "src/huahai_iot_farm/alert_notifications.py", "src/huahai_iot_farm/wechat_auth.py",
            "admin-web/src/QrLogin.tsx", "admin-web/src/GatewayOnboardingWorkspace.tsx",
        ]:
            with self.subTest(path=path):
                r = classify([path])
                self.assertEqual(r.tier, "L2")
                self.assertEqual(r.l2_hits, [path])

    def test_l2_hit_is_path_only_list_api(self):
        self.assertEqual(l2_hit(["docs/a.md", "sql/x.sql", "src/huahai_iot_farm/insurer_home.py"]),
                         ["sql/x.sql", "src/huahai_iot_farm/insurer_home.py"])
        self.assertEqual(l2_hit([]), [])

    def test_added_auth_lines_make_l2(self):
        path = "src/huahai_iot_farm/overview.py"
        self.assertEqual(classify([path], added_lines={path: "x = 1"}).tier, "L1")
        r = classify([path], added_lines={path: "    service.require(user, 'pond:read', org)"})
        self.assertEqual(r.tier, "L2")
        self.assertTrue(r.l2_hits[0].startswith(path))

    def test_deleted_auth_lines_and_private_require_make_l2(self):
        diff = (
            "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n"
            "@@ -3 +2,0 @@\n-    service.require(user, 'pond:read', org)\n"
            "diff --git a/src/b.py b/src/b.py\n--- a/src/b.py\n+++ b/src/b.py\n"
            "@@ -1,0 +2 @@\n+    _require(value)\n"
            "diff --git a/sql/c.sql b/sql/c.sql\n--- a/sql/c.sql\n+++ /dev/null\n"
            "@@ -1 +0,0 @@\n--- 注释行，删掉后在 -U0 里以 --- 开头\n"
        )
        lines = parse_changed_lines(diff)
        self.assertEqual(lines["src/a.py"], "    service.require(user, 'pond:read', org)")
        self.assertEqual(lines["sql/c.sql"], "-- 注释行，删掉后在 -U0 里以 --- 开头")
        self.assertEqual(l2_content_hit(lines), ["src/a.py", "src/b.py"])
        self.assertEqual(l2_content_hit({"src/x.py": "check(x).require(y)"}), ["src/x.py"])

    def test_doc_read_by_web_runs_full_vitest_even_when_l0(self):
        r = classify(["docs/KNOWLEDGE.md"], docs_referenced_by=["admin-web/src/Knowledge.test.tsx"])
        self.assertEqual((r.tier, r.web, r.web_tests), ("L0", True, "full"))
        self.assertEqual(classify(["admin-web/src/AdminSidebar.css"]).web_tests, "none")

    def test_python_change_is_l1_and_mixed_is_both(self):
        r = classify(["src/huahai_iot_farm/koi_texts.py", "tests/farm/test_koi_texts.py"])
        self.assertEqual((r.scope, r.tier), ("python", "L1"))
        self.assertEqual(classify(["src/huahai_iot/advice.py", "admin-web/src/App.tsx"]).scope, "both")

    def test_shared_knowledge_data_also_runs_web(self):
        r = classify(["src/huahai_iot_admin/data/crop_pest_knowledge.json"])
        self.assertEqual((r.scope, r.web_full), ("both", True))

    def test_ci_change_runs_everything(self):
        r = classify(["scripts/ci/scope.py"])
        self.assertEqual((r.scope, r.web_full), ("both", True))

    def test_unknown_range_is_full(self):
        r = classify([], force_full=True)
        self.assertEqual((r.scope, r.tier, r.web_full), ("both", "L2", True))
        self.assertIn("L2", summary_markdown(r))


if __name__ == "__main__":
    unittest.main()
