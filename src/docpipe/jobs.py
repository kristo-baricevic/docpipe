"""Single-host durable queue. Every ownership check and write shares a transaction."""
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .model import Chunk, Manifest, Span, fingerprint


def _json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _duration(seconds, *, allow_zero=False):
    if not math.isfinite(seconds) or seconds < 0 or (seconds == 0 and not allow_zero):
        raise ValueError("invalid duration")
    return seconds


class LeaseLost(RuntimeError):
    """This delivery no longer owns the chunk."""


@dataclass(frozen=True)
class Claim:
    run_id: str
    ordinal: int
    chunk_id: str
    token: str
    attempt: int

    @property
    def work_key(self):
        return fingerprint([self.run_id, self.chunk_id])


class SQLiteJobs:
    def __init__(self, path, *, namespace="default", clock=time.time):
        if not namespace or str(path) in ("", ":memory:"):
            raise ValueError("provide a persistent database path and a namespace")
        self.path = Path(path).absolute()
        self.namespace = namespace
        self.clock = clock
        with self._transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                    raise ValueError("expected an empty docpipe database")
                db.execute("""CREATE TABLE runs (
                    id TEXT PRIMARY KEY, namespace TEXT NOT NULL, processor TEXT NOT NULL,
                    config TEXT NOT NULL, manifest TEXT NOT NULL, gaps INTEGER NOT NULL,
                    max_attempts INTEGER NOT NULL, retry_delay REAL NOT NULL)""")
                db.execute("""CREATE TABLE jobs (
                    run_id TEXT NOT NULL REFERENCES runs(id), ordinal INTEGER NOT NULL,
                    chunk_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0, available REAL NOT NULL DEFAULT 0,
                    token TEXT, expires REAL, effect INTEGER NOT NULL DEFAULT 0,
                    result TEXT, error TEXT, PRIMARY KEY(run_id, ordinal),
                    UNIQUE(run_id, chunk_id))""")
                db.execute("CREATE INDEX ready_jobs ON jobs(run_id,status,ordinal)")
                version = 1
                db.execute("PRAGMA application_id=1146114129")
            elif version not in (1, 2):
                raise ValueError(f"unsupported docpipe database version {version}")
            elif db.execute("PRAGMA application_id").fetchone()[0] != 1146114129:
                raise ValueError("expected a docpipe queue database")
            if version == 1:
                # Only live leases participate in the recovery sweep. Keep historical
                # jobs and stable work keys intact; DDL and version advance atomically.
                db.execute("""CREATE INDEX expiring_leases ON jobs(run_id, expires)
                              WHERE status='processing'""")
                db.execute("PRAGMA user_version=2")

    @contextmanager
    def _transaction(self, *, write=True):
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def submit(self, manifest: Manifest, *, processor, config=None, max_attempts=3, retry_delay=1):
        """Return a stable run ID. Repeated submissions never reset job state."""
        if not isinstance(processor, str) or not processor:
            raise ValueError("processor needs a versioned identifier")
        if type(max_attempts) is not int or max_attempts < 1:
            raise ValueError("max_attempts must be a positive integer")
        _duration(retry_delay, allow_zero=True)
        data = manifest.to_dict()
        config = {} if config is None else config
        run_id = fingerprint([self.namespace, data["plan_id"], processor, config])
        with self._transaction() as db:
            previous = db.execute("SELECT max_attempts,retry_delay FROM runs WHERE id=?",
                                  (run_id,)).fetchone()
            if previous:
                if tuple(previous) != (max_attempts, retry_delay):
                    raise ValueError("existing run has a different retry policy")
                return run_id
            db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)",
                       (run_id, self.namespace, processor, _json(config), _json(data),
                        len(manifest.unresolved), max_attempts, retry_delay))
            db.executemany("INSERT INTO jobs(run_id,ordinal,chunk_id) VALUES (?,?,?)",
                           ((run_id, n, chunk.id) for n, chunk in enumerate(manifest.chunks)))
        return run_id

    def _run(self, db, run_id, columns):
        row = db.execute(f"SELECT {columns} FROM runs WHERE id=? AND namespace=?",
                         (run_id, self.namespace)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return row

    def inputs(self, run_id):
        with self._transaction(write=False) as db:
            row = self._run(db, run_id, "processor,config,manifest")
        return row["processor"], json.loads(row["config"]), json.loads(row["manifest"])

    def claim(self, run_id, *, lease_seconds=60):
        _duration(lease_seconds)
        with self._transaction() as db:
            run = self._run(db, run_id, "max_attempts")
            now = self.clock()
            db.execute("""UPDATE jobs SET status=CASE
                   WHEN effect=1 THEN 'reconcile' WHEN attempts>=? THEN 'failed'
                   ELSE 'pending' END, token=NULL, expires=NULL, error='lease expired'
                WHERE run_id=? AND status='processing' AND expires<=?""",
                       (run["max_attempts"], run_id, now))
            job = db.execute("""SELECT ordinal,chunk_id,attempts FROM jobs
                WHERE run_id=? AND status='pending' AND available<=? ORDER BY ordinal LIMIT 1""",
                             (run_id, now)).fetchone()
            if job is None:
                return None
            token = uuid4().hex
            db.execute("""UPDATE jobs SET status='processing',attempts=attempts+1,token=?,
                       expires=? WHERE run_id=? AND ordinal=?""",
                       (token, now + lease_seconds, run_id, job["ordinal"]))
            return Claim(run_id, job["ordinal"], job["chunk_id"], token, job["attempts"] + 1)

    @contextmanager
    def _owned(self, claim):
        with self._transaction() as db:
            run = self._run(db, claim.run_id, "max_attempts,retry_delay")
            now = self.clock()
            row = db.execute("""SELECT attempts,effect FROM jobs WHERE run_id=? AND ordinal=?
                AND status='processing' AND token=? AND expires>?""",
                             (claim.run_id, claim.ordinal, claim.token, now)).fetchone()
            if row is None:
                raise LeaseLost(claim.work_key)
            yield db, run, row, now

    def renew(self, claim, seconds):
        _duration(seconds)
        with self._owned(claim) as (db, _, __, now):
            db.execute("UPDATE jobs SET expires=? WHERE run_id=? AND ordinal=?",
                       (now + seconds, claim.run_id, claim.ordinal))

    def begin_effect(self, claim):
        """Fence retries before a non-idempotent external dispatch."""
        with self._owned(claim) as (db, _, row, __):
            if row["effect"]:
                raise ValueError("external effect already started")
            db.execute("UPDATE jobs SET effect=1 WHERE run_id=? AND ordinal=?",
                       (claim.run_id, claim.ordinal))

    def complete(self, claim, value):
        encoded = _json(value)
        with self._owned(claim) as (db, _, __, ___):
            db.execute("""UPDATE jobs SET status='succeeded',result=?,error=NULL,token=NULL,
                expires=NULL WHERE run_id=? AND ordinal=?""", (encoded, claim.run_id, claim.ordinal))

    def fail(self, claim, reason):
        with self._owned(claim) as (db, run, row, now):
            status = "pending"
            if row["effect"]:
                status = "reconcile"
            elif row["attempts"] >= run["max_attempts"]:
                status = "failed"
            db.execute("""UPDATE jobs SET status=?,error=?,available=?,token=NULL,expires=NULL
                WHERE run_id=? AND ordinal=?""",
                       (status, str(reason), now + run["retry_delay"], claim.run_id, claim.ordinal))

    def reconcile_result(self, run_id, chunk_id, result):
        """Commit an externally verified output without invoking the handler again."""
        with self._transaction() as db:
            self._run(db, run_id, "id")
            updated = db.execute("""UPDATE jobs SET status='succeeded',result=?,error=NULL
                WHERE run_id=? AND chunk_id=? AND status='reconcile'""",
                                 (_json(result), run_id, chunk_id))
            if not updated.rowcount:
                raise ValueError("chunk is not awaiting reconciliation")

    def status(self, run_id):
        with self._transaction(write=False) as db:
            run = self._run(db, run_id, "gaps")
            counts = dict.fromkeys(("pending", "processing", "succeeded", "failed", "reconcile"), 0)
            counts.update(db.execute("SELECT status,count(*) FROM jobs WHERE run_id=? GROUP BY status",
                                     (run_id,)))
            return {**counts, "unresolved_spans": run["gaps"]}

    def records(self, run_id):
        """Inspect committed outputs, errors and attempts in source order."""
        with self._transaction(write=False) as db:
            self._run(db, run_id, "id")
            return [{**dict(row), "result": json.loads(row["result"]) if row["result"] else None}
                    for row in db.execute("""SELECT chunk_id,status,attempts,error,result FROM jobs
                        WHERE run_id=? ORDER BY ordinal""", (run_id,))]


@dataclass(frozen=True)
class JobContext:
    store: SQLiteJobs
    claim: Claim
    text: str
    config: object
    lease_seconds: float

    @property
    def work_key(self):
        return self.claim.work_key

    def renew(self):
        self.store.renew(self.claim, self.lease_seconds)

    def begin_effect(self):
        self.store.begin_effect(self.claim)


class Worker:
    def __init__(self, store, handlers, *, lease_seconds=60):
        self.store = store
        self.handlers = handlers
        self.lease_seconds = _duration(lease_seconds)

    def drain(self, run_id):
        """Process currently eligible chunks; a scheduler can call again after backoff."""
        processor, config, manifest = self.store.inputs(run_id)
        handler = self.handlers[processor]
        while (claim := self.store.claim(run_id, lease_seconds=self.lease_seconds)) is not None:
            raw = manifest["chunks"][claim.ordinal]
            chunk = Chunk(raw["id"], Span(**raw["owned"]), tuple(Span(**s) for s in raw["context"]),
                          raw["input_bytes"])
            job = JobContext(self.store, claim, manifest["document"]["text"], deepcopy(config),
                             self.lease_seconds)
            try:
                self._deliver(handler, chunk, job)
            except LeaseLost:
                continue
        return self.store.status(run_id)

    def _deliver(self, handler, chunk, job):
        try:
            result = handler(chunk, job)
        except LeaseLost:
            raise
        except Exception as error:
            self.store.fail(job.claim, f"{type(error).__name__}: {error}")
            return
        try:
            self.store.complete(job.claim, result)
        except (TypeError, ValueError, RecursionError) as error:
            self.store.fail(job.claim, f"Invalid handler result: {error}")
