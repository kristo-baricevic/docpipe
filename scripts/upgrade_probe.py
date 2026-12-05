"""Run seed with historical docpipe, resume with the candidate, in the same sandbox."""
import json
import sqlite3
import sys
from importlib.metadata import version
from pathlib import Path

from docpipe import Limits, parse, plan
from docpipe.jobs import Claim, LeaseLost, SQLiteJobs, Worker


def snapshot():
    with sqlite3.connect("queue.sqlite") as db:
        return {
            "version": db.execute("PRAGMA user_version").fetchone()[0],
            "runs": db.execute("SELECT * FROM runs ORDER BY id").fetchall(),
            "jobs": db.execute("SELECT * FROM jobs ORDER BY run_id,ordinal").fetchall(),
        }


def seed():
    assert version("docpipe-core") == "0.2.0"
    store = SQLiteJobs("queue.sqlite", clock=lambda: 100)
    manifest = plan(parse(b"ABCDE", media_type="text/plain"), Limits(1, 1))
    run = store.submit(manifest, processor="index/v1", retry_delay=10)
    done = store.claim(run)
    store.complete(done, {"old_result": "A"})
    leased = store.claim(run, lease_seconds=20)
    delayed = store.claim(run)
    store.fail(delayed, "try later")
    ambiguous = store.claim(run, lease_seconds=1)
    store.begin_effect(ambiguous)
    # E has never been claimed. B's lease remains live across the migration.
    assert snapshot()["version"] == 1
    Path("checkpoint.json").write_text(json.dumps({
        "run": run, "plan_id": manifest.to_dict()["plan_id"], "leased": vars(leased),
        "work_keys": {c.chunk_id: c.work_key for c in (leased, delayed)},
    }))


def resume():
    assert version("docpipe-core") != "0.2.0"
    checkpoint = json.loads(Path("checkpoint.json").read_text())
    run = checkpoint["run"]
    before = snapshot()
    assert before.pop("version") == 1
    now = 102
    store = SQLiteJobs("queue.sqlite", clock=lambda: now)
    after = snapshot()
    assert after.pop("version") == 2 and before == after
    assert store.inputs(run)[2]["plan_id"] == checkpoint["plan_id"]
    calls = []

    def handle(chunk, job):
        text = chunk.owned.read(job.text)
        calls.append(text)
        if text in "BC":
            assert job.work_key == checkpoint["work_keys"][chunk.id]
            assert job.claim.attempt == 2
        return text

    worker = Worker(store, {"index/v1": handle})
    first = worker.drain(run)
    assert calls == ["E"]
    assert first == {"pending": 1, "processing": 1, "succeeded": 2, "failed": 0,
                     "reconcile": 1, "unresolved_spans": 0}
    now = 110
    worker.drain(run)
    assert calls == ["E", "C"]
    now = 120
    worker.drain(run)
    assert calls == ["E", "C", "B"]
    try:
        store.complete(Claim(**checkpoint["leased"]), "late old worker")
    except LeaseLost:
        pass
    else:
        raise AssertionError("expired historical delivery could overwrite its replacement")
    rows = SQLiteJobs("queue.sqlite").records(run)
    assert [r["result"] for r in rows] == [{"old_result": "A"}, "B", "C", None, "E"]
    assert [r["attempts"] for r in rows] == [1, 2, 2, 1, 1]
    assert rows[3]["status"] == "reconcile"
    print("SQLite v1 -> v2 preserved all rows; handler calls E, C, B; A reused; D fenced.")


if __name__ == "__main__":
    {"seed": seed, "resume": resume}[sys.argv[1]]()
