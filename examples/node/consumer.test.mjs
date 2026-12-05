import assert from 'node:assert/strict';
import { test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { fingerprint, readPlan, workKey } from './manifest.mjs';
import { IndexQueue } from './queue.mjs';

const fixture = new URL('./fixtures/manifest.json', import.meta.url);
const manifest = JSON.parse(readFileSync(fixture, 'utf8'));
const workspace = 'library';
function database(t) {
  const dir = mkdtempSync(join(tmpdir(), 'node-index-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return join(dir, 'queue.sqlite');
}

test('owned and context offsets preserve the emoji and decomposed accent', () => {
  const { chunks, unresolved } = readPlan(manifest);
  const body = 'Cafe\u0301 opens.\n';
  assert.deepEqual([...chunks.values()].map(p => [p.span.start, p.span.end, p.text, p.context]), [
    [0, 6, '# A😀B\n', []],
    [6, 19, body, ['# A😀B\n']],
    [19, 24, '## 夜\n', ['# A😀B\n']],
    [24, 37, body, ['# A😀B\n', '## 夜\n']],
  ]);
  assert.deepEqual(unresolved, []);
  assert.notEqual(body, body.normalize('NFC'));
  assert.notEqual(manifest.document.text.slice(6, 19), body);
  assert.equal(Array.from(manifest.document.text).slice(3, 4).join(''), '😀');
});

test('duplicate enqueue and abrupt exit after commit leave four durable results', t => {
  const db = database(t);
  const sender = new IndexQueue(db, workspace);
  const run = sender.enqueue(manifest);
  assert.equal(sender.enqueue(manifest), run);
  sender.close();

  const moduleUrl = new URL('./queue.mjs', import.meta.url).href;
  const crash = spawnSync(process.execPath, ['--input-type=module', '-e', `
    import { IndexQueue } from ${JSON.stringify(moduleUrl)};
    const reader = new IndexQueue(process.argv[1], 'library').consumer(process.argv[2]);
    if (!reader.commit(reader.next())) process.exit(1);
    process.exit(79);  // persisted result; no acknowledgement
  `, db, run], { encoding: 'utf8' });
  assert.equal(crash.status, 79, crash.stderr);
  const restarted = new IndexQueue(db, workspace);
  try {
    const report = restarted.drain(run);
    assert.deepEqual([report.deliveries, report.committed, report.duplicates], [8, 3, 5]);
    assert.deepEqual(report.results.map(r => r.chunk), manifest.chunks.map(c => c.id));
    assert.equal(restarted.drain(run).deliveries, 0);
    assert.equal(restarted.consumer(run).results().length, 4);
  } finally { restarted.close(); }
});

test('independent connections receiving the same message only insert once', t => {
  const db = database(t);
  const a = new IndexQueue(db, workspace), b = new IndexQueue(db, workspace);
  try {
    const run = a.enqueue(manifest);
    const left = a.consumer(run), right = b.consumer(run);
    const x = left.next(), y = right.next();
    assert.deepEqual(x, y);
    assert.equal(left.commit(x), true);
    assert.equal(right.commit(y), false);
    left.ack(x);
    right.ack(y);
    assert.equal(right.results().length, 1);
  } finally { a.close(); b.close(); }
});

test('workspace scope separates the same exported plan and chunk IDs', t => {
  const db = database(t);
  const a = new IndexQueue(db, workspace), b = new IndexQueue(db, 'other');
  try {
    const runA = a.enqueue(manifest), runB = b.enqueue(manifest);
    assert.notEqual(workKey(runA, '0:6'), workKey(runB, '0:6'));
    assert.throws(() => b.consumer(runA), /Unknown run/);
    assert.throws(() => b.consumer(runB).commit(a.consumer(runA).next()), /Wrong run/);
    assert.equal(a.drain(runA).committed, 4);
    assert.equal(b.drain(runB).committed, 4);
  } finally { a.close(); b.close(); }
});

test('invalid version, altered text, tampered plan and out-of-bounds spans fail', () => {
  assert.throws(() => readPlan({ ...manifest, schema_version: 2 }), /version/);
  const text = structuredClone(manifest);
  text.document.text += '!';
  assert.throws(() => readPlan(text), /text digest/);
  assert.throws(() => readPlan({ ...manifest, resolver: 'changed' }), /Manifest digest/);
  const { plan_id, ...broken } = structuredClone(manifest);
  broken.chunks[0].owned.end = 1000;
  assert.throws(() => readPlan({ ...broken, plan_id: fingerprint(broken) }), /source span/);
});

test('CLI can enqueue and drain a saved manifest with no Python on PATH', t => {
  const db = database(t);
  const app = fileURLToPath(new URL('./app.mjs', import.meta.url));
  const call = (...args) => {
    const child = spawnSync(process.execPath, [app, ...args], {
      encoding: 'utf8', env: { ...process.env, PATH: '' },
    });
    assert.equal(child.status, 0, child.stderr);
    return child.stdout.trim();
  };
  const run = call('enqueue', db, workspace, fileURLToPath(fixture));
  assert.equal(JSON.parse(call('work', db, workspace, run)).committed, 4);
});
