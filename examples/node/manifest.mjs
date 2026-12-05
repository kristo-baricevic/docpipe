import { createHash } from 'node:crypto';

const sha256 = text => createHash('sha256').update(text, 'utf8').digest('hex');

// v1's defined fields use string keys and integer, string, array and object values.
// Emit sorted keys directly: JSON.stringify(object) reorders numeric-looking keys.
function canonical(value) {
  if (Array.isArray(value)) return '[' + value.map(canonical).join(',') + ']';
  if (value !== null && typeof value === 'object') {
    return '{' + Object.keys(value).sort().map(
      key => JSON.stringify(key) + ':' + canonical(value[key])
    ).join(',') + '}';
  }
  if (typeof value === 'number' && !Number.isSafeInteger(value)) {
    throw new Error('Expected a safe integer in v1 manifest');
  }
  return JSON.stringify(value);
}

export const fingerprint = value => sha256(canonical(value));
export const processor = 'passage-index/v1';
export const runKey = (workspace, planId) => fingerprint([workspace, planId, processor, {}]);
export const workKey = (runId, chunkId) => fingerprint([runId, chunkId]);

export function readPlan(manifest) {
  if (manifest.schema_version !== 1 || manifest.offset_unit !== 'unicode-code-point') {
    throw new Error('Unsupported schema version or offset unit');
  }
  const { plan_id: id, ...content } = manifest;
  const text = content.document.text;
  if (typeof text !== 'string' || sha256(text) !== content.text_sha256) {
    throw new Error('Canonical text digest mismatch');
  }
  if (fingerprint(content) !== id) throw new Error('Manifest digest mismatch');

  // JS string indices count UTF-16 code units. Convert once per plan.
  const points = Array.from(text);
  function slice({ start, end }) {
    if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) ||
        start < 0 || end <= start || end > points.length) throw new Error('Invalid source span');
    return points.slice(start, end).join('');
  }

  const chunks = new Map();
  for (const chunk of content.chunks) {
    if (typeof chunk.id !== 'string' || !chunk.id || chunks.has(chunk.id)) {
      throw new Error('Invalid or duplicate chunk ID');
    }
    const owned = slice(chunk.owned);
    const context = chunk.context.map(slice);
    if (Buffer.byteLength([...context, owned].join('\n')) !== chunk.input_bytes) {
      throw new Error('Chunk byte count mismatch');
    }
    chunks.set(chunk.id, { span: chunk.owned, text: owned, context });
  }
  const coverage = [...content.chunks.map(c => c.owned), ...content.unresolved.map(g => g.span)];
  let cursor = 0;
  for (const span of coverage.sort((a, b) => a.start - b.start)) {
    if (span.start !== cursor || !Number.isSafeInteger(span.end) || span.end <= cursor) {
      throw new Error('Overlapping or missing coverage');
    }
    cursor = span.end;
  }
  if (cursor !== points.length) throw new Error('Incomplete coverage');
  return { id, chunks, unresolved: content.unresolved };
}
