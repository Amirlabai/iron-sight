import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { ESLint } from 'eslint';
import { describe, it, expect } from 'vitest';

const dashboardDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const eslint = new ESLint({ cwd: dashboardDir });

async function ruleIdsFor(code) {
  const [result] = await eslint.lintText(code, { filePath: path.join(dashboardDir, 'src/sample.jsx') });
  return result.messages.map((m) => m.ruleId);
}

describe('eslint config', () => {
  it.each(['src/sample.js', 'src/sample.jsx'])('should give %s the browser globals and __APP_VERSION__', async (file) => {
    const { languageOptions } = await eslint.calculateConfigForFile(path.join(dashboardDir, file));
    expect(languageOptions.globals).toHaveProperty('window');
    expect(languageOptions.globals).toHaveProperty('document');
    expect(languageOptions.globals).toHaveProperty('__APP_VERSION__');
    expect(languageOptions.parserOptions.ecmaFeatures.jsx).toBe(true);
  });

  it('should accept browser globals and still report an unknown name', async () => {
    expect(await ruleIdsFor('window.title = __APP_VERSION__;\n')).toEqual([]);
    expect(await ruleIdsFor('window.title = notDefinedAnywhere;\n')).toEqual(['no-undef']);
  });

  it('should not call motion unused when it is only used as a <motion.div> tag', async () => {
    const code = "import { motion } from 'framer-motion';\nexport default function Sample() {\n  return <motion.div />;\n}\n";
    expect(await ruleIdsFor(code)).toEqual([]);
  });

  it('should keep the React rules as errors for files outside the baseline', async () => {
    const { rules } = await eslint.calculateConfigForFile(path.join(dashboardDir, 'src/sample.jsx'));
    expect(rules['react-hooks/refs'][0]).toBe(2);
    expect(rules['react-hooks/set-state-in-effect'][0]).toBe(2);
    expect(rules['react-refresh/only-export-components'][0]).toBe(2);
  });
});
