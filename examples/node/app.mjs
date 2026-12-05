import { readFileSync } from 'node:fs';
import { IndexQueue } from './queue.mjs';

const [command, database, workspace, input, ...extra] = process.argv.slice(2);
try {
  if (!['enqueue', 'work'].includes(command) || !database || !workspace || !input || extra.length) {
    throw new Error('Usage: node app.mjs enqueue DB WORKSPACE MANIFEST|-  OR  work DB WORKSPACE RUN_ID');
  }
  const queue = new IndexQueue(database, workspace);
  try {
    if (command === 'enqueue') {
      const manifest = JSON.parse(readFileSync(input === '-' ? 0 : input, 'utf8'));
      console.log(queue.enqueue(manifest));
    } else {
      console.log(JSON.stringify(queue.drain(input), null, 2));
    }
  } finally {
    queue.close();
  }
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
