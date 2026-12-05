import json
import random
import subprocess
import sys
import unittest
from pathlib import Path

from docpipe import Limits, UnsupportedFormat, parse, plan, structural_context

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))
from inventory_adapter import inventory, inventory_context


class PlannerTests(unittest.TestCase):
    def assert_coverage(self, manifest):
        text = manifest.document.text
        spans = sorted([c.owned for c in manifest.chunks] + [g.span for g in manifest.unresolved])
        position = 0
        for span in spans:
            self.assertEqual(span.start, position)
            self.assertGreater(span.end, span.start)
            position = span.end
        self.assertEqual(position, len(text))
        for c in manifest.chunks:
            self.assertEqual(c.input_bytes, len(c.render(text).encode()))
            self.assertLessEqual(c.input_bytes, manifest.limits.max_input_bytes)
            self.assertLessEqual(len(c.owned.read(text).encode()), manifest.limits.target_owned_bytes)

    def test_consumers_at_two_budgets(self):
        expected = json.loads((ROOT / "tests/fixtures/expected.json").read_text())
        markdown = parse((ROOT / "examples/handbook.md").read_bytes(), media_type="text/markdown")
        stock = inventory((ROOT / "examples/inventory.xml").read_bytes())
        for name, doc, resolver in [("stock", stock, inventory_context),
                                     ("handbook", markdown, structural_context)]:
            fixture = expected[name]
            self.assertEqual(doc.text, fixture["text"])
            for limits in (Limits(4, 40), Limits(48, 80)):
                manifest = plan(doc, limits, context=resolver, resolver_id=name + "/v1")
                self.assert_coverage(manifest)
                self.assertFalse(manifest.unresolved)
                for (left, right), parents in fixture["records"]:
                    children = [c for c in manifest.chunks if left <= c.owned.start < right]
                    self.assertEqual("".join(c.owned.read(doc.text) for c in children), doc.text[left:right])
                    for c in children:
                        self.assertEqual([[s.start, s.end] for s in c.context], parents)
                self.assertEqual(manifest.to_dict(), plan(doc, limits, context=resolver,
                                                          resolver_id=name + "/v1").to_dict())

    def test_unicode_boundaries_and_coverage(self):
        rng = random.Random(352)
        for width in range(1, 12):
            text = "".join(rng.choice("abc .\n😀e\u0301") for _ in range(150))
            doc = parse(text.encode(), media_type="text/plain")
            result = plan(doc, Limits(width, width))
            self.assert_coverage(result)
            self.assertTrue(all(len(g.span.read(text).encode()) > width for g in result.unresolved))
        self.assert_coverage(plan(parse(b"", media_type="text/plain")))

    def test_required_context_over_budget(self):
        doc = parse(b"# Long Heading\nItem\n", media_type="text/markdown")
        result = plan(doc, Limits(6, 8), context=structural_context, resolver_id="parents/v1")
        self.assertEqual([(g.span.read(doc.text), g.reason) for g in result.unresolved],
                         [("Item\n", "required_context_exceeds_budget")])
        self.assert_coverage(result)

    def test_bad_refs_and_policy_version(self):
        doc = parse(b"x", media_type="text/plain")
        for ref, message in [(0, "cyclic"), (1, "unknown")]:
            with self.assertRaisesRegex(ValueError, message):
                plan(doc, context=lambda d, i: (ref,), resolver_id="bad/v1")
        a = plan(doc, context=structural_context, resolver_id="v1").to_dict()
        b = plan(doc, context=structural_context, resolver_id="v2").to_dict()
        self.assertNotEqual(a["plan_id"], b["plan_id"])

    def test_fenced_heading_is_body(self):
        doc = parse(b"# H\n```\n# pretend\n```\n", media_type="text/markdown")
        self.assertEqual([r.role for r in doc.regions], ["heading", "body"])
        self.assertEqual(doc.regions[1].parents, (0,))

    def test_long_unbroken_text_splits_without_losing_coordinates(self):
        doc = parse(("😀" * 5000 + "END").encode(), media_type="text/plain")
        for budget in (101, 8100):
            manifest = plan(doc, Limits(budget, budget))
            self.assert_coverage(manifest)
            self.assertFalse(manifest.unresolved)
            self.assertGreater(len(manifest.chunks), 1)

    def test_cli_rejects_oversized_input(self):
        proc = subprocess.run(["docpipe", "--max-source-bytes", "3"], input=b"1234",
                              capture_output=True)
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(proc.stdout)
        self.assertIn(b"max-source-bytes", proc.stderr)

    def test_xml_mixed_content_and_errors(self):
        doc = parse(b"<p>Hello <b>wide</b> world</p>", media_type="application/xml")
        self.assertEqual(doc.text, "Hello \nwide\n world\n")
        for raw in (b"<!DOCTYPE root><root/>", b"<unfinished>"):
            with self.assertRaises(ValueError):
                parse(raw, media_type="application/xml")
        with self.assertRaises(UnsupportedFormat):
            parse(b"", media_type="application/pdf")
        with self.assertRaisesRegex(ValueError, "no governing warehouse"):
            inventory(b"<inventory><row><bin>B</bin><quantity>3</quantity></row></inventory>")

    def test_cli_matches_python(self):
        result = subprocess.run(["docpipe", "--media-type", "text/plain"], input=b"abc",
                                capture_output=True, check=True)
        expected = plan(parse(b"abc", media_type="text/plain"), context=structural_context,
                        resolver_id="structural-parents/v1").to_dict()
        self.assertEqual(json.loads(result.stdout), expected)
