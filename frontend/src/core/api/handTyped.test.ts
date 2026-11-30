import ts from 'typescript';
import { describe, expect, it } from 'vitest';

const helpers = new Set(['fetchJson', 'postJson', 'patchJson', 'putJson', 'del', 'upload', 'useJson']);
const sources = import.meta.glob<string>(
  ['/src/**/*.{ts,tsx}', '!/src/**/*.test.{ts,tsx}', '!/src/core/api/types.gen.ts'],
  {
    query: '?raw',
    import: 'default',
    eager: true,
  },
);
const isFork = Object.keys(import.meta.glob('../../../../FORK.md')).length > 0;

function handTypedCalls(source: string, file = 'sample.tsx') {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
  const calls: { line: number; text: string }[] = [];
  function visit(node: ts.Node) {
    if (ts.isCallExpression(node) && node.typeArguments?.length) {
      const callee = ts.isPropertyAccessExpression(node.expression) ? node.expression.name : node.expression;
      if (ts.isIdentifier(callee) && helpers.has(callee.text)) {
        calls.push({ line: tree.getLineAndCharacterOfPosition(node.getStart()).line + 1, text: node.getText() });
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(tree);
  return calls;
}

const HAND_TYPED: Record<string, number> = {
  'apps/crm/DealsPanel.tsx': 2,
  'apps/crm/SettingsCard.tsx': 1,
  'apps/crm/api.ts': 17,
  'apps/crm/components/StageCriteriaEditor.tsx': 1,
  'apps/crm/components/TouchEvidence.tsx': 1,
  'apps/crm/pages/AnalyticsPage.tsx': 2,
  'apps/crm/pages/DashboardPage.tsx': 3,
  'apps/crm/pages/PipelinePage.tsx': 3,
  'apps/crm/pages/StalePage.tsx': 1,
  'apps/crm/pages/TodayPage.tsx': 1,
  'apps/crm/pages/TouchDetailPage.tsx': 1,
  'apps/crm/pages/TouchesPage.tsx': 1,
  'apps/example/PersonPanel.tsx': 1,
  'apps/example/WidgetPage.tsx': 1,
  'apps/example/WidgetsPage.tsx': 1,
  'apps/example/api.ts': 3,
  'apps/todos/ItemPage.tsx': 1,
  'apps/todos/api.ts': 20,
  'core/agent/AgentsCard.tsx': 2,
  'core/agent/ChangeListView.tsx': 2,
  'core/agent/CheckinsPanel.tsx': 1,
  'core/agent/MemoryCard.tsx': 4,
  'core/agent/NightlyCard.tsx': 2,
  'core/agent/ProvidersCard.tsx': 3,
  'core/agent/SavedApprovalsCard.tsx': 1,
  'core/agent/SkillsCard.tsx': 4,
  'core/agent/UsageCard.tsx': 3,
  'core/agent/WebCard.tsx': 2,
  'core/agent/WhiskPage.tsx': 1,
  'core/agent/useAgentChat.ts': 4,
  'core/agent/useAgentName.ts': 1,
  'core/agent/useConversations.ts': 2,
  'core/api/useJson.ts': 1,
  'core/apps/CoreAppsContext.tsx': 1,
  'core/auth/GoogleConfigCard.tsx': 3,
  'core/auth/InvitePage.tsx': 2,
  'core/auth/LoginPage.tsx': 3,
  'core/auth/ResetPasswordPage.tsx': 1,
  'core/auth/SecurityCard.tsx': 2,
  'core/auth/TwoFactor.tsx': 3,
  'core/auth/UsersCard.tsx': 6,
  'core/backups/BackupsPage.tsx': 2,
  'core/backups/KeyPanel.tsx': 2,
  'core/backups/OffsitePanel.tsx': 1,
  'core/backups/OffsiteWarning.tsx': 1,
  'core/contacts/DetailPage.tsx': 1,
  'core/contacts/DuplicatesPanel.tsx': 1,
  'core/contacts/ListPage.tsx': 2,
  'core/contacts/api.ts': 6,
  'core/gtd/GtdCard.tsx': 6,
  'core/integrations/GitHubCard.tsx': 3,
  'core/integrations/SheetPreviewDrawer.tsx': 1,
  'core/integrations/SheetRow.tsx': 1,
  'core/integrations/SheetsCard.tsx': 3,
  'core/mcp/McpLinksCard.tsx': 2,
  'core/mcp_servers/McpServersCard.tsx': 5,
  'core/pages/ChangeLog.tsx': 3,
  'core/pages/Guide.tsx': 3,
  'core/pages/Requests.tsx': 4,
  'core/records/Attachments.tsx': 2,
  'core/records/CustomFieldSettings.tsx': 2,
  'core/records/CustomFields.tsx': 3,
  'core/records/NoteComposer.tsx': 1,
  'core/records/NotificationBell.tsx': 2,
  'core/records/NotificationsPage.tsx': 1,
  'core/records/ReminderForm.tsx': 2,
  'core/records/RemindersPage.tsx': 1,
  'core/records/RemindersPanel.tsx': 1,
  'core/records/ReportsPage.tsx': 2,
  'core/records/SavedViewBar.tsx': 2,
  'core/records/Timeline.tsx': 3,
  'core/records/TopicReminders.tsx': 1,
  'core/records/push.ts': 1,
  'core/records/useMentionPicker.ts': 1,
  'core/settings/AppsCard.tsx': 5,
  'core/settings/ExportCard.tsx': 1,
  'core/settings/FilesCard.tsx': 2,
  'core/settings/SignupCard.tsx': 2,
  'core/settings/WorkspaceCard.tsx': 1,
  'core/settings/useWorkspace.ts': 1,
  'core/shell/Launcher.tsx': 2,
  'shared/users.ts': 1,
};

/** What differs between the hand-typed calls in `files` and `baseline`; a fork checks only core and shared. */
function ratchetProblems(files: Map<string, string>, baseline: Record<string, number>, fork: boolean) {
  const problems: string[] = [];
  for (const file of new Set([...files.keys(), ...Object.keys(baseline)])) {
    if (fork && !/^(core|shared)\//.test(file)) continue;
    const calls = handTypedCalls(files.get(file) ?? '', file);
    const expected = baseline[file] ?? 0;
    if (calls.length > expected) {
      problems.push(
        `${file}: expected ${expected}, found ${calls.length}. Use useJson('/api/core/jobs') or apiUrl('/api/x/{id}', { id }).`,
        ...calls.map(({ line, text }) => `${file}:${line} ${text}`),
      );
    } else if (calls.length < expected) {
      problems.push(
        calls.length ? `Lower the baseline to '${file}': ${calls.length},` : `Remove '${file}' from HAND_TYPED.`,
      );
    }
  }
  return problems;
}

describe('hand-typed API calls', () => {
  it('counts generic calls and ignores inferred calls and comments', () => {
    const source = [
      "client.fetchJson<Result>('/legacy');",
      "useJson('/api/core/jobs');",
      "// fetchJson<Fake>('/comment');",
    ].join('\n');
    expect(handTypedCalls(source)).toEqual([{ line: 1, text: "client.fetchJson<Result>('/legacy')" }]);
  });

  it('flags a new hand-typed call and a stale baseline, and passes an exact match', () => {
    const one = "useJson<A>('/a');";
    expect(ratchetProblems(new Map([['core/x.ts', one]]), { 'core/x.ts': 1 }, false)).toEqual([]);
    expect(ratchetProblems(new Map([['core/x.ts', one + one]]), { 'core/x.ts': 1 }, false)[0]).toMatch(
      /expected 1, found 2/,
    );
    expect(ratchetProblems(new Map([['apps/y/z.ts', one]]), {}, false)[0]).toMatch(/expected 0, found 1/);
    expect(ratchetProblems(new Map([['core/x.ts', '']]), { 'core/x.ts': 1 }, false)).toEqual([
      "Remove 'core/x.ts' from HAND_TYPED.",
    ]);
    // A fork's own app code is the fork's call.
    expect(ratchetProblems(new Map([['apps/y/z.ts', one]]), {}, true)).toEqual([]);
  });

  it('matches the remaining count in each source file', () => {
    const files = new Map(Object.entries(sources).map(([key, source]) => [key.slice('/src/'.length), source]));
    expect(files.has('core/api/client.ts')).toBe(true);
    expect(files.has('core/pages/Jobs.tsx')).toBe(true);
    expect(files.size).toBeGreaterThan(50);
    expect(ratchetProblems(files, HAND_TYPED, isFork)).toEqual([]);
  });
});
