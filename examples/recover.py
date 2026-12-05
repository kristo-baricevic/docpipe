"""Run from a shell with docpipe installed: python examples/recover.py"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from docpipe import Limits, parse, plan
from docpipe.jobs import SQLiteJobs, Worker


def execute(directory, run_id, crash):
    store = SQLiteJobs(directory / "queue.sqlite")
    def index(chunk, job):
        # Flush a trace before returning so a process crash is independently observable.
        with (directory / "calls.jsonl").open("a") as log:
            print(json.dumps([chunk.id, job.claim.attempt, job.work_key]), file=log, flush=True)
        if crash and job.claim.ordinal == 2:
            os._exit(73)  # abrupt termination before the result transaction
        return chunk.owned.read(job.text)

    return Worker(store, {"index/v1": index}, lease_seconds=1).drain(run_id)


def demo(directory):
    store = SQLiteJobs(directory / "queue.sqlite")
    manifest = plan(parse(b"AAAABBBBCCCCDDDD", media_type="text/plain"), Limits(4, 4))
    run = store.submit(manifest, processor="index/v1")
    assert store.submit(manifest, processor="index/v1") == run
    child = subprocess.run([sys.executable, __file__, str(directory), run], timeout=15)
    assert child.returncode == 73
    before = store.records(run)
    assert [j["status"] for j in before] == ["succeeded", "succeeded", "processing", "pending"]
    print("after crash:", [j["status"] for j in before])
    time.sleep(1.05)  # let the interrupted delivery's lease expire
    execute(directory, run, False)
    rows = store.records(run)
    calls = [json.loads(line) for line in (directory / "calls.jsonl").read_text().splitlines()]
    assert [(c[0], c[1]) for c in calls] == [
        ("0:4", 1), ("4:8", 1), ("8:12", 1), ("8:12", 2), ("12:16", 1)]
    assert calls[2][2] == calls[3][2]
    assert [r["result"] for r in rows] == ["AAAA", "BBBB", "CCCC", "DDDD"]
    assert all(r["status"] == "succeeded" for r in rows)
    print("after restart:", [(j["result"], j["attempts"]) for j in rows])
    print("handler calls:", len(calls))


if __name__ == "__main__":
    if len(sys.argv) == 3:
        execute(Path(sys.argv[1]), sys.argv[2], True)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            demo(Path(tmp))
