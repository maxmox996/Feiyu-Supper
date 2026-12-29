from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
import json
import sqlite3

from ...application.ports import StorePort
from ...core.pet import PetState
from ...core.settings import Settings


class PluginStorage:
    def __init__(self, store, key):
        self.store = store
        self.key = key

    def get(self, name, default=None):
        return self.store.plugin_get(self.key, "data:" + name, default)

    def set(self, name, value):
        self.store.plugin_set(self.key, "data:" + name, value)


class SQLiteStore(StorePort):
    def plugin_storage(self, key):
        return PluginStorage(self, key)

    def plugin_get(self, key, name, default=None):
        with self.connect() as db:
            row = db.execute("SELECT value FROM plugin_data WHERE plugin=? AND name=?",
                             (key, name)).fetchone()
            return json.loads(row[0]) if row else default

    def plugin_set(self, key, name, value):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO plugin_data VALUES (?, ?, ?)",
                       (key, name, json.dumps(value)))

    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS plugin_data (
                    plugin TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL,
                    PRIMARY KEY(plugin, name)
                );
                CREATE TABLE IF NOT EXISTS settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY,
                    session_key TEXT NOT NULL,
                    question TEXT NOT NULL,
                    reply TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS turns_by_session ON turns (session_key, id);
                CREATE TABLE IF NOT EXISTS pet_states (
                    session_key TEXT NOT NULL,
                    sender_id TEXT NOT NULL,
                    mood INTEGER NOT NULL CHECK (mood BETWEEN 0 AND 100),
                    affinity INTEGER NOT NULL CHECK (affinity BETWEEN 0 AND 10),
                    PRIMARY KEY (session_key, sender_id)
                );
                CREATE TABLE IF NOT EXISTS activity (
                    id INTEGER PRIMARY KEY,
                    at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    level TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    snapshot_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS runs_by_started_at ON runs (started_at DESC);
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    job_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS jobs_by_created_at ON jobs (created_at DESC);
            """)
            rows = db.execute(
                "SELECT run_id, snapshot_json FROM runs WHERE status IN ('pending', 'running')"
            ).fetchall()
            for row in rows:
                snapshot = json.loads(row["snapshot_json"])
                snapshot["status"] = "interrupted"
                for event in snapshot.get("events", []):
                    if event.get("outcome") == "running":
                        event["outcome"] = "interrupted"
                        event["duration_ms"] = max(
                            0, snapshot.get("duration_ms", 0) - event.get("elapsed_ms", 0)
                        )
                db.execute(
                    "UPDATE runs SET status = 'interrupted', snapshot_json = ? WHERE run_id = ?",
                    (json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")), row["run_id"]),
                )
            self._prune_runs(db)

    def save_run(self, snapshot: dict):
        serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
        with self.connect() as db:
            db.execute(
                """INSERT INTO runs (run_id, status, started_at, snapshot_json)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (run_id) DO UPDATE SET
                       status = excluded.status,
                       started_at = excluded.started_at,
                       snapshot_json = excluded.snapshot_json""",
                (snapshot["run_id"], snapshot["status"], snapshot["started_at"], serialized),
            )
            self._prune_runs(db)

    def recent_runs(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT snapshot_json FROM runs ORDER BY started_at DESC, rowid DESC LIMIT 500"
            ).fetchall()
        return [json.loads(row["snapshot_json"]) for row in rows]

    def get_run(self, run_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT snapshot_json FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return json.loads(row["snapshot_json"]) if row else None

    @staticmethod
    def _prune_runs(db):
        db.execute(
            """DELETE FROM runs
               WHERE status NOT IN ('pending', 'running')
                 AND run_id IN (
                     SELECT run_id FROM runs
                     WHERE status NOT IN ('pending', 'running')
                     ORDER BY started_at DESC, rowid DESC
                     LIMIT -1 OFFSET 500
                 )"""
        )

    def save_job(self, job: dict):
        stored_job = {**job, "created_at": float(job["created_at"])}
        serialized = json.dumps(stored_job, ensure_ascii=False, separators=(",", ":"))
        with self.connect() as db:
            db.execute(
                """INSERT INTO jobs (job_id, status, created_at, job_json)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT (job_id) DO UPDATE SET
                       status = excluded.status,
                       created_at = excluded.created_at,
                       job_json = excluded.job_json""",
                (stored_job["job_id"], stored_job["status"], stored_job["created_at"], serialized),
            )
            self._prune_jobs(db)

    def get_job(self, job_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT job_json FROM jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
        return json.loads(row["job_json"]) if row else None

    def list_jobs(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT job_json FROM jobs ORDER BY created_at DESC, rowid DESC"
            ).fetchall()
        return [json.loads(row["job_json"]) for row in rows]

    @staticmethod
    def _prune_jobs(db):
        db.execute(
            """DELETE FROM jobs
               WHERE status IN ('completed', 'cancelled', 'failed', 'uncertain')
                 AND job_id IN (
                     SELECT job_id FROM jobs
                     WHERE status IN ('completed', 'cancelled', 'failed', 'uncertain')
                     ORDER BY created_at DESC, rowid DESC
                     LIMIT -1 OFFSET 500
                 )"""
        )

    def load_settings(self) -> Settings:
        with self.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE id = 1").fetchone()
        return Settings.model_validate_json(row["value"]) if row else Settings()

    def save_settings(self, settings: Settings):
        with self.connect() as db:
            db.execute(
                """INSERT INTO settings VALUES (1, ?)
                   ON CONFLICT (id) DO UPDATE SET value = excluded.value""",
                (settings.model_dump_json(),),
            )

    def history(self, session_key: str, limit: int) -> list[dict[str, str]]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT question, reply FROM turns WHERE session_key = ?
                   ORDER BY id DESC LIMIT ?""",
                (session_key, limit),
            ).fetchall()
        messages = []
        for row in reversed(rows):
            messages.extend((
                {"role": "user", "content": row["question"]},
                {"role": "assistant", "content": row["reply"]},
            ))
        return messages

    def pet_state(self, session_key: str, sender_id: str) -> PetState:
        with self.connect() as db:
            row = db.execute(
                "SELECT mood, affinity FROM pet_states WHERE session_key = ? AND sender_id = ?",
                (session_key, sender_id),
            ).fetchone()
        return PetState(**row) if row else PetState()

    def remember(
        self, session_key: str, question: str, reply: str, limit: int,
        *, pet: tuple[str, PetState] | None = None,
    ):
        with self.connect() as db:
            db.execute(
                "INSERT INTO turns (session_key, question, reply) VALUES (?, ?, ?)",
                (session_key, question, reply),
            )
            db.execute(
                """DELETE FROM turns WHERE session_key = ? AND id IN (
                       SELECT id FROM turns WHERE session_key = ?
                       ORDER BY id DESC LIMIT -1 OFFSET ?
                   )""",
                (session_key, session_key, limit),
            )

            if pet is not None:
                sender_id, state = pet
                db.execute(
                    """INSERT INTO pet_states (session_key, sender_id, mood, affinity)
                       VALUES (?, ?, ?, ?) ON CONFLICT (session_key, sender_id)
                       DO UPDATE SET mood = excluded.mood, affinity = excluded.affinity""",
                    (session_key, sender_id, state.mood, state.affinity),
                )

    def reset(self, session_key: str):
        with self.connect() as db:
            db.execute("DELETE FROM turns WHERE session_key = ?", (session_key,))
            db.execute("DELETE FROM pet_states WHERE session_key = ?", (session_key,))

    def log(self, source: str, level: str, detail: str):
        at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.connect() as db:
            db.execute(
                "INSERT INTO activity (at, source, level, detail) VALUES (?, ?, ?, ?)",
                (at, source, level, detail),
            )
            db.execute(
                """DELETE FROM activity WHERE id <
                   (SELECT id FROM activity ORDER BY id DESC LIMIT 1 OFFSET 299)"""
            )

    def activity(self) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 40").fetchall()
        return [dict(row) for row in rows]
