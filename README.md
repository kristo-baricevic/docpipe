# Docpipe

A Python library and JSON CLI for parsing a document and dividing its canonical text into byte-bounded chunks with exact source coordinates. One pure planner handles plain text, Markdown, and application-defined XML projections. No runtime dependencies; Python 3.11 or later.

## Vision and goal

Make document processing portable across applications. A parser should be able to produce a plan once, a worker in another language should be able to execute it, and a reader should be able to trace the result back to the same passage. If processing stops halfway through, the host should know exactly what finished and what still needs attention.

The unit of exchange is a versioned **manifest**. It identifies the source text, assigns each passage to a chunk or records why it could not fit, and distinguishes text a worker must process from context it needs to interpret it. This lets a handbook indexer inherit a heading and an inventory processor inherit a warehouse label while using the same planner. The application owns those domain rules, its output format, its credentials and its choice of queue.

**Available in 0.3.0.** Use the parser and planner directly in Python, export a portable JSON manifest, or run the chunks through the optional SQLite worker. The Node example consumes a saved manifest through its own queue. [Python integration](#integration) · [Node integration](#nodejs-consumer-with-a-host-owned-queue) · [Durable jobs](#durable-jobs)

## Roadmap

The first five implementation milestones are complete. The next step is to use the released design in an independent application and measure where it falls short. The items below are planned work.

| Next step | What will demonstrate it works |
| --- | --- |
| **Integrate a real downstream app.** Choose a document workflow outside this repository. | Install the built package, process representative documents with the app’s handler, follow citations back to source, and resume an interrupted run. Record document sizes, processing time and any app-specific workaround. |
| **Support immutable external text references.** Allow a host to keep large canonical texts in its own storage. | Python and Node resolve a reference through the host, verify its digest before slicing, and produce the same passages as the inline manifest. Missing or changed content fails explicitly. Existing inline manifests still replay. |
| **Allow custom size counters and split boundaries.** Let a host budget in tokens or bytes, including its request framing, and prefer boundaries such as rows or paragraphs. | Run the same input under the default byte policy and a versioned custom policy. Verify that every rendered chunk fits its declared budget and that every source interval is owned once or recorded as unresolved. |
| **Distinguish required and optional context.** Let a resolver declare which references a processor must see and which merely help. | Under a tight budget, report omitted optional context. If required context cannot fit, mark the passage unresolved. Test both outcomes on the same document. |
| **Prepare a public package release.** Confirm redistribution rights for adapted code, select a license, and publish a tagged release and its distributions to PyPI. | Verify the license and provenance in the distributions. Install the published version in an empty project and run the saved-manifest replay and database upgrade checks against it. |

**Longer-term options.** Add PDF or OCR adapters when a consumer can supply representative files and expected source locations. Add a PostgreSQL job store or a broker integration when a workload needs multi-host workers. Consider a network service if a consumer needs remote parsing and cannot embed the package or run the CLI. Keep these optional so a local indexer can continue to run with Python alone.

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

## Node.js consumer with a host-owned queue

The [passage indexer](examples/node/app.mjs) runs on Node.js 24+ using built-in SQLite. It accepts a schema-v1 manifest on stdin or from a file. Node owns the message queue, results table, and acknowledgement protocol. A saved manifest can be processed on a machine with Node alone.

From the repo root, run this against a fresh database. Enqueuing the same four-chunk manifest twice deliberately creates eight deliveries.

```sh
db_dir=$(mktemp -d)
db="$db_dir/index.sqlite"
run=$(node examples/node/app.mjs enqueue "$db" handbook examples/node/fixtures/manifest.json)
node examples/node/app.mjs enqueue "$db" handbook examples/node/fixtures/manifest.json
node examples/node/app.mjs work "$db" handbook "$run"
```

Expected counters: **8 deliveries, 4 committed, 4 duplicates**. Results appear in source order. To export the same manifest directly from the installed Python CLI:

```sh
docpipe --media-type text/markdown --target 32 --maximum 64 < examples/node/fixtures/handbook.md |
  node examples/node/app.mjs enqueue "$db" handbook -
```

1. **Read coordinates.** Verify the canonical-text and plan digests. Convert the text to Unicode code points once and use the same half-open spans for both owned text and context. The fixture places an emoji before two identical sentences containing a decomposed accent. Their spans are `[6, 19)` and `[24, 37)`; the second inherits an extra heading. [Manifest validation and slicing](examples/node/manifest.mjs#L25-L55)
2. **Commit a result.** Every delivery derives the same work key for the same workspace, plan, processor version, configuration and chunk. A unique database key makes duplicate inserts harmless, including from independent connections. [Host result transaction](examples/node/queue.mjs#L52-L68)
3. **Acknowledge afterward.** If a process exits between commit and acknowledgement, the next process can receive that message again. The unique constraint preserves the existing result. This guarantee covers the local result insert; external side effects need their own idempotency contract. [Worker loop](examples/node/queue.mjs#L78-L88)

Run `node --test examples/node/consumer.test.mjs` for Node-only coverage. With Node 24+ and the installed `docpipe` executable on PATH, the Python suite also exports a live manifest and compares every work key and citation against the Node results.

## Durable jobs

Submit an immutable manifest and a versioned handler name. Reopening the same database and resubmitting the same manifest, namespace, processor and configuration returns the same run ID, including after completion. A different retry policy on an existing run raises an error.

```python
from docpipe import Limits, parse, plan
from docpipe.jobs import SQLiteJobs, Worker

manifest = plan(parse(b"AAAABBBBCCCCDDDD", media_type="text/plain"), Limits(4, 4))
store = SQLiteJobs("index.sqlite", namespace="handbooks")
run = store.submit(manifest, processor="index/v1", max_attempts=3, retry_delay=5)

def index(chunk, job):
    return {"span": chunk.id, "body": chunk.owned.read(job.text)}

counts = Worker(store, {"index/v1": index}, lease_seconds=60).drain(run)
print(counts, store.records(run))
```

The job store commits the manifest and its chunks together. A claim increments one chunk’s attempt count and assigns a lease token. Handlers run outside the database transaction. For long operations, renew with `job.renew()` before the lease expires, or choose a lease longer than the longest blocking call. Result and success are one fenced write. Restart a worker by calling `drain(run)` again. It reclaims expired work and skips committed results. It returns when no chunk is ready; schedule it again for future retries or leases. Status is a snapshot; claiming performs recovery. Records are returned in source order. Inspect failed, reconciliation and unresolved-span counts before treating the output as complete.

External work is at least once. Use `job.work_key` as a downstream idempotency key. For a non-idempotent operation, call `job.begin_effect()` **before dispatch**. If the handler fails or loses its lease after that point, the chunk requires reconciliation. Once an external result has been verified, `store.reconcile_result(run, chunk_id, result)` records it without calling the handler. Treat access to the SQLite file as access to every stored document and result; use host-level access controls.

**Crash demonstration.** Run `python examples/recover.py` with the package installed. A child worker commits A and B, starts C, and exits abruptly. The replacement worker retries C after lease expiry, then processes D. The example checks the independent invocation log, attempts and final outputs. [Executable reproduction](examples/recover.py) · [Queue and recovery tests](tests/test_jobs.py)

## Release verification and upgrades

Version 0.3.0 reads and writes manifest schema v1. Its SQLite store uses schema v2. Opening a docpipe v1 store creates the index used to find expired leases and advances the schema version in the same write transaction. The migration retains run IDs, work keys, outputs, retry times, live lease tokens, and external-effect markers. Newer, unsupported store versions raise an error on open.

For an existing installation, stop the old workers, back up the SQLite database, install the new wheel and open the same database with the same namespace. Resume the existing run ID with its versioned handler. An old client cannot open a v2 database; restoring the pre-upgrade backup also restores the work state at the time of that backup. Reconcile any subsequent external effects before resuming from a backup.

[Release CI](.github/workflows/ci.yml) builds the source distribution and then builds one wheel from it. Python 3.11 through 3.14 test that same wheel with Node 24. From a full Git checkout with Node 24 and the Python build frontend installed, reproduce one matrix entry:

```sh
python -m build
bash scripts/verify-release.sh dist/docpipe_core-0.3.0-py3-none-any.whl
```

The gate installs into an empty environment outside the checkout and verifies the packaged schema, CLI and test suites. It replays the saved 0.2.0 manifest with the Node consumer. A second environment installs the pinned 0.2.0 source, seeds a live job database, upgrades to the candidate wheel and resumes the run. [Upgrade assertions](scripts/upgrade_probe.py)

## Scope and provenance

Parsing and planning run independently. The optional single-host queue uses Python’s built-in SQLite driver.

The planner adapts the [UTF-8 boundary selection](https://github.com/kristo-baricevic/legislation-tracker/blob/b0ca21265fbae62f30cc650451019f3ce378ca61/legislation-tracker-backend/apps/legislation/enhancements/reader_chunking.py#L14-L29) and [owned versus context distinction](https://github.com/kristo-baricevic/legislation-tracker/blob/b0ca21265fbae62f30cc650451019f3ce378ca61/legislation-tracker-backend/apps/legislation/enhancements/reader_batches.py#L579-L600) from Legislation Tracker. All examples use synthetic data.
