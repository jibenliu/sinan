// The launcher supplies only the fixed, sorted test paths from the snapshot.
import { readFileSync, writeFileSync } from 'node:fs';
import { relative } from 'node:path';
import { run } from 'node:test';

const fd = Number(process.env.RESULT_FD);
if (!Number.isInteger(fd) || fd < 3) throw new Error('missing launcher');
delete process.env.RESULT_FD;
const files = JSON.parse(readFileSync(0, 'utf8'));
const root = process.cwd();
for (const file of files) {
  if (!readFileSync(file, 'utf8').trim()) throw new Error('empty test file');
}
const pending = new Set(files);
const rows = [];
let summary;
let skippedSuites = 0;
for await (const { type, data } of run({ files, isolation: 'none', concurrency: 1 })) {
  if (type === 'test:summary') summary = data;
  if (type !== 'test:pass' && type !== 'test:fail') continue;
  const { details, name, nesting, testNumber } = data;
  // An empty module (or an import failure) produces a synthetic file-level
  // event without a location. Such a result cannot establish a baseline.
  if (!data.file || !Number.isInteger(data.line)) throw new Error('missing test location');
  const file = relative(root, data.file);
  if (!files.includes(file)) throw new Error('unregistered test file');
  const skipped = data.skip !== undefined || data.todo !== undefined;
  if (details.type === 'suite') {
    if (type === 'test:fail' && details.error?.failureType !== 'subtestsFailed') {
      throw new Error('incomplete suite');
    }
    if (!skipped) continue;
    // A skipped describe() emits no children and is not in counts.tests.
    skippedSuites++;
  }
  const code = details.error?.cause?.code ?? details.error?.code;
  if (['MODULE_NOT_FOUND', 'ERR_MODULE_NOT_FOUND', 'ENOENT', 'EPERM', 'EACCES'].includes(code)) {
    throw new Error('unavailable dependency');
  }
  pending.delete(file);
  const status = skipped ? 'SKIP' : type === 'test:pass' ? 'PASS' : 'FAIL';
  const id = JSON.stringify([file, data.line, data.column, nesting, testNumber, name]);
  rows.push([id, status]);
  if (rows.length > 512) throw new Error('too many cases');
}

const failed = rows.filter(([, status]) => status === 'FAIL').length;
const skipped = rows.filter(([, status]) => status === 'SKIP').length;
const counts = summary?.counts;
if (pending.size || !counts || counts.tests + skippedSuites !== rows.length || counts.cancelled
    || counts.failed !== failed || counts.skipped + counts.todo + skippedSuites !== skipped
    || summary.success !== (failed === 0)) {
  throw new Error('incomplete test run');
}
writeFileSync(fd, JSON.stringify(rows));
