from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from feiyu.infrastructure.sqlite.store import SQLiteStore


class JobsStoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "jobs.db"
        self.store = SQLiteStore(self.path)
        self.store.initialize()

    def job(self, job_id, status, created_at, **payload):
        return {
            "job_id": job_id,
            "status": status,
            "created_at": float(created_at),
            **payload,
        }

    def test_save_upserts_and_queries_the_complete_job(self):
        first = self.job("job-a", "queued", 10, prompt="hello", options={"depth": 2})
        self.store.save_job(first)
        updated = self.job("job-a", "completed", 12, result="done")
        self.store.save_job(updated)

        self.assertEqual(self.store.get_job("job-a"), updated)
        self.assertEqual(self.store.list_jobs(), [updated])
        self.assertIsNone(self.store.get_job("missing"))

    def test_jobs_are_newest_first_and_terminal_history_is_pruned(self):
        terminal_statuses = ("completed", "cancelled", "failed", "uncertain")
        for index in range(502):
            status = terminal_statuses[index % len(terminal_statuses)]
            self.store.save_job(self.job(f"finished-{index}", status, index))
        for index in range(3):
            self.store.save_job(self.job(f"active-{index}", "queued", 1000 + index))

        jobs = self.store.list_jobs()
        self.assertEqual(len(jobs), 503)
        self.assertEqual(jobs[0]["job_id"], "active-2")
        self.assertEqual(jobs[-1]["job_id"], "finished-2")
        self.assertIsNone(self.store.get_job("finished-0"))
        self.assertIsNone(self.store.get_job("finished-1"))
        self.assertEqual(self.store.get_job("finished-2")["status"], "failed")
        for index in range(3):
            self.assertEqual(self.store.get_job(f"active-{index}")["status"], "queued")

    def test_initialize_does_not_recover_or_modify_jobs(self):
        job = self.job("job-running", "running", 42, progress={"step": 1})
        self.store.save_job(job)

        self.store.initialize()

        self.assertEqual(self.store.get_job("job-running"), job)


if __name__ == "__main__":
    unittest.main()
