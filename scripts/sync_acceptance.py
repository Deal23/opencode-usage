#!/usr/bin/env python3
"""Run the two-workspace sync acceptance scenario without real user data.

The harness simulates two machines with separate identity files, workspaces,
source databases, and ledgers.  Only the exchange directory is shared.  Report
rendering, reference-price calculation, and backup retention are stubbed so the
acceptance run stays fast and deterministic; collection, validation, import,
receipt tracking, publication, and identity checks use the production code.
"""

import argparse
from contextlib import closing, redirect_stdout
import gzip
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from opencode_usage import __version__, automation, core, interaction  # noqa: E402


SCENARIOS = (
    "a_to_b_to_a",
    "duplicate_idempotent",
    "source_isolation",
    "metadata_completion",
    "missing_local_db_recovery",
    "corrupt_snapshot_retention",
    "identity_mismatch_blocking",
)


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _row(message_id, session_id, created_ms):
    return dict(
        message_id=message_id,
        session_id=session_id,
        created_ms=created_ms,
        provider="acceptance",
        model="model",
        input=100,
        output=20,
        reasoning=0,
        cache_read=10,
        cache_write=0,
        cost=0.01,
    )


def _make_source(path, row, title, project):
    payload = {
        "role": "assistant",
        "providerID": row["provider"],
        "modelID": row["model"],
        "tokens": {
            "input": row["input"],
            "output": row["output"],
            "reasoning": row["reasoning"],
            "cache": {"read": row["cache_read"], "write": row["cache_write"]},
        },
        "cost": row["cost"],
        "time": {"created": row["created_ms"]},
    }
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE message("
            "id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)"
        )
        db.execute(
            "INSERT INTO message(id,session_id,time_created,data) VALUES (?,?,?,?)",
            (row["message_id"], row["session_id"], row["created_ms"], json.dumps(payload)),
        )
        # The legacy session table is enough for metadata refresh.  Avoiding
        # session_v2 also keeps current-session UI work out of this harness.
        db.execute(
            "CREATE TABLE session("
            "id TEXT PRIMARY KEY, title TEXT, directory TEXT, "
            "time_created INTEGER, time_updated INTEGER)"
        )
        db.execute(
            "INSERT INTO session(id,title,directory,time_created,time_updated) "
            "VALUES (?,?,?,?,?)",
            (row["session_id"], title, project, row["created_ms"], row["created_ms"] + 1),
        )


class _Machine:
    def __init__(self, root, label, device, row, title, project, exchange):
        self.label = label
        self.device = device
        self.home = root / ("workspace-" + label)
        self.user_home = root / ("machine-" + label)
        self.ledger = self.home / "ledger.db"
        self.source = self.home / "source.db"
        self.config_path = self.home / "menu-config.json"
        self.home.mkdir(parents=True)
        self.user_home.mkdir(parents=True)
        _make_source(self.source, row, title, project)
        config = {
            "device": device,
            "device_name": "Acceptance " + label.upper(),
            "db": str(self.source),
            "exchange": str(exchange),
            "sync_metadata": True,
            "relay_history": False,
            "check_updates": False,
        }
        core.atomic_json(self.config_path, config)
        with patch.object(Path, "home", return_value=self.user_home):
            actual = interaction.identity(config, self.home, lambda _: True)
        _require(actual == device, "identity initialization returned the wrong device")

    def config(self):
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def refresh(self):
        config = self.config()
        output = io.StringIO()
        with patch.object(Path, "home", return_value=self.user_home), \
                patch.object(core, "DEFAULT_LEDGER", self.ledger), \
                patch("opencode_usage.safety.backup", return_value=None), \
                patch("opencode_usage.reference_costs.refresh", return_value=None), \
                patch("opencode_usage.actions.show_report", return_value={"ok": True}), \
                redirect_stdout(output):
            result = automation.refresh(
                config, self.device, self.home, open_report=False
            )
        # Return a detached, JSON-only value while retaining useful diagnostics
        # in the acceptance report if a stage fails.
        return json.loads(json.dumps(result)), output.getvalue()

    def refresh_ok(self, **settings):
        if settings:
            core.atomic_json(self.config_path, dict(self.config(), **settings))
        result, output = self.refresh()
        _require(result["ok"], self.label + " refresh failed: " + output)
        return result


def _usage_rows(ledger):
    with closing(core.readonly(ledger)) as db:
        return [dict(zip(core.FIELDS, values)) for values in db.execute(
            "SELECT " + ",".join(core.FIELDS) + " FROM usage ORDER BY message_id"
        )]


