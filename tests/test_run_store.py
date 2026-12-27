from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from feiyu.infrastructure.sqlite.store import SQLiteStore


def snapshot(run_id, status, started_at):
    return {
        "run_id": run_id,
        "owner": "owner",
        "session_key": "session",
        "status": status,
        "phase": "model",
        "step": 2,
        "calls": 1,
        "retries": 0,
        "tokens": 20,
        "estimated": False,
        "started_at": started_at,
        "duration_ms": 30,
        "events": [{"kind": "started", "value": "你好"}],
    }


class RunStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "runs.db"
        self.store = SQLiteStore(self.path)
        self.store.initialize()

    def test_save_upserts_and_queries_complete_snapshot(self):
        first = snapshot("run-a", "running", 10)
        self.store.save_run(first)
        updated = {**first, "status": "completed", "step": 3,
                   "events": first["events"] + [{"kind": "done"}]}
        self.store.save_run(updated)

        self.assertEqual(self.store.get_run("run-a"), updated)
        self.assertEqual(self.store.recent_runs(), [updated])
        self.assertIsNone(self.store.get_run("missing"))

    def test_recent_runs_are_newest_first_and_limited_to_500(self):
        for index in range(502):
            self.store.save_run(snapshot(f"finished-{index}", "completed", index))

        recent = self.store.recent_runs()
        self.assertEqual(len(recent), 500)
        self.assertEqual(recent[0]["run_id"], "finished-501")
        self.assertEqual(recent[-1]["run_id"], "finished-2")
        self.assertIsNone(self.store.get_run("finished-0"))
        self.assertIsNone(self.store.get_run("finished-1"))
        self.assertEqual(self.store.get_run("finished-2")["status"], "completed")

    def test_all_active_runs_are_retained_and_interrupted_on_initialize(self):
        active = [snapshot(f"active-{i}", status, 1000 + i)
                  for i, status in enumerate(("pending", "running", "running"))]
        for run in active:
            run["events"] = [{"phase": "model", "elapsed_ms": 10,
                              "duration_ms": 0, "outcome": "running"}]
            self.store.save_run(run)
        for index in range(501):
            self.store.save_run(snapshot(f"finished-{index}", "completed", 100 + index))

        for run in active:
            stored = self.store.get_run(run["run_id"])
            self.assertIsNotNone(stored)
            self.assertEqual(stored["status"], run["status"])

        self.store.initialize()
        for run in active:
            stored = self.store.get_run(run["run_id"])
            self.assertEqual(stored["status"], "interrupted")
            self.assertEqual(stored["events"][0]["outcome"], "interrupted")
            self.assertEqual(stored["events"][0]["duration_ms"], 20)
        self.assertEqual(self.store.get_run("finished-500")["status"], "completed")
        self.assertIsNone(self.store.get_run("finished-0"))


if __name__ == "__main__":
    unittest.main()
