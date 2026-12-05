import { DatabaseSync } from 'node:sqlite';
import { readPlan, runKey, workKey } from './manifest.mjs';

// The host owns this schema. It never opens a docpipe.jobs database.
export class IndexQueue {
  constructor(path, workspace) {
    if (!workspace) throw new Error('A workspace is required');
    this.workspace = workspace;
    this.db = new DatabaseSync(path);
    this.db.exec(`
      PRAGMA busy_timeout = 5000;
      CREATE TABLE IF NOT EXISTS index_plans (
        run_id TEXT PRIMARY KEY, workspace TEXT NOT NULL, manifest TEXT NOT NULL
      );
      CREATE TABLE IF NOT EXISTS index_deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, chunk_id TEXT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS pending_index ON index_deliveries(run_id, id);
      CREATE TABLE IF NOT EXISTS indexed_passages (
        work_key TEXT PRIMARY KEY, run_id TEXT NOT NULL, chunk_id TEXT NOT NULL,
        start_offset INTEGER NOT NULL, record TEXT NOT NULL
      );
      CREATE INDEX IF NOT EXISTS passage_order ON indexed_passages(run_id, start_offset);
    `);
  }

  close() { this.db.close(); }

  enqueue(manifest) {
    const plan = readPlan(manifest);
    const runId = runKey(this.workspace, plan.id);
    this.db.exec('BEGIN IMMEDIATE');
    try {
      this.db.prepare('INSERT INTO index_plans VALUES (?, ?, ?) ON CONFLICT(run_id) DO NOTHING')
        .run(runId, this.workspace, JSON.stringify(manifest));
      const send = this.db.prepare('INSERT INTO index_deliveries(run_id,chunk_id) VALUES (?,?)');
      for (const id of plan.chunks.keys()) send.run(runId, id);
      this.db.exec('COMMIT');
    } catch (error) {
      this.db.exec('ROLLBACK');
      throw error;
    }
    return runId;
  }

  consumer(runId) {
    const row = this.db.prepare('SELECT manifest FROM index_plans WHERE workspace=? AND run_id=?')
      .get(this.workspace, runId);
    if (!row) throw new Error('Unknown run in workspace');
    const plan = readPlan(JSON.parse(row.manifest));
    if (runKey(this.workspace, plan.id) !== runId) throw new Error('Stored plan identity mismatch');
    const next = this.db.prepare('SELECT id,run_id,chunk_id FROM index_deliveries WHERE run_id=? ORDER BY id LIMIT 1');
    const insert = this.db.prepare(`INSERT INTO indexed_passages VALUES (?,?,?,?,?)
      ON CONFLICT(work_key) DO NOTHING`);
    const ack = this.db.prepare('DELETE FROM index_deliveries WHERE id=? AND run_id=? AND chunk_id=?');
    const results = this.db.prepare('SELECT record FROM indexed_passages WHERE run_id=? ORDER BY start_offset');

    return {
      next: () => next.get(runId),
      commit: message => {
        if (message.run_id !== runId) throw new Error('Wrong run for delivery');
        const passage = plan.chunks.get(message.chunk_id);
        if (!passage) throw new Error('Unknown chunk in delivery');
        const key = workKey(runId, message.chunk_id);
        const record = { chunk: message.chunk_id, ...passage };
        return insert.run(key, runId, message.chunk_id, passage.span.start,
                          JSON.stringify(record)).changes === 1;
      },
      ack: message => {
        if (message.run_id !== runId) throw new Error('Wrong run for acknowledgement');
        ack.run(message.id, runId, message.chunk_id);
      },
      results: () => results.all(runId).map(r => JSON.parse(r.record)),
      unresolved: plan.unresolved,
    };
  }

  drain(runId) {
    const reader = this.consumer(runId);
    let deliveries = 0, committed = 0;
    for (let msg; (msg = reader.next());) {
      deliveries++;
      if (reader.commit(msg)) committed++;
      // If this process dies here, the message stays ready. Its result already exists.
      reader.ack(msg);
    }
    return { deliveries, committed, duplicates: deliveries - committed,
             results: reader.results(), unresolved: reader.unresolved };
  }
}
