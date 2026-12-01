import { writeFileSync } from 'node:fs';
import { hostname } from 'node:os';
import { run } from 'node:test';

if (process.argv[4]) {
  const claim = { host: hostname(), pid: process.pid, launchedAt: new Date().toISOString() };
  writeFileSync(process.argv[4], JSON.stringify(claim), { flag: 'wx' });
}
let passed = false;
let success = false;
for await (const { type, data } of run({ files: [process.argv[2]], isolation: 'none' })) {
  if (type === 'test:pass' && data.details?.type !== 'suite' && !data.skip && !data.todo && data.name !== data.file) {
    passed = true;
    console.log(`PASS ${data.name}`);
  } else if (type === 'test:fail') {
    console.error(`FAIL ${data.name}`, data.details?.error?.cause ?? data.details?.error ?? '');
  } else if (type === 'test:summary' && data.file === undefined) {
    success = data.success;
  } else if (type === 'test:stdout' || type === 'test:stderr') {
    process.stderr.write(data.message);
  }
}
if (!passed) console.error('No node:test case passed.');
const accepted = success && passed;
writeFileSync(process.argv[3], accepted ? 'passed' : 'failed', { flag: 'wx' });
process.exitCode = accepted ? 0 : 1;
