"""Run with the installed distribution. Pass --json to inspect both manifests."""
import json
import sys
from pathlib import Path
from docpipe import Limits, parse, plan, structural_context
from inventory_adapter import inventory, inventory_context

here = Path(__file__).parent
handbook = parse((here / "handbook.md").read_bytes(), media_type="text/markdown",
                 source_id="handbook")
stock = inventory((here / "inventory.xml").read_bytes())
examples = [(handbook, structural_context, "heading-context/v1", "body"),
            (stock, inventory_context, "inventory-context/v1", "quantity")]

manifests = []
for document, resolve, version, role in examples:
    manifest = plan(document, Limits(48, 80), context=resolve, resolver_id=version)
    assert not manifest.unresolved
    manifests.append(manifest.to_dict())
    if "--json" not in sys.argv:
        selected = {r.span for r in document.regions if r.role == role}
        for chunk in manifest.chunks:
            if chunk.owned in selected:
                context = " / ".join(s.read(document.text).strip() for s in chunk.context)
                print(f"{document.source_id} [{chunk.id}] {context} -> {chunk.owned.read(document.text).strip()}")
if "--json" in sys.argv:
    print(json.dumps(manifests, indent=2))
