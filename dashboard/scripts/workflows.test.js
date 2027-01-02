import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect } from 'vitest';

const workflowsDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../.github/workflows');
const EVENT_TEXT = /\$\{\{[^}]*github\.event\b/;

/** Lines inside `run:` steps (one-line or block) that paste github.event text into the shell. */
function unsafeRunLines(yaml) {
  const unsafe = [];
  let runIndent = -1;
  yaml.split('\n').forEach((line, i) => {
    if (!line.trim()) return;
    const indent = line.search(/\S/);
    const run = line.match(/^(\s*(?:-\s+)?)run:/);
    if (run) runIndent = run[1].length;
    else if (indent <= runIndent) runIndent = -1;
    if (runIndent >= 0 && EVENT_TEXT.test(line)) unsafe.push(`${i + 1}: ${line.trim()}`);
  });
  return unsafe;
}

describe('unsafeRunLines', () => {
  it('should find event text in one-line and block run steps', () => {
    expect(unsafeRunLines('  - run: echo ${{ github.event.issue.title }}\n')).toHaveLength(1);
    expect(unsafeRunLines('  - name: x\n    run: |\n      echo hi\n\n      echo "${{ github.event.issue.title }}"\n')).toHaveLength(1);
  });

  it('should allow event text in env and if', () => {
    const yaml = '  - run: |\n      echo "$MSG"\n    env:\n      MSG: ${{ github.event.issue.title }}\n    if: ${{ github.event.issue }}\n';
    expect(unsafeRunLines(yaml)).toEqual([]);
  });
});

describe('.github/workflows', () => {
  const files = fs.readdirSync(workflowsDir).filter((f) => /\.ya?ml$/.test(f));

  it('should contain workflows to check', () => {
    expect(files.length).toBeGreaterThan(0);
  });

  it.each(files)('should not paste github.event text into a shell line in %s', (file) => {
    expect(unsafeRunLines(fs.readFileSync(path.join(workflowsDir, file), 'utf8'))).toEqual([]);
  });
});
