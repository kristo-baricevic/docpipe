from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest

from docpipe import Limits, parse, plan
from docpipe.jobs import LeaseLost, SQLiteJobs, Worker


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "jobs.sqlite"
        self.now = 100
        self.q = SQLiteJobs(self.path, clock=lambda: self.now)
        self.m = plan(parse(b"AAAABBBB", media_type="text/plain"), Limits(4, 4))

    def test_concurrent_submit_and_claim(self):
        barrier = threading.Barrier(6)
        def submit(_):
            barrier.wait()
            return self.q.submit(self.m, processor="index/v1")
        with ThreadPoolExecutor(6) as pool:
            runs = list(pool.map(submit, range(6)))
            self.assertEqual(len(set(runs)), 1)
            claims = list(pool.map(lambda _: self.q.claim(runs[0]), range(6)))
        self.assertEqual(sorted(c.ordinal for c in claims if c), [0, 1])
        self.assertEqual(len(self.q.records(runs[0])), 2)
        with self.assertRaises(ValueError):
            self.q.submit(self.m, processor="index/v1", max_attempts=5)

    def test_partial_submission_rolls_back(self):
        # Force a uniqueness failure after the run and first chunk are inserted.
        bad = replace(self.m, chunks=(self.m.chunks[0], self.m.chunks[0]))
        with self.assertRaises(sqlite3.IntegrityError):
            self.q.submit(bad, processor="p")
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0], 0)
        run = self.q.submit(self.m, processor="p")
        self.assertEqual(self.q.status(run)["pending"], 2)

    def test_invalid_outputs_stop_after_retry_limit(self):
        run = self.q.submit(self.m, processor="p", retry_delay=0, max_attempts=2)
        summary = Worker(self.q, {"p": lambda c, j: float("nan")}).drain(run)
        self.assertEqual(summary["failed"], 2)
        for row in self.q.records(run):
            self.assertEqual(row["attempts"], 2)
            self.assertIn("Invalid handler result", row["error"])

    def test_scope_processor_and_config_separate_work(self):
        other = SQLiteJobs(self.path, namespace="other")
        ids = [q.submit(self.m, processor=p, config=c) for q, p, c in [
            (self.q, "p/1", {}), (self.q, "p/2", {}), (self.q, "p/1", {"size": 1}),
            (other, "p/1", {})]]
        self.assertEqual(len(set(ids)), 4)
        with self.assertRaises(KeyError):
            other.claim(ids[0])

    def test_renew_fence_and_retry_exhaustion(self):
        run = self.q.submit(self.m, processor="p", max_attempts=2)
        a = self.q.claim(run, lease_seconds=10)
        self.now += 8
        self.q.renew(a, 10)
        self.now += 3
        b = self.q.claim(run)
        self.assertEqual(b.ordinal, 1)
        self.q.complete(b, "second")
        self.assertIsNone(self.q.claim(run))
        self.now += 7
        with self.assertRaises(LeaseLost):
            self.q.complete(a, "expired even before takeover")
        replacement = self.q.claim(run, lease_seconds=1)
        self.assertEqual(a.work_key, replacement.work_key)
        for callback in (lambda: self.q.complete(a, "late"), lambda: self.q.renew(a, 100),
                         lambda: self.q.fail(a, "old"), lambda: self.q.begin_effect(a)):
            with self.assertRaises(LeaseLost):
                callback()
        self.now += 1
        self.assertIsNone(self.q.claim(run))
        rows = self.q.records(run)
        self.assertEqual((rows[0]["status"], rows[0]["attempts"]), ("failed", 2))
        self.assertEqual(rows[1]["result"], "second")

    def test_effect_fenced_after_crash_or_handler_error(self):
        run = self.q.submit(self.m, processor="p")
        a = self.q.claim(run, lease_seconds=1)
        self.q.begin_effect(a)
        b = self.q.claim(run)
        self.q.begin_effect(b)
        self.q.fail(b, "timeout after send")
        self.now += 1
        self.assertIsNone(self.q.claim(run))
        self.assertEqual(self.q.status(run)["reconcile"], 2)
        self.q.reconcile_result(run, a.chunk_id, {"receipt": 12})
        with self.assertRaises(ValueError):
            self.q.reconcile_result(run, a.chunk_id, {"receipt": 30})
        self.assertEqual(self.q.records(run)[0]["result"], {"receipt": 12})

    def test_retry_time_and_ordered_results(self):
        run = self.q.submit(self.m, processor="p", retry_delay=4)
        def handler(chunk, job):
            if job.claim.ordinal == 0 and job.claim.attempt == 1:
                raise ValueError("temporary")
            return chunk.owned.read(job.text)
        worker = Worker(self.q, {"p": handler})
        self.assertEqual(worker.drain(run)["pending"], 1)
        self.now += 3
        self.assertIsNone(self.q.claim(run))
        self.now += 1
        self.assertEqual(worker.drain(run)["succeeded"], 2)
        rows = self.q.records(run)
        self.assertEqual([(r["result"], r["attempts"]) for r in rows], [("AAAA", 2), ("BBBB", 1)])
        worker.drain(self.q.submit(self.m, processor="p", retry_delay=4))
        self.assertEqual(rows, self.q.records(run))

    def test_planning_gaps_survive_restart(self):
        m = plan(parse("a😀".encode(), media_type="text/plain"), Limits(1, 1))
        run = self.q.submit(m, processor="p")
        reopened = SQLiteJobs(self.path)
        summary = Worker(reopened, {"p": lambda c, j: c.owned.read(j.text)}).drain(run)
        self.assertEqual((summary["succeeded"], summary["unresolved_spans"]), (1, 1))
        self.assertEqual(reopened.inputs(run)[2], m.to_dict())

    def test_foreign_v1_database_is_never_migrated(self):
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA user_version=1")
            db.execute("PRAGMA application_id=7")
            db.execute("DROP INDEX expiring_leases")
        with self.assertRaisesRegex(ValueError, "expected a docpipe"):
            SQLiteJobs(self.path)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertFalse(db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='expiring_leases'").fetchone())

    def test_reject_future_schema(self):
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA user_version=3")
        with self.assertRaisesRegex(ValueError, "unsupported"):
            SQLiteJobs(self.path)

    def test_real_worker_crash(self):
        demo = Path(__file__).resolve().parents[1] / "examples/recover.py"
        result = subprocess.run([sys.executable, str(demo)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("handler calls: 5", result.stdout)
