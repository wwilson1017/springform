/**
 * The hard line "core never imports app code" (AGENTS.md), for the frontend: nothing under
 * src/core or src/shared imports from src/apps/<slug>/. The one way in is discovery, the
 * import.meta.glob calls in registry.ts (and the contract test that checks what they find), plus
 * appImports.test.ts, which reads app sources to check which core modules they import.
 */
import { describe, expect, it } from 'vitest';

/** The discovery globs, exactly, by the file (a path under src) that may hold them. */
const DISCOVERY: Record<string, string[]> = {
  'core/api/handTyped.test.ts': ['/src/**/*.{ts,tsx}', '/src/**/*.test.{ts,tsx}'],
  'core/apps/registry.ts': ['../../apps/*/contributions.ts', '../../apps/*/index.tsx'],
  'core/apps/contract.test.ts': ['../../apps/*/contributions.ts', '../../apps/*/index.tsx', '../../apps/**/*.{ts,tsx}'],
  'core/apps/appImports.test.ts': ['../../apps/**/*.{ts,tsx,mts,cts,js,jsx,mjs,cjs}'],
};

// Literal patterns only: Vite rejects a glob built from a variable.
const sources = import.meta.glob<string>(
  [
    '../**/*.{ts,tsx,mts,cts,js,jsx,mjs,cjs}',
    '../../shared/**/*.{ts,tsx,mts,cts,js,jsx,mjs,cjs}',
    '!./boundary.test.ts',
  ],
  {
    query: '?raw',
    import: 'default',
    eager: true,
  },
);

/** Resolve a relative path against `dir` (segments under the frontend root); null when it leaves the root. */
function resolve(dir: string[], spec: string): string[] | null {
  const parts = [...dir];
  for (const seg of spec.split('/')) {
    if (seg === '..') {
      if (!parts.length) return null;
      parts.pop();
    } else if (seg !== '.') parts.push(seg);
  }
  return parts;
}

/** Every import specifier (static, re-export, side-effect, dynamic) and glob pattern in `source`
 * that lands in src/apps/<slug>/. `file` is a path under src, e.g. 'core/shell/Layout.tsx'. */
function coreAppImports(file: string, source: string): string[] {
  const dir = ['src', ...file.split('/').slice(0, -1)];
  const specs = [
    ...source.matchAll(/(?:\bfrom\s*|\bimport\s*(?:\(\s*(?:\/\*[\s\S]*?\*\/\s*)*)?)(['"`])([^'"`]+)\1/g),
  ].map((m) => m[2]);
  const allowed = DISCOVERY[file] ?? [];
  for (const call of source.matchAll(/import\.meta\.glob\b[^(]*\(\s*(\[[^\]]*\]|'[^']*'|"[^"]*"|`[^`]*`)/g)) {
    const patterns = [...call[1].matchAll(/['"`]!?([^'"`]+)['"`]/g)].map((m) => m[1]);
    specs.push(...patterns.filter((p) => !allowed.includes(p)));
  }
  return specs.filter((spec) => {
    // Vite resolves '/…' from the frontend root.
    const parts = spec.startsWith('/') ? resolve([], spec.slice(1)) : spec.startsWith('.') ? resolve(dir, spec) : null;
    // A wildcard in src's first level ('src/*/crm/…') could match an app folder too.
    return (
      parts !== null && parts[0] === 'src' && (parts[1] === 'apps' || /[*?{[]/.test(parts[1] ?? '')) && parts.length > 2
    );
  });
}

/** '../shell/Layout.tsx' (relative to src/core/apps) -> 'core/shell/Layout.tsx' */
const underSrc = (key: string) => (resolve(['core', 'apps'], key) ?? []).join('/');

describe('core never imports an app', () => {
  it('flags a made-up violation and passes a clean file', () => {
    const bad = [
      "import { x } from '../../apps/crm/api';",
      "export * from '../../apps/todos/types';",
      "import '../../apps/crm/style.css';",
      "const m = () => import('../../apps/crm/index');",
      'const t = () => import(`../../apps/crm/index.tsx`);',
      "import { y } from '/src/apps/crm/api';",
      "const r = () => import('../../../src/apps/crm/index.tsx');",
      "const v = () => import(/* @vite-ignore */ '../../apps/crm/index.tsx');",
      // Split so Vite does not take the string for a real glob call.
      'const g = import.meta' + ".glob('../../apps/*/contributions.ts');",
      'const h = import.meta' + ".glob(['/src/apps/crm/index.tsx']);",
      'const w = import.meta' + ".glob('../../*/crm/index.tsx');",
    ];
    for (const line of bad) expect(coreAppImports('core/shell/Layout.tsx', line)).toHaveLength(1);
    const clean = [
      "import { apps } from '../apps/registry';",
      "import { useCoreApps } from '../apps/CoreAppsContext';",
      "import manifests from 'virtual:springform-apps';",
      'const g = import.meta' + ".glob('../*/nav.tsx');",
    ].join('\n');
    expect(coreAppImports('core/shell/Layout.tsx', clean)).toEqual([]);
    // The registry may hold the discovery globs, and no other glob into an app.
    expect(coreAppImports('core/apps/registry.ts', bad.find((l) => l.includes('contributions')) ?? '')).toEqual([]);
    const oneApp = 'const c = import.meta' + ".glob('../../apps/crm/index.tsx', { eager: true });";
    expect(coreAppImports('core/apps/registry.ts', oneApp)).toEqual(['../../apps/crm/index.tsx']);
  });

  it('holds for every file under src/core and src/shared', () => {
    const files = Object.keys(sources).map(underSrc);
    expect(files).toContain('core/apps/registry.ts');
    expect(files).toContain('shared/confirm.ts');
    const found = Object.entries(sources).flatMap(([key, src]) =>
      coreAppImports(underSrc(key), src).map((spec) => `${underSrc(key)}: ${spec}`),
    );
    expect(found).toEqual([]);
  });
});
