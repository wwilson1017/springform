/**
 * The hard line "core never imports app code" (AGENTS.md), for the frontend: nothing under
 * src/core or src/shared imports from src/apps/<slug>/. The one way in is discovery, the
 * import.meta.glob calls in registry.ts (and the contract test that checks what they find).
 */
import { describe, expect, it } from 'vitest';

/** Files that may glob src/apps, keyed as paths under src. */
const DISCOVERY = new Set(['core/apps/registry.ts', 'core/apps/contract.test.ts']);

const sources = import.meta.glob<string>(['../**/*.{ts,tsx}', '../../shared/**/*.{ts,tsx}', '!./boundary.test.ts'], {
  query: '?raw',
  import: 'default',
  eager: true,
});

/** Resolve a relative path against `dir` (segments under src); null when it leaves src. */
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
  const dir = file.split('/').slice(0, -1);
  const specs = [...source.matchAll(/(?:\bfrom\s*|\bimport\s*\(?\s*)['"]([^'"]+)['"]/g)].map((m) => m[1]);
  if (!DISCOVERY.has(file)) {
    for (const call of source.matchAll(/import\.meta\.glob\b[^(]*\(\s*(\[[^\]]*\]|'[^']*'|"[^"]*"|`[^`]*`)/g)) {
      specs.push(...[...call[1].matchAll(/['"`]!?([^'"`]+)['"`]/g)].map((m) => m[1]));
    }
  }
  return specs.filter((spec) => {
    if (!spec.startsWith('.')) return false;
    const parts = resolve(dir, spec);
    return parts !== null && parts[0] === 'apps' && parts.length > 1;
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
      // Split so Vite does not take the string for a real glob call.
      'const g = import.meta' + ".glob('../../apps/*/contributions.ts');",
    ];
    for (const line of bad) expect(coreAppImports('core/shell/Layout.tsx', line)).toHaveLength(1);
    const clean = [
      "import { apps } from '../apps/registry';",
      "import { useCoreApps } from '../apps/CoreAppsContext';",
      "import manifests from 'virtual:springform-apps';",
      'const g = import.meta' + ".glob('../*/nav.tsx');",
    ].join('\n');
    expect(coreAppImports('core/shell/Layout.tsx', clean)).toEqual([]);
    expect(coreAppImports('core/apps/registry.ts', bad[4])).toEqual([]);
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
