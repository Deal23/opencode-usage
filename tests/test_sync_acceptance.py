import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "sync_acceptance.py"
SPEC = importlib.util.spec_from_file_location("ocusage_sync_acceptance", SCRIPT)
ACCEPTANCE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ACCEPTANCE)


class SyncAcceptanceTests(unittest.TestCase):
    def test_two_workspace_acceptance_report_covers_all_scenarios(self):
        from opencode_usage import __version__

        report = ACCEPTANCE.run_acceptance()
        self.assertTrue(report["ok"])
        self.assertEqual(report["version"], __version__)
        self.assertEqual(set(report["scenarios"]), set(ACCEPTANCE.SCENARIOS))

        exchange = report["scenarios"]["a_to_b_to_a"]
        self.assertEqual(exchange["a_initial_records"], 1)
        self.assertEqual(exchange["b_imported_added"], 1)
        self.assertEqual(exchange["a_return_imported_added"], 1)
        self.assertEqual(exchange["final_records_each"], 2)
        self.assertEqual(exchange["repeat"], {
            "a_format": "gzip",
            "b_format": "json",
            "b_updated": 1,
            "a_while_delayed_updated": 0,
            "a_return_updated": 1,
            "a_format_after_switch": "json",
        })

        duplicate = report["scenarios"]["duplicate_idempotent"]
        self.assertEqual(duplicate["a_skipped"], 1)
        self.assertEqual(duplicate["b_skipped"], 1)
        self.assertEqual(duplicate["added"], 0)
        self.assertEqual(duplicate["updated"], 0)

        isolated = report["scenarios"]["source_isolation"]
        self.assertEqual(isolated["a_published"], ["acceptance-message-a"])
        self.assertEqual(isolated["b_published"], ["acceptance-message-b"])
        self.assertEqual(isolated["ledger_sources_each"], 2)

        metadata = report["scenarios"]["metadata_completion"]
        self.assertEqual(metadata["sessions_each"], 2)
        self.assertEqual(metadata["titles"], ["Alpha title", "Beta title"])

        recovery = report["scenarios"]["missing_local_db_recovery"]
        self.assertEqual(recovery["records"], 2)
        self.assertEqual(recovery["published_records"], 1)
        self.assertTrue(recovery["collection_error"])

        corrupt = report["scenarios"]["corrupt_snapshot_retention"]
        self.assertEqual(corrupt["failed"], 1)
        self.assertTrue(corrupt["retained"])
        self.assertTrue(corrupt["ledger_unchanged"])

        identity = report["scenarios"]["identity_mismatch_blocking"]
        self.assertIn("其他设备", identity["owner_error"])
        self.assertIn("不符", identity["configured_error"])
        self.assertTrue(identity["ledger_unchanged"])

    def test_acceptance_script_runs_directly_and_emits_json(self):
        for encoding in (None, "cp1252"):
            with self.subTest(console_encoding=encoding):
                env = dict(os.environ)
                if encoding:
                    env["PYTHONIOENCODING"] = encoding
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "--json"],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=env,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                report = json.loads(result.stdout)
                self.assertTrue(report["ok"])
                self.assertEqual(set(report["scenarios"]), set(ACCEPTANCE.SCENARIOS))


if __name__ == "__main__":
    unittest.main()
