/**
 * The modules outside src/apps that an app's code may import: the stable surface of core and
 * shared that forks build screens on. Changing or removing one of these breaks a fork's app,
 * so upstream treats them as published. The list only shrinks: a new import fails here, and an
 * entry no app imports any more fails upstream (a fork may drop an import or an app but cannot
 * edit this file). Adding to the list is an upstream change that says the module is now stable.
 */
import ts from 'typescript';
import { describe, expect, it } from 'vitest';

/** Paths under src, without extension. */
const CORE_FOR_APPS = new Set([
  'core/agent/AskAgentButton',
  'core/api/client',
  'core/api/types.gen',
  'core/api/useJson',
  'core/apps/types',
  'core/auth/AuthContext',
  'core/contacts/ContactPicker',
  'core/records/Attachments',
  'core/records/RecordServices',
  'core/records/Timeline',
  'core/settings/useWorkspace',
  'core/shell/Pages',
  'shared/LoadError',
  'shared/UserPicker',
  'shared/confirm',
  'shared/formatDate',
  'shared/icons',
  'shared/toast',
  'testing',
]);

const sources = import.meta.glob<string>('../../apps/**/*.{ts,tsx,mts,cts,js,jsx,mjs,cjs}', {
  query: '?raw',
  import: 'default',
  eager: true,
});
// Upstream has no FORK.md; a fork does (docs/agents/forks.md).
const isFork = Object.keys(import.meta.glob('../../../../FORK.md')).length > 0;

/**
 * Every module outside src/apps that `source` imports (static, re-export, side-effect, dynamic,
 * or an import.meta.glob pattern), as a path under src without extension. `file` is a path under
 * src, e.g. 'apps/crm/pages/Deals.tsx'.
 */
function nonAppImports(file: string, source: string): string[] {
  // The TypeScript parser, so import text inside comments and strings is not an import.
  const specs: string[] = [];
  const visit = (node: ts.Node) => {
    if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier)
      specs.push((node.moduleSpecifier as ts.StringLiteral).text);
    else if (ts.isCallExpression(node)) {
      const callee = node.expression.getText();
      const [arg] = node.arguments;
      if (node.expression.kind === ts.SyntaxKind.ImportKeyword && arg && ts.isStringLiteralLike(arg))
        specs.push(arg.text);
      else if (/^import\.meta\.glob\b/.test(callee) && arg) {
        const patterns = ts.isArrayLiteralExpression(arg) ? arg.elements : [arg];
        for (const p of patterns) if (ts.isStringLiteralLike(p)) specs.push(p.text.replace(/^!/, ''));
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true));
  const found = new Set<string>();
  for (const spec of specs) {
    let parts: string[];
    if (spec.startsWith('/'))
      parts = spec.slice(1).split('/'); // Vite resolves '/…' from the frontend root.
    else if (spec.startsWith('.')) {
      parts = ['src', ...file.split('/').slice(0, -1)];
      for (const seg of spec.split('/')) {
        if (seg === '..') parts.pop();
        else if (seg !== '.') parts.push(seg);
      }
    } else continue; // A package.
    if (parts[0] === 'src' && parts[1] !== 'apps')
      found.add(
        parts
          .slice(1)
          .join('/')
          .replace(/\.[cm]?[jt]sx?$/, ''),
      );
  }
  return [...found];
}

/** '../../apps/crm/x.ts' (relative to src/core/apps) -> 'apps/crm/x.ts' */
const underSrc = (key: string) => key.replace(/^\.\.\/\.\.\//, '');
const imported = Object.entries(sources).map(
  ([key, src]) => [underSrc(key), nonAppImports(underSrc(key), src)] as const,
);

describe('apps import only the published core modules', () => {
  it('no app imports a core or shared module outside CORE_FOR_APPS', () => {
    const violations = imported.flatMap(([file, mods]) =>
      mods
        .filter((m) => !CORE_FOR_APPS.has(m))
        .map(
          (m) =>
            `${file}: imports ${m}; apps may import outside src/apps only CORE_FOR_APPS (src/core/apps/appImports.test.ts)`,
        ),
    );
    // A fork's apps may import nothing from core; upstream's always do.
    expect(isFork || imported.some(([, mods]) => mods.length > 0), 'found no core imports in installed apps').toBe(
      true,
    );
    expect(violations).toEqual([]);
  });

  it('every CORE_FOR_APPS entry is still imported by an app', () => {
    const used = new Set(imported.flatMap(([, mods]) => mods));
    const gone = [...CORE_FOR_APPS].filter((m) => !used.has(m));
    // simplification: forks can drop an app or an import but cannot edit this list.
    expect(isFork ? [] : gone, 'delete these gone CORE_FOR_APPS entries').toEqual([]);
  });

  it('the scanner resolves every import shape and ignores own-app and package imports', () => {
    const file = 'apps/crm/pages/Deals.tsx';
    expect(
      nonAppImports(
        file,
        [
          "import { a } from '../../../core/api/client';",
          'export { b } from "../../../shared/toast";',
          "import '../../../core/theme/extra.css';",
          "const P = lazy(() => import('../../../core/pages/Guide'));",
          "const R = () => import(/* @vite-ignore */ '../../../core/pages/Jobs');",
          "const S = () =>\n  import(\n    // preload\n    '../../../core/pages/Backups'\n  );",
          "import /* side effect */ '../../../core/theme/base';",
          "export { e } from /* published */ '../../../shared/icons';",
          "const T = () => import /* preload */ ('../../../core/shell/Header');",
          'const Q = () => import(`../../../core/records/Timeline.tsx`);',
          "import { c } from '/src/core/shell/Layout';",
          "import { d } from '../../../testing';",
          'const g = import.meta' + ".glob('../../../core/*/nav.tsx');",
        ].join('\n'),
      ).sort(),
    ).toEqual(
      [
        'core/api/client',
        'shared/toast',
        'core/theme/extra.css',
        'core/pages/Guide',
        'core/pages/Jobs',
        'core/pages/Backups',
        'core/theme/base',
        'shared/icons',
        'core/shell/Header',
        'core/records/Timeline',
        'core/shell/Layout',
        'testing',
        'core/*/nav',
      ].sort(),
    );
    expect(
      nonAppImports(
        file,
        [
          "import { a } from '../api';",
          "import { b } from './DealCard';",
          "import { c } from '../../todos/api';",
          "import { useState } from 'react';",
          "import manifests from 'virtual:springform-apps';",
          "// Do not import '../../../core/shell/Layout' here.",
          'const msg = "import { x } from \'../../../core/shell/Layout\'";',
          'const tpl = `from "../../../core/shell/Layout"`;',
        ].join('\n'),
      ),
    ).toEqual([]);
  });

  it('the scanner parses a .ts file as TypeScript, not TSX', () => {
    // As TSX, the generic arrow below would open a JSX element and hide the import after it.
    const source =
      "const id = <T,>(x: T) => x;\nconst cast = <string>id('a');\nconst L = () => import('../../core/shell/Layout');";
    expect(nonAppImports('apps/crm/lazy.ts', source)).toEqual(['core/shell/Layout']);
  });
});
