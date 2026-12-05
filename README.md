# Docpipe

A Python library and JSON CLI for parsing a document and dividing its canonical text into byte-bounded chunks with exact source coordinates. One pure planner handles plain text, Markdown, and application-defined XML projections. No runtime dependencies; Python 3.11 or later.

## Run the two consumers

From the repository root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python examples/compare.py
python examples/compare.py --json
python -m unittest discover -s tests -v
```

| Consumer | Owned text | Required context |
| --- | --- | --- |
| Markdown handbook | Scan each carton. (offsets 24–42) | Handbook / Receiving |
| Markdown handbook | Scan each carton. (offsets 54–72) | Handbook / Shipping |
| Inventory XML | 100 | North / A1 |
| Inventory XML | 200 | North / B2 |
| Inventory XML | 300 | South / C3 |

The warehouse cell spans two rows. Only the inventory adapter knows what that means. Both consumers call the same planner in [compare.py](examples/compare.py) and the [fixtures](tests/fixtures/expected.json) specify the expected coordinates independently.

## Integration

```python
from docpipe import Limits, parse, plan, structural_context

doc = parse(b"# Shipping\nPack the crate.\n", media_type="text/markdown")
manifest = plan(doc, Limits(48, 80), context=structural_context,
                resolver_id="heading-context/v1")
for chunk in manifest.chunks:
    print(chunk.id, chunk.owned.read(doc.text), chunk.render(doc.text))
```

For pre-parsed data, construct a `Document` from text and ordered, contiguous `Region` spans. A context resolver takes the document and a region index and returns the complete ordered list of required region indices. References can point forward. Duplicates are removed, and cycles and unknown indices raise an error. The default planner requests no extra context. Supply a version ID for custom resolvers.

The built-in Markdown adapter recognizes ATX headings and fenced blocks. Plain text preserves decoded UTF-8 exactly. The XML adapter projects nonblank text nodes into newline-delimited records. A host can supply another projection; see [inventory_adapter.py](examples/inventory_adapter.py). XML offsets refer to the canonical rendition after projection. DTDs are unsupported.

## Manifest and budgets

```sh
docpipe --media-type text/markdown --target 48 --maximum 80 examples/handbook.md
printf 'A😀B' | docpipe --target 4 --maximum 4
```

The CLI writes one UTF-8 JSON document to stdout; invalid arguments or input exit with status 2 and diagnostics on stderr. Inspect `unresolved` even after a successful plan. Each chunk owns one half-open span in Unicode code points. Context spans can repeat. Every canonical character is owned once or covered by an explicit unresolved span. A JavaScript consumer slices `Array.from(text)` with the reported indices.

The target bounds owned UTF-8 bytes. The hard limit also counts required context and one newline separator per context span, exactly as `Chunk.render()` serializes them. Tokenization and host-added prompts are outside that measure. Chunks preserve structural region boundaries. If a code point or required context cannot fit, the manifest reports the uncovered range and reason.

The [v1 JSON Schema](src/docpipe/manifest-v1.schema.json) ships inside the wheel. The CLI accepts up to 16 MiB of source input by default; set `--max-source-bytes` to override.

Schema v1 embeds the canonical text, source and text digests, parser and resolver versions, limits, spans, and coverage gaps. The plan ID is SHA-256 over sorted compact UTF-8 JSON before adding the ID. A chunk ID is local to that plan; persist the pair `(plan_id, chunk.id)`. A tenant identifier and access control belong to the host. Re-running with identical inputs produces identical manifests.

## Scope and provenance

This milestone covers parsing and planning. The later queue milestone adds persistent submissions, worker leases, retries and result recovery. No database, broker, AI provider, or application checkout is needed to use this version.

The planner adapts the [UTF-8 boundary selection](https://github.com/kristo-baricevic/legislation-tracker/blob/b0ca21265fbae62f30cc650451019f3ce378ca61/legislation-tracker-backend/apps/legislation/enhancements/reader_chunking.py#L14-L29) and [owned versus context distinction](https://github.com/kristo-baricevic/legislation-tracker/blob/b0ca21265fbae62f30cc650451019f3ce378ca61/legislation-tracker-backend/apps/legislation/enhancements/reader_batches.py#L579-L600) from Legislation Tracker. All examples use synthetic data.