def _sources(ledger):
    with closing(core.readonly(ledger)) as db:
        return [
            {"message_id": mid, "device_id": device, "device_name": name}
            for mid, device, name in db.execute(
                "SELECT message_id,device_id,device_name FROM message_sources "
                "ORDER BY message_id,device_id"
            )
        ]


def _metadata(ledger):
    with closing(core.readonly(ledger)) as db:
        return [
            {"session_id": sid, "title": title, "project": project, "time_updated": updated}
            for sid, title, project, updated in db.execute(
                "SELECT session_id,title,project,time_updated FROM session_meta "
                "ORDER BY session_id"
            )
        ]


def _fingerprint(ledger):
    return {
        "usage": _usage_rows(ledger),
        "sources": _sources(ledger),
        "metadata": _metadata(ledger),
    }


def _published(path, result):
    compressed = path.suffix == ".gz"
    alternate = path.with_suffix("") if compressed else path.with_suffix(".json.gz")
    _require(not alternate.exists(), "unexpected second publication: " + alternate.name)
    info = result["published"]
    _require(info["format"] == ("gzip" if compressed else "json") and info["bytes"] == path.stat().st_size,
             "reported format/byte count does not match " + path.name)
    opener = gzip.open if compressed else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def _expect_blocked(call, ledger, label):
    before = _fingerprint(ledger)
    try:
        call()
    except ValueError as exc:
        message = str(exc)
    else:
        raise AssertionError(label + " was not blocked")
    _require(_fingerprint(ledger) == before, label + " changed the ledger")
    return message


