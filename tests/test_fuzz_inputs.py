"""Bounded, seeded malformed-input tests for sync and adjacent trust boundaries."""

import copy
from contextlib import closing
import http.client
import io
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import zipfile

from opencode_usage import core, interaction, prices, report_server, sync, update, workspace


SNAPSHOT_SEED = 0x0265A
SNAPSHOT_CASES = 64
PRICE_SEED = 0x0265B
PRICE_CASES = 64
JSON_SEED = 0x0265C
JSON_CASES = 48
ZIP_SEED = 0x0265D
ZIP_CASES = 20
HTTP_SEED = 0x0265E
HTTP_CASES = 48


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=True, separators=(",", ":")).encode("utf-8")


def _ledger_fingerprint(ledger):
    with closing(core.readonly(ledger)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = {}
        if "usage" in tables:
            result["usage"] = db.execute(
                "SELECT " + ",".join(core.FIELDS) + " FROM usage ORDER BY message_id"
            ).fetchall()
        if "message_sources" in tables:
            result["sources"] = db.execute(
                "SELECT message_id,device_id,device_name FROM message_sources "
                "ORDER BY message_id,device_id"
            ).fetchall()
        if "session_meta" in tables:
            result["metadata"] = db.execute(
                "SELECT session_id,title,project,time_updated FROM session_meta "
                "ORDER BY session_id"
            ).fetchall()
        return result


def _valid_row(message_id="fuzz-message", session_id="fuzz-session"):
    return dict(
        message_id=message_id,
        session_id=session_id,
        created_ms=1760000000000,
        provider="fuzz-provider",
        model="fuzz-model",
        input=5,
        output=2,
        reasoning=0,
        cache_read=1,
        cache_write=0,
        cost=0.01,
    )


def _valid_snapshot():
    row = _valid_row()
    return {
        "format": "ocusage-snapshot",
        "version": 2,
        "device": "fuzz-device",
        "device_name": "Fuzz device",
        "exported_at": "2026-01-01T00:00:00+00:00",
        "records": [row],
        "sources": {
            row["message_id"]: [{"id": "fuzz-device", "name": "Fuzz device"}]
        },
        "sessions": [
            {
                "session_id": row["session_id"],
                "title": "Fuzz title",
                "project": "/fuzz/project",
                "time_updated": 1760000000001,
            }
        ],
    }


def _invalid_snapshot_bytes(rng, index):
    if index == 0:
        return b"{broken"
    if index == 1:
        return b"\xff"
    choice = rng.randrange(18)
    if choice == 0:
        return _json_bytes(rng.choice([None, [], "snapshot", 1, True]))
    data = copy.deepcopy(_valid_snapshot())
    if choice == 1:
        data["format"] = rng.choice([None, "", "other", 1])
    elif choice == 2:
        data["version"] = rng.choice([None, True, False, 0, 3, "2", 2.0])
    elif choice == 3:
        data["device"] = rng.choice([None, "", "   ", 1, []])
    elif choice == 4:
        data["records"] = rng.choice([None, {}, "records", 1])
    elif choice == 5:
        data["records"] = [rng.choice([None, [], "row", 1])]
    elif choice == 6:
        data["records"] = [copy.deepcopy(data["records"][0]), copy.deepcopy(data["records"][0])]
    elif choice == 7:
        row = data["records"][0]
        row.pop(rng.choice(list(core.FIELDS)))
    elif choice == 8:
        data["records"][0]["unexpected"] = "field"
    elif choice == 9:
        field = rng.choice(["message_id", "session_id", "provider", "model"])
        data["records"][0][field] = rng.choice([None, "", 1, True, []])
    elif choice == 10:
        field = rng.choice(["created_ms", *core.COUNTS])
        data["records"][0][field] = rng.choice([-1, True, 1.5, "1", None])
    elif choice == 11:
        field = rng.choice(["created_ms", *core.COUNTS])
        data["records"][0][field] = core.SQLITE_MAX_INT + 1
    elif choice == 12:
        data["records"][0]["cost"] = rng.choice(
            [-1, True, "0", None, float("nan"), float("inf"), 10 ** 100]
        )
    elif choice == 13:
        data["sources"] = rng.choice(
            [None, [], "sources", {"missing-message": []}, {"fuzz-message": {}}]
        )
    elif choice == 14:
        data["sources"]["fuzz-message"] = rng.choice(
            [[None], [{}], [{"id": "", "name": "x"}], [{"id": "d", "name": 1}]]
        )
    elif choice == 15:
        data["sessions"] = rng.choice([None, {}, "sessions", [None], [{}]])
    elif choice == 16:
        data["sessions"][0]["title"] = rng.choice([1, True, [], {}])
    else:
        data["sessions"][0]["time_updated"] = rng.choice(
            [-1, True, 1.5, "1", core.MAX_TIMESTAMP_MS + 1]
        )
    return _json_bytes(data)


class SnapshotFuzzTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ocu-fuzz-snapshot-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ledger = self.root / "ledger.db"
        self.source = self.root / "candidate.snapshot.json"
        row = _valid_row()
        core.store([row], self.ledger, {"fuzz-message": [{"id": "local", "name": "Local"}]})
        self.before = _ledger_fingerprint(self.ledger)

    def test_seeded_invalid_snapshots_are_rejected_without_writes(self):
        rng = random.Random(SNAPSHOT_SEED)
        for index in range(SNAPSHOT_CASES):
            with self.subTest(index=index):
                raw = _invalid_snapshot_bytes(rng, index)
                self.source.write_bytes(raw)
                with self.assertRaises(ValueError):
                    sync.import_snapshot(self.source, self.ledger)
                self.assertEqual(self.source.read_bytes(), raw)
                self.assertEqual(_ledger_fingerprint(self.ledger), self.before)


def _valid_price_rule():
    return {
        "provider": "fuzz-provider",
        "model": "fuzz-model",
        "effective_from": "2026-01-01",
        "currency": "CNY",
        "input": 1,
        "output": 2,
        "cache_read": 0.1,
    }


def _invalid_price_candidate(rng, index):
    if index == 0:
        return None
    if index == 1:
        return {}
    choice = rng.randrange(17)
    if choice == 0:
        return rng.choice([None, {}, "rules", 1, True])
    rule = _valid_price_rule()
    if choice == 1:
        return [rng.choice([None, [], "rule", 1, True])]
    if choice == 2:
        rule.pop(rng.choice(["provider", "model", "effective_from"]))
    elif choice == 3:
        rule[rng.choice(["provider", "model", "effective_from"])] = rng.choice([None, 1, True, []])
    elif choice == 4:
        rule["effective_from"] = rng.choice(["", "not-a-date", "2026-02-30", "2026-13-01"])
    elif choice == 5:
        rule["currency"] = rng.choice(["EUR", "", None, 1])
    elif choice == 6:
        rule[rng.choice(["input", "output", "cache_read", "cache_write"])] = rng.choice(
            [-1, True, "1", float("nan"), float("inf"), 10 ** 1000]
        )
    elif choice == 7:
        rule["pricing_type"] = rng.choice(["unknown", "", None])
    elif choice == 8:
        rule["tiers"] = rng.choice([None, {}, "tiers", [None], [{"condition": "bad"}]])
    elif choice in (9, 10):
        # Keep the seeded fuzz stream focused on errors production already
        # normalizes. Malformed legacy date containers have dedicated regression
        # cases below because they currently escape as KeyError/TypeError.
        rule["input"] = rng.choice([-1, True, "1", float("nan")])
    elif choice == 11:
        rule.update(
            provider="deepseek",
            model="deepseek-flash",
            currency="CNY",
            pricing_type="deepseek_legacy",
            peak=[],
            window_start="2026-09-25",
            window_end="2026-12-31",
            holidays=[],
        )
    elif choice == 12:
        rule.update(
            provider="reverix",
            pricing_type="reverix_legacy",
            tiers=[{"condition": "bad", "input": 1}],
        )
    elif choice == 13:
        rule.update(
            provider="reverix",
            pricing_type="reverix_legacy",
            tiers=[{"condition": "上下文 > 1", "input": True}],
        )
    elif choice == 14:
        rule.update(
            provider="opencode",
            pricing_type="opencode_context",
            currency="CNY",
            tiers=[],
        )
    elif choice == 15:
        rule.update(
            provider="opencode",
            pricing_type="opencode_context",
            currency="USD",
            tiers=[{"condition": "bad", "input": 1}],
        )
    else:
        return [copy.deepcopy(rule), copy.deepcopy(rule)]
    return [rule]


class PriceRuleFuzzTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ocu-fuzz-prices-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.local = self.home / "model-prices.json"
        self.shared = self.home / "shared-prices.json"
        self.local_bytes = _json_bytes([_valid_price_rule()])
        self.shared_bytes = _json_bytes([
            {
                "provider": "other-provider",
                "model": "other-model",
                "effective_from": "2026-01-01",
                "input": 3,
            }
        ])
        self.local.write_bytes(self.local_bytes)
        self.shared.write_bytes(self.shared_bytes)

    def test_seeded_invalid_price_rules_are_rejected_without_writes(self):
        rng = random.Random(PRICE_SEED)
        for index in range(PRICE_CASES):
            with self.subTest(index=index):
                self.local.write_bytes(self.local_bytes)
                self.shared.write_bytes(self.shared_bytes)
                candidate = _invalid_price_candidate(rng, index)
                expected_shared = self.shared_bytes
                try:
                    if index % 3 == 0:
                        with self.assertRaises(ValueError):
                            prices.save_rule(self.home, candidate)
                    else:
                        expected_shared = _json_bytes(candidate)
                        self.shared.write_bytes(expected_shared)
                        mode = rng.choice(["append", "overwrite", "replace"])
                        with self.assertRaises(ValueError):
                            prices.sync_file(self.home, self.shared, mode)
                finally:
                    self.assertEqual(self.local.read_bytes(), self.local_bytes)
                    self.assertEqual(self.shared.read_bytes(), expected_shared)
                    self.assertEqual(list((self.home / "backups").glob("*")), [])

    def test_deepseek_legacy_date_shape_errors_are_controlled_and_atomic(self):
        base = {
            "provider": "deepseek",
            "model": "deepseek-flash",
            "effective_from": "2026-01-01",
            "currency": "CNY",
            "pricing_type": "deepseek_legacy",
            "input": 1,
            "cache_read": 0.02,
            "output": 4,
            "peak": {"input": 2, "cache_read": 0.04, "output": 8},
            "window_start": "2026-09-25",
            "window_end": "2026-12-31",
            "holidays": ["2026-09-25"],
        }
        missing_window = copy.deepcopy(base)
        missing_window.pop("window_start")
        bad_holiday = copy.deepcopy(base)
        bad_holiday["holidays"] = [1]
        for index, rule in enumerate((missing_window, bad_holiday)):
            with self.subTest(index=index):
                self.local.write_bytes(self.local_bytes)
                raw = _json_bytes([rule])
                self.shared.write_bytes(raw)
                try:
                    with self.assertRaises(ValueError):
                        prices.sync_file(self.home, self.shared, "replace")
                finally:
                    self.assertEqual(self.local.read_bytes(), self.local_bytes)
                    self.assertEqual(self.shared.read_bytes(), raw)
                    self.assertEqual(list((self.home / "backups").glob("*")), [])


class IdentityStateJsonFuzzTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ocu-fuzz-json-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.user_home = self.root / "machine"
        self.work = self.root / "workspace"
        self.user_home.mkdir()
        self.work.mkdir()
        self.identity_path = self.user_home / ".config" / "ocusage" / "identity.json"
        self.identity_path.parent.mkdir(parents=True)
        self.owner = self.work / "workspace-owner.json"
        self.ledger = self.work / "ledger.db"
        self.ledger.write_bytes(b"ledger sentinel")
        self.config = {"device": "device-a"}

    def test_seeded_invalid_identity_and_owner_json_is_blocked_without_writes(self):
        rng = random.Random(JSON_SEED)
        invalid_values = [
            None,
            [],
            {},
            {"id": None},
            {"id": ""},
            {"id": "   "},
            {"id": 1},
            {"id": True},
            {"id": []},
            {"id": {}},
            {"id": "device-b"},
        ]
        raw_values = [b"{broken", b"\xff", b""]
        valid_identity = b'{"id":"device-a"}'
        valid_owner = b'{"id":"device-a"}'
        for index in range(JSON_CASES):
            with self.subTest(index=index):
                if index % 2 == 0:
                    identity_raw = rng.choice(raw_values) if index % 4 == 0 else _json_bytes(
                        rng.choice(invalid_values)
                    )
                    owner_raw = valid_owner
                else:
                    identity_raw = valid_identity
                    owner_raw = rng.choice(raw_values) if index % 4 == 1 else _json_bytes(
                        rng.choice(invalid_values)
                    )
                self.identity_path.write_bytes(identity_raw)
                self.owner.write_bytes(owner_raw)
                before_owner = self.owner.read_bytes()
                with patch.object(Path, "home", return_value=self.user_home):
                    with self.assertRaises(ValueError):
                        interaction.identity(self.config, self.work, lambda _: True)
                self.assertEqual(self.identity_path.read_bytes(), identity_raw)
                self.assertEqual(self.owner.read_bytes(), before_owner)
                self.assertEqual(self.ledger.read_bytes(), b"ledger sentinel")

    def test_seeded_invalid_identity_file_never_creates_or_replaces_owner(self):
        rng = random.Random(JSON_SEED + 1)
        valid_owner = b'{"id":"device-a"}'
        candidates = [b"{broken", b"\xff", b"[]", b"{}", b'{"id":""}', b'{"id":3}']
        for index in range(24):
            with self.subTest(index=index):
                raw = candidates[index] if index < len(candidates) else _json_bytes(
                    rng.choice([None, [], {}, {"id": None}, {"id": True}])
                )
                self.identity_path.write_bytes(raw)
                if index % 2:
                    self.owner.write_bytes(valid_owner)
                else:
                    self.owner.unlink(missing_ok=True)
                with patch.object(Path, "home", return_value=self.user_home):
                    with self.assertRaises(ValueError):
                        interaction.identity(self.config, self.work, lambda _: True)
                self.assertEqual(self.identity_path.read_bytes(), raw)
                if index % 2:
                    self.assertEqual(self.owner.read_bytes(), valid_owner)
                else:
                    self.assertFalse(self.owner.exists())
                self.assertEqual(self.ledger.read_bytes(), b"ledger sentinel")

    def test_seeded_invalid_sync_state_and_pointer_json_is_preserved(self):
        rng = random.Random(JSON_SEED + 2)
        state_path = self.work / ".state" / "sync-state.json"
        state_path.parent.mkdir()
        pointer = self.root / "workspace-pointer.json"
        state_candidates = [
            None,
            [],
            {},
            {"devices": None},
            {"devices": []},
            {"devices": {"device-a": None}},
            {"devices": {"device-a": []}},
            {"devices": {"device-a": {"recent_hashes": None}}},
            {"devices": {"device-a": {"recent_hashes": {}}}},
            {"devices": {"device-a": {"recent_hashes": "hash"}}},
        ]
        pointer_candidates = [
            None,
            [],
            {},
            {"workspace": None},
            {"workspace": ""},
            {"workspace": "   "},
            {"workspace": 1},
            {"workspace": "relative/path"},
            {"workspace": str(self.root / "missing-workspace")},
        ]
        for index in range(JSON_CASES):
            with self.subTest(index=index):
                if index % 3 == 0:
                    state_raw = rng.choice([b"{broken", b"\xff", b""])
                else:
                    state_raw = _json_bytes(rng.choice(state_candidates))
                state_path.write_bytes(state_raw)
                with self.assertRaises(ValueError):
                    sync.load(self.work)
                self.assertEqual(state_path.read_bytes(), state_raw)

                pointer_raw = _json_bytes(rng.choice(pointer_candidates))
                pointer.write_bytes(pointer_raw)
                with patch.object(workspace, "pointer", return_value=pointer):
                    with self.assertRaises(ValueError):
                        workspace.current()
                self.assertEqual(pointer.read_bytes(), pointer_raw)
                self.assertEqual(self.ledger.read_bytes(), b"ledger sentinel")


def _zip_payload(malicious_name):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("repo/pyproject.toml", '[project]\nversion = "0.2.6"\n')
        archive.writestr("repo/readme.txt", "safe member")
        archive.writestr(malicious_name, "must not escape")
    return buffer.getvalue()


class MaliciousZipFuzzTests(unittest.TestCase):
    def test_seeded_malicious_zip_entries_never_extract_partially(self):
        rng = random.Random(ZIP_SEED)
        with tempfile.TemporaryDirectory(prefix="ocu-fuzz-zip-") as folder:
            root = Path(folder)
            for index in range(ZIP_CASES):
                with self.subTest(index=index):
                    case = root / ("case-" + str(index))
                    case.mkdir()
                    kind = rng.randrange(5)
                    if kind == 0:
                        malicious = "../escape-" + str(index) + ".txt"
                    elif kind == 1:
                        malicious = "repo/../../escape-" + str(index) + ".txt"
                    elif kind == 2:
                        malicious = str(case / ("absolute-" + str(index) + ".txt"))
                    elif kind == 3:
                        malicious = "..\\escape-" + str(index) + ".txt"
                    else:
                        malicious = "repo\\..\\..\\escape-" + str(index) + ".txt"
                    payload = _zip_payload(malicious)
                    archive = case / "source.zip"
                    archive.write_bytes(payload)
                    with self.assertRaises(ValueError):
                        update._archive_layout(archive)
                    self.assertEqual(archive.read_bytes(), payload)
                    self.assertEqual([path.name for path in case.iterdir()], ["source.zip"])
                    self.assertFalse((root / ("escape-" + str(index) + ".txt")).exists())


class ReportServerRequestFuzzTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ocu-fuzz-http-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.page = self.root / "report.html"
        self.page.write_text("acceptance report", encoding="utf-8")
        self.items = [
            {"id": "ses_parent", "title": "parent", "location": {"directory": "/test"}},
            {"id": "ses_child", "title": "child", "parentID": "ses_parent"},
        ]

    def _post(self, handle, path, body, extra_headers=None):
        parsed = urlsplit(str(handle))
        headers = {
            "Origin": "http://%s:%d" % (parsed.hostname, parsed.port),
            "X-OCU-Token": parsed.fragment,
            "Content-Type": "application/json",
            "Connection": "close",
        }
        headers.update(extra_headers or {})
        last_error = None
        # Rapid loopback connection churn can produce a transient reset on some
        # platforms. Retry only transport failures; every fuzz request is either
        # read-only or rejected before a mutating callback, so this is safe.
        for _ in range(6):
            connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=3)
            response = None
            try:
                connection.request("POST", path, body=body, headers=headers)
                response = connection.getresponse()
                payload = response.read()
                self.assertEqual(response.getheader("Content-Length"), str(len(payload)))
                return response.status, payload
            except (ConnectionResetError, http.client.RemoteDisconnected) as exc:
                last_error = exc
            finally:
                if response is not None:
                    response.close()
                connection.close()
        raise last_error

    def test_seeded_malformed_request_shapes_return_400_without_side_effects(self):
        settings_calls = []
        refresh_calls = []

        def settings(action, data):
            settings_calls.append((action, data))
            return {"ok": True}

        def refresh():
            refresh_calls.append(True)
            return {"ok": True}

        invalid_cases = [
            ("/settings-get", b"", {}),
            ("/settings-get", b"{", {}),
            ("/settings-get", b"[]", {}),
            ("/settings-get", b"null", {}),
            ("/settings-get", b'"text"', {}),
            ("/settings-get", b"1", {}),
            ("/settings-get", b"\xff", {}),
            ("/settings-get", None, {"Content-Length": "abc"}),
            ("/settings-get", None, {"Content-Length": "-1"}),
            ("/settings-get", b"{", {"Content-Length": "1"}),
            ("/settings-get", None, {"Content-Length": "65537"}),
            ("/refresh-report", b"[]", {}),
            ("/rename", b"{}", {}),
            ("/rename", b'{"id":"ses_parent"}', {}),
            ("/rename", b'{"id":"ses_parent","title":""}', {}),
            ("/rename", b'{"id":"ses_parent","title":1}', {}),
            ("/rename", b'{"id":"ses_parent","title":"' + b"x" * 501 + b'"}', {}),
            ("/preview-batch-delete", b"{}", {}),
            ("/preview-batch-delete", b'{"ids":[]}', {}),
            ("/preview-batch-delete", b'{"ids":"ses_parent"}', {}),
            ("/preview-batch-delete", b'{"ids":[1]}', {}),
            ("/preview-batch-delete", b'{"ids":["missing"]}', {}),
            ("/delete", b'{"id":"ses_parent","affected":[]}', {}),
            ("/unknown", b"{}", {}),
        ]
        rng = random.Random(HTTP_SEED)
        cases = list(invalid_cases)
        while len(cases) < HTTP_CASES:
            cases.append(rng.choice(invalid_cases))

        with patch.object(report_server.sessions, "list_sessions", return_value=self.items), \
                patch.object(report_server.sessions, "active_ids", return_value=set()), \
                patch.object(report_server.sessions, "api") as api:
            handle = report_server.start(self.page, refresh=refresh, settings=settings)
            try:
                for index, (path, body, headers) in enumerate(cases):
                    with self.subTest(index=index, path=path):
                        status, payload = self._post(handle, path, body, headers)
                        self.assertEqual(status, 400, payload)
                        error = json.loads(payload.decode("utf-8"))
                        self.assertIsInstance(error.get("error"), str)
                        self.assertTrue(error["error"])
                self.assertEqual(settings_calls, [])
                self.assertEqual(refresh_calls, [])
                api.assert_not_called()
                self.assertEqual(self.page.read_text(encoding="utf-8"), "acceptance report")

                # The server must still be healthy after all malformed input.
                status, payload = self._post(handle, "/settings-get", b"{}")
                self.assertEqual(status, 200, payload)
                self.assertEqual(json.loads(payload.decode("utf-8")), {"data": {"ok": True}})
                self.assertEqual(settings_calls, [("settings-get", {})])
            finally:
                handle.stop()


if __name__ == "__main__":
    unittest.main()
