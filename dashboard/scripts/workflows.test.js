import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, it, expect } from 'vitest';

const workflowsDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../.github/workflows');
// Values a contributor can choose: commit messages, titles, branch names.
const UNTRUSTED_TEXT = /\$\{\{[^}]*\bgithub\.(event|head_ref|ref_name|ref)\b/;

/** Lines inside `run:` steps (one-line or block) that paste contributor-controlled text into the shell. */
function unsafeRunLines(yaml) {
  const unsafe = [];
  let runIndent = -1;
  yaml.split('\n').forEach((line, i) => {
    if (!line.trim()) return;
    const indent = line.search(/\S/);
    const run = line.match(/^(\s*(?:-\s+)?)run:/);
    if (run) runIndent = run[1].length;
    else if (indent <= runIndent) runIndent = -1;
    if (runIndent >= 0 && UNTRUSTED_TEXT.test(line)) unsafe.push(`${i + 1}: ${line.trim()}`);
  });
  return unsafe;
}

describe('unsafeRunLines', () => {
  it('should find event text in one-line and block run steps', () => {
    expect(unsafeRunLines('  - run: echo ${{ github.event.issue.title }}\n')).toHaveLength(1);
    expect(unsafeRunLines('  - name: x\n    run: |\n      echo hi\n\n      echo "${{ github.event.issue.title }}"\n')).toHaveLength(1);
  });

  it.each(['github.head_ref', 'github.ref_name', 'github.ref'])('should find %s in a run step', (value) => {
    expect(unsafeRunLines(`  - run: git checkout "\${{ ${value} }}"\n`)).toHaveLength(1);
  });

  it('should allow values a contributor cannot choose', () => {
    expect(unsafeRunLines('  - run: echo ${{ github.event_name }} ${{ github.sha }}\n')).toEqual([]);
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

  it.each(files)('should not paste contributor-controlled text into a shell line in %s', (file) => {
    expect(unsafeRunLines(fs.readFileSync(path.join(workflowsDir, file), 'utf8'))).toEqual([]);
  });
});