def run_acceptance():
    """Execute all acceptance phases and return a deterministic JSON report."""
    with tempfile.TemporaryDirectory(prefix="ocu-sync-acceptance-") as folder:
        root = Path(folder)
        exchange = root / "exchange"
        row_a = _row("acceptance-message-a", "acceptance-session-a", 1760000000000)
        row_b = _row("acceptance-message-b", "acceptance-session-b", 1760000001000)
        machine_a = _Machine(
            root, "a", "acceptance-device-a", row_a,
            "Alpha title", "/alpha/project", exchange,
        )
        machine_b = _Machine(
            root, "b", "acceptance-device-b", row_b,
            "Beta title", "/beta/project", exchange,
        )

        a_json = exchange / (machine_a.device + ".snapshot.json")
        a_gzip = a_json.with_suffix(".json.gz")
        b_json = exchange / (machine_b.device + ".snapshot.json")

        # A opts into gzip; B sends plain JSON in the same roundtrip.
        first_a = machine_a.refresh_ok(compress_snapshots=True)
        _require(first_a["records"] == 1, "A initial ledger should contain one row")
        _require(first_a["imported"]["added"] == 0, "A initial import count is wrong")
        _require(_published(a_gzip, first_a)["records"] == [row_a], "A did not publish its initial usage as gzip")

        first_b = machine_b.refresh_ok()
        _require(first_b["imported"]["added"] == 1, "B did not import A exactly once")
        _require(first_b["records"] == 2, "B ledger should contain A and B rows")

        returned_a = machine_a.refresh_ok()
        _require(returned_a["imported"]["added"] == 1, "A did not import B exactly once")
        _require(returned_a["records"] == 2, "A ledger should contain A and B rows")

        for machine in (machine_a, machine_b):
            _require(
                _usage_rows(machine.ledger) == [row_a, row_b],
                machine.label + " ledger does not contain the exchanged usage",
            )
            _require(
                {source["device_id"] for source in _sources(machine.ledger)}
                == {machine_a.device, machine_b.device},
                machine.label + " ledger lost cross-device provenance",
            )

        # Default publication is local-source-only even though each ledger is
        # now a complete two-device view.
        published_a = _published(a_gzip, returned_a)
        published_b = _published(b_json, first_b)
        _require(
            [row["message_id"] for row in published_a["records"]] == ["acceptance-message-a"],
            "A publication leaked B-only history",
        )
        _require(
            [row["message_id"] for row in published_b["records"]] == ["acceptance-message-b"],
            "B publication leaked A-only history",
        )
        _require(set(published_a["sources"]) == {"acceptance-message-a"}, "A sources are not isolated")
        _require(set(published_b["sources"]) == {"acceptance-message-b"}, "B sources are not isolated")

        # Both ledgers must have complete metadata for both exchanged sessions.
        expected_metadata = [
            {
                "session_id": "acceptance-session-a",
                "title": "Alpha title",
                "project": "/alpha/project",
                "time_updated": 1760000000001,
            },
            {
                "session_id": "acceptance-session-b",
                "title": "Beta title",
                "project": "/beta/project",
                "time_updated": 1760000001001,
            },
        ]
        for machine in (machine_a, machine_b):
            _require(_metadata(machine.ledger) == expected_metadata, machine.label + " metadata is incomplete")

        # Repeat A -> B -> A with real changes to the two original messages.
        updated_rows = [dict(row, input=row["input"] + 1) for row in (row_a, row_b)]
        expected_ledger = dict(usage=updated_rows, sources=_sources(machine_a.ledger), metadata=expected_metadata)
        for machine, row in zip((machine_a, machine_b), updated_rows):
            with closing(sqlite3.connect(machine.source)) as db, db:
                db.execute("UPDATE message SET data=json_set(data, '$.tokens.input', ?) WHERE id=?",
                           (row["input"], row["message_id"]))
        machine_a.refresh_ok()
        repeat_b = machine_b.refresh_ok()
        _require(_published(b_json, repeat_b)["records"] == [updated_rows[1]], "B did not publish its updated usage")

        # Withhold only B's snapshot for one refresh, leaving its heartbeat in the exchange.
        pending = b_json.rename(root / b_json.name)
        delayed_a = machine_a.refresh_ok()
        _require(delayed_a["imported"]["updated"] == 0 and _usage_rows(machine_a.ledger) == [updated_rows[0], row_b],
                 "A did not retain its local change and last delivered B usage during the delay")
        pending.rename(b_json)
        repeat_return_a = machine_a.refresh_ok()
        for result in (repeat_b, repeat_return_a):
            _require((result["imported"]["added"], result["imported"]["updated"]) == (0, 1),
                     "repeat roundtrip did not merge exactly one peer update")

        # Switching A back to JSON must not replay the gzip payload a second time on B.
        gzip_hash = core.content_hash(_published(a_gzip, repeat_return_a))
        duplicate_a = machine_a.refresh_ok(compress_snapshots=False)
        _require(core.content_hash(_published(a_json, duplicate_a)) == gzip_hash, "format switch changed A's payload")
        duplicate_b = machine_b.refresh_ok()
        for machine, result in ((machine_a, duplicate_a), (machine_b, duplicate_b)):
            _require(result["imported"]["added"] == 0, "duplicate sync added rows")
            _require(result["imported"]["updated"] == 0, "duplicate sync updated rows")
            _require(result["imported"]["metadata_updated"] == 0, "duplicate sync changed metadata")
            _require(result["imported"]["skipped"] == 1, "duplicate peer snapshot was not skipped exactly once")
            _require(result["records"] == len(updated_rows) and _fingerprint(machine.ledger) == expected_ledger,
                     machine.label + " ledger failed to converge")

        # A malformed exchange item remains byte-for-byte intact and cannot
        # partially change the ledger.
        corrupt = exchange / "00-corrupt.snapshot.json"
        corrupt_bytes = b'{"format":"ocusage-snapshot","records":['
        corrupt.write_bytes(corrupt_bytes)
        before_corrupt = _fingerprint(machine_a.ledger)
        corrupt_result, corrupt_output = machine_a.refresh()
        _require(not corrupt_result["ok"], "corrupt snapshot refresh unexpectedly succeeded")
        _require(corrupt_result["imported"]["failed"] == 1, "corrupt snapshot failure was not counted")
        _require(corrupt.read_bytes() == corrupt_bytes, "corrupt snapshot was consumed or rewritten")
        _require(_fingerprint(machine_a.ledger) == before_corrupt, "corrupt snapshot partially wrote the ledger")
        _require("00-corrupt.snapshot.json" in corrupt_output, "corrupt snapshot diagnostic is missing")
        corrupt.unlink()

        # Losing the local OpenCode source DB must not destroy saved history or
        # prevent publication of the already-collected local-source snapshot.
        machine_b.source.unlink()
        before_missing = _fingerprint(machine_b.ledger)
        missing_result, missing_output = machine_b.refresh()
        _require(not missing_result["ok"], "missing source DB refresh unexpectedly succeeded")
        _require(missing_result["records"] == 2, "missing source DB lost saved history")
        _require(any(error.startswith("collect:") for error in missing_result["errors"]), "missing source DB error is absent")
        _require(_fingerprint(machine_b.ledger) == before_missing, "missing source DB changed saved history")
        missing_publication = _published(b_json, missing_result)
        _require(
            [row["message_id"] for row in missing_publication["records"]]
            == ["acceptance-message-b"],
            "missing source DB prevented local history publication",
        )
        _require("采集未完成" in missing_output, "missing source DB warning is absent")

        # A copied/mismatched owner and a mismatched configured identity are
        # both blocked before any owner/config/ledger write.
        owner = machine_b.home / "workspace-owner.json"
        original_owner = owner.read_bytes()
        original_config = machine_b.config_path.read_bytes()
        owner.write_text('{"id":"acceptance-device-a"}', encoding="utf-8")
        mismatched_owner_bytes = owner.read_bytes()
        with patch.object(Path, "home", return_value=machine_b.user_home):
            owner_error = _expect_blocked(
                lambda: interaction.identity(machine_b.config(), machine_b.home, lambda _: True),
                machine_b.ledger, "mismatched workspace owner",
            )
        _require(owner.read_bytes() == mismatched_owner_bytes, "mismatched owner file was rewritten")
        _require(machine_b.config_path.read_bytes() == original_config, "identity mismatch changed config")

        owner.unlink()
        bad_config = dict(machine_b.config(), device="acceptance-device-a")
        with patch.object(Path, "home", return_value=machine_b.user_home):
            configured_error = _expect_blocked(
                lambda: interaction.identity(bad_config, machine_b.home, lambda _: True),
                machine_b.ledger, "mismatched configured identity",
            )
        _require(not owner.exists(), "blocked identity mismatch created an owner file")
        _require(machine_b.config_path.read_bytes() == original_config, "configured mismatch changed config")
        owner.write_bytes(original_owner)

        return {
            "version": __version__,
            "ok": True,
            "scenarios": {
                "a_to_b_to_a": {
                    "a_initial_records": first_a["records"],
                    "b_imported_added": first_b["imported"]["added"],
                    "a_return_imported_added": returned_a["imported"]["added"],
                    "final_records_each": duplicate_a["records"],
                    "repeat": {
                        "a_format": repeat_return_a["published"]["format"],
                        "b_format": repeat_b["published"]["format"],
                        "b_updated": repeat_b["imported"]["updated"],
                        "a_while_delayed_updated": delayed_a["imported"]["updated"],
                        "a_return_updated": repeat_return_a["imported"]["updated"],
                        "a_format_after_switch": duplicate_a["published"]["format"],
                    },
                },
                "duplicate_idempotent": {
                    "a_skipped": duplicate_a["imported"]["skipped"],
                    "b_skipped": duplicate_b["imported"]["skipped"],
                    "added": duplicate_a["imported"]["added"] + duplicate_b["imported"]["added"],
                    "updated": duplicate_a["imported"]["updated"] + duplicate_b["imported"]["updated"],
                },
                "source_isolation": {
                    "a_published": [row["message_id"] for row in published_a["records"]],
                    "b_published": [row["message_id"] for row in published_b["records"]],
                    "ledger_sources_each": len({source["device_id"] for source in _sources(machine_a.ledger)}),
                },
                "metadata_completion": {
                    "sessions_each": len(_metadata(machine_a.ledger)),
                    "titles": [item["title"] for item in _metadata(machine_a.ledger)],
                },
                "missing_local_db_recovery": {
                    "records": missing_result["records"],
                    "published_records": len(missing_publication["records"]),
                    "collection_error": True,
                },
                "corrupt_snapshot_retention": {
                    "failed": corrupt_result["imported"]["failed"],
                    "retained": True,
                    "ledger_unchanged": True,
                },
                "identity_mismatch_blocking": {
                    "owner_error": owner_error,
                    "configured_error": configured_error,
                    "ledger_unchanged": True,
                },
            },
        }


def main(argv=None):
    # JSON diagnostics contain Chinese text; do not depend on the console code page.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=f"Run the OCU {__version__} sync acceptance harness")
    parser.add_argument("--json", action="store_true", help="print the machine-readable report")
    args = parser.parse_args(argv)
    try:
        report = run_acceptance()
    except Exception as exc:  # CLI boundary: return a controlled non-zero result.
        if args.json:
            print(json.dumps({"version": __version__, "ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"{__version__} sync acceptance: FAIL: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    else:
        print(f"{__version__} sync acceptance: PASS")
        for name in SCENARIOS:
            print("- " + name + ": " + json.dumps(report["scenarios"][name], ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
