"""Cross-language contract check. The standalone Node suite also runs without Python."""
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from docpipe.jobs import Claim
from docpipe.model import fingerprint

APP = Path(__file__).resolve().parents[1] / "examples" / "node"


@unittest.skipUnless(shutil.which("node"), "Node.js required for cross-language integration")
class NodeIntegration(unittest.TestCase):
    def test_live_cli_export_and_host_queue(self):
        version = int(subprocess.check_output(["node", "-p", "process.versions.node.split('.')[0]"]))
        if version < 24:
            self.skipTest("example requires Node.js 24+")
        source = (APP / "fixtures/handbook.md").read_bytes()
        wire = subprocess.check_output(["docpipe", "--media-type", "text/markdown",
                                      "--target", "32", "--maximum", "64"], input=source)
        manifest = json.loads(wire)
        self.assertEqual(manifest, json.loads((APP / "fixtures/manifest.json").read_bytes()))
        workspace = "live-fixture"
        expected_run = fingerprint([workspace, manifest["plan_id"], "passage-index/v1", {}])
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "host.sqlite")
            for _ in range(2):
                run = subprocess.check_output(["node", str(APP / "app.mjs"), "enqueue",
                                               db, workspace, "-"], input=wire).decode().strip()
                self.assertEqual(run, expected_run)
            report = json.loads(subprocess.check_output(
                ["node", str(APP / "app.mjs"), "work", db, workspace, run]))
            self.assertEqual((report["committed"], report["duplicates"]), (4, 4))
            # Compare host work identities and every passage to the producer's coordinates.
            with sqlite3.connect(db) as handle:
                keys = dict(handle.execute("SELECT chunk_id, work_key FROM indexed_passages"))
            for i, (c, record) in enumerate(zip(manifest["chunks"], report["results"], strict=True)):
                def slice_text(span):
                    return manifest["document"]["text"][span["start"]:span["end"]]
                self.assertEqual(record["text"], slice_text(c["owned"]))
                self.assertEqual(record["context"], [slice_text(s) for s in c["context"]])
                self.assertEqual(keys[c["id"]], Claim(run, i, c["id"], "", 1).work_key)
