"""Run metadata only. Never serialize the message context or raw tool payloads."""
import asyncio
import logging
import time
from dataclasses import dataclass, field

from .ports import StorePort


@dataclass
class Trace:
    session_key: str
    started_at: float = field(default_factory=time.time)
    start: float = field(default_factory=time.monotonic)
    events: list[dict] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    estimated: bool = False
    previous_tokens: int = 0
    initial_tokens: int = 0
    end: int | None = None

    def elapsed(self):
        return self.end if self.end is not None else int((time.monotonic() - self.start) * 1000)

    def close_event(self, state, outcome):
        if self.events:
            event = self.events[-1]
            event["duration_ms"] = self.elapsed() - event["elapsed_ms"]
            if event["outcome"] == "running":
                event["outcome"] = outcome
            event["tokens"] = state.tokens - self.previous_tokens
        self.previous_tokens = state.tokens

    def begin(self, state, phase, tool=None):
        self.close_event(state, "completed")
        state.phase = phase
        self.events.append(dict(phase=phase, step=state.step, elapsed_ms=self.elapsed(),
                                duration_ms=0, tool=tool, outcome="running", tokens=0))
        self.changed.set()

    def finish(self, state):
        self.end = self.elapsed()
        self.close_event(state, state.status)
        self.changed.set()

    def snapshot(self, state):
        events = [dict(item) for item in self.events]
        if events and self.end is None:
            events[-1]["duration_ms"] = self.elapsed() - events[-1]["elapsed_ms"]
        return dict(run_id=state.run_id, owner=state.owner, session_key=self.session_key,
                    started_at=self.started_at, duration_ms=self.elapsed(), status=state.status,
                    phase=state.phase, step=state.step, calls=state.calls, retries=state.retries,
                    tokens=state.tokens - self.initial_tokens, estimated=self.estimated, events=events)

    async def persist(self, state, store: StorePort):
        # One writer per run keeps updates ordered and coalesces fast transitions.
        while True:
            await self.changed.wait()
            self.changed.clear()
            final = self.end is not None
            try:
                await asyncio.to_thread(store.save_run, self.snapshot(state))
            except Exception:
                logging.getLogger(__name__).exception("Cannot persist run %s", state.run_id)
            if final:
                return


class RunMonitor:
    def __init__(self, runner, store: StorePort):
        self.runner, self.store = runner, store
        self.jobs = None

    async def overview(self):
        rows = await asyncio.to_thread(self.store.recent_runs)
        runs = {row["run_id"]: row for row in rows}
        for state, _ in self.runner.active.values():
            runs[state.run_id] = state.trace.snapshot(state)
        items = sorted(runs.values(), key=lambda r: r["started_at"], reverse=True)
        for row in items:
            row.pop("events", None)
        finished = [r for r in items if r["status"] not in ("running", "pending")]
        return {"runs": items, "stats": {
            "total": len(items), "active": len(items) - len(finished),
            "tokens": sum(r["tokens"] for r in items),
            "avg_duration_ms": round(sum(r["duration_ms"] for r in finished) / max(1, len(finished))),
        }}

    async def detail(self, run_id):
        for state, _ in self.runner.active.values():
            if state.run_id == run_id:
                return state.trace.snapshot(state)
        return await asyncio.to_thread(self.store.get_run, run_id)

    def cancel(self, run_id):
        for key, (state, task) in self.runner.active.items():
            if state.run_id == run_id and not task.done() and not task.cancelling():
                if key.startswith("job:") and self.jobs:
                    return self.jobs.action(key[4:], "cancel")
                return task.cancel()
        return False
