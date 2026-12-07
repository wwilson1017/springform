import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ToolPart } from './chatModel';
import type { ConfirmState } from './confirmState';
import { ToolConfirmCard } from './ToolConfirmCard';
import type { PreviewField, ToolPreview } from './types';
import { setAgentName } from './useAgentName';

beforeEach(() => setAgentName('Ada'));

const text = (name: string, label: string, value: string): PreviewField => ({
  name,
  label,
  kind: 'text',
  text: value,
  items: [],
  groups: [],
});

const PREVIEW: ToolPreview = {
  headline: 'Add this widget.',
  fields: [text('name', 'Name', 'Gizmo'), text('person_id', 'Person', 'Pat Example')],
  records: [],
};

const part = (extra: Partial<ToolPart> = {}): ToolPart & { confirm: ConfirmState } => ({
  kind: 'tool',
  tool: 'example_create_widget',
  toolUseId: 'u1',
  args: { name: 'Gizmo', person_id: 41 },
  status: 'pending',
  runId: 9,
  preview: PREVIEW,
  why: 'shared',
  confirm: { phase: 'pending' },
  ...extra,
});

const card = () => screen.getByTestId('tool-confirm-card');
const details = () => card().querySelector('details')!;

describe('ToolConfirmCard', () => {
  it('opens with the sentence, the reason and every labelled value; the tool and raw call are under Show details', () => {
    render(<ToolConfirmCard part={part()} onDecide={() => {}} />);
    expect(screen.getByText('Ada needs your OK')).toBeTruthy();
    expect(screen.getByText('Changes shared data')).toBeTruthy();
    expect(screen.getByText('Add this widget.')).toBeTruthy();
    expect(screen.getByText('Name').nextSibling?.textContent).toBe('Gizmo');
    expect(screen.getByText('Person').nextSibling?.textContent).toBe('Pat Example');
    expect(details().open).toBe(false);
    expect(within(details()).getByText('example_create_widget')).toBeTruthy();
    expect(details().querySelector('pre')?.textContent).toBe(JSON.stringify({ name: 'Gizmo', person_id: 41 }, null, 2));
    // The tool name and the id are nowhere outside the fold.
    const outside = card().cloneNode(true) as HTMLElement;
    outside.querySelector('details')!.remove();
    expect(outside.textContent).not.toContain('example_create_widget');
    expect(outside.textContent).not.toContain('41');
  });

  it('shows list, Markdown (as its literal source) and nested values in full', () => {
    const long = 'word '.repeat(400).trim();
    const hidden = 'Visible.\n\n[x]: https://example.com "hidden when rendered"';
    const preview: ToolPreview = {
      headline: 'Add these todos.',
      fields: [
        { ...text('tags', 'Tags', ''), kind: 'list', items: ['one', 'two'] },
        { ...text('notes', 'Notes', hidden), kind: 'markdown' },
        {
          ...text('todos', 'Todos', ''),
          kind: 'group',
          groups: [[text('title', 'Title', 'First')], [text('title', 'Title', long)]],
        },
      ],
      records: [],
    };
    render(<ToolConfirmCard part={part({ preview })} onDecide={() => {}} />);
    expect(screen.getByText('one')).toBeTruthy();
    expect(screen.getByText('two')).toBeTruthy();
    expect(screen.getByText('Notes').nextSibling?.textContent).toBe(hidden);
    expect(screen.queryByRole('heading')).toBeNull();
    expect(screen.getByText('First')).toBeTruthy();
    expect(screen.getByText(long)).toBeTruthy(); // never shortened
    expect(screen.getByText('2.')).toBeTruthy();
  });

  it('warns to check carefully only in a chat that read outside content', () => {
    const { rerender } = render(<ToolConfirmCard part={part()} onDecide={() => {}} />);
    expect(screen.queryByText('Check this one carefully.')).toBeNull();
    rerender(<ToolConfirmCard part={part({ why: 'outside_content' })} onDecide={() => {}} />);
    expect(screen.getByText('This chat read outside content')).toBeTruthy();
    expect(screen.getByText('Check this one carefully.').parentElement?.textContent).toContain(
      'Earlier in this chat Ada read outside content',
    );
  });

  it('offers "Don\'t ask me again" only when the server said it may', () => {
    const { rerender } = render(<ToolConfirmCard part={part()} onDecide={() => {}} />);
    expect(screen.queryByRole('checkbox')).toBeNull();
    rerender(<ToolConfirmCard part={part({ canAlwaysAllow: true })} onDecide={() => {}} />);
    expect(screen.getByRole('checkbox', { name: /Don't ask me again for this kind of change/ })).toBeTruthy();
    expect(screen.getByText(/In your chats with Ada only/)).toBeTruthy();
  });

  it('sends the ticked box with Approve, and the reason typed behind its link with Deny', () => {
    const onDecide = vi.fn();
    render(<ToolConfirmCard part={part({ canAlwaysAllow: true })} onDecide={onDecide} />);
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    expect(onDecide).toHaveBeenLastCalledWith('approve', { alwaysAllow: true });
    expect(screen.queryByLabelText('Reason for denying (optional)')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Say no and tell Ada why…' }));
    fireEvent.change(screen.getByLabelText('Reason for denying (optional)'), { target: { value: 'Wrong one' } });
    fireEvent.click(screen.getByRole('button', { name: 'Deny' }));
    expect(onDecide).toHaveBeenLastCalledWith('deny', { reason: 'Wrong one' });
  });

  it('draws core_request_file as the issue it becomes, and still lists a field it does not place', () => {
    const preview: ToolPreview = {
      headline: "Send this request to your app's developers on GitHub.",
      fields: [
        text('title', 'Title', 'Show the close date on the deal list'),
        text('app', 'App', 'crm'),
        text('kind', 'Kind', 'feature'),
        { ...text('description', 'Description', '## Use case\n\nI plan my week from the list.'), kind: 'markdown' },
        { ...text('open_questions', 'Open questions', ''), kind: 'list', items: ['Highlight past dates?'] },
        text('priority', 'Priority', 'high'),
      ],
      records: [],
    };
    render(<ToolConfirmCard part={part({ tool: 'core_request_file', preview, why: 'outside' })} onDecide={() => {}} />);
    expect(screen.getByText('Show the close date on the deal list')).toBeTruthy();
    expect(screen.getByText('Kind: feature')).toBeTruthy();
    expect(screen.getByText('App: crm')).toBeTruthy();
    expect(screen.getByText(/## Use case/).textContent).toBe('## Use case\n\nI plan my week from the list.');
    expect(screen.getByText('Still to decide')).toBeTruthy();
    expect(screen.getByText('Highlight past dates?')).toBeTruthy();
    expect(
      screen.getByText(
        /Added for you when it's sent: your name \(your sign-in email if you have no name set\), “via Ada” and/,
      ),
    ).toBeTruthy();
    expect(screen.getByText('Priority').nextSibling?.textContent).toBe('high');
    expect(screen.getByText('Goes outside the app')).toBeTruthy();
  });

  it('lists a core_request_file field of an unexpected shape instead of drawing it blank', () => {
    const preview: ToolPreview = {
      headline: "Send this request to your app's developers on GitHub.",
      fields: [
        text('title', 'Title', 'A title'),
        { ...text('description', 'Description', ''), kind: 'group', groups: [[text('secret', 'Secret', 'Sent too')]] },
      ],
      records: [],
    };
    render(<ToolConfirmCard part={part({ tool: 'core_request_file', preview })} onDecide={() => {}} />);
    expect(screen.getByText('Description')).toBeTruthy();
    expect(screen.getByText('Secret').nextSibling?.textContent).toBe('Sent too');
  });

  it('without a preview shows the summary and the raw call, open', () => {
    render(<ToolConfirmCard part={part({ preview: undefined, summary: 'Create this widget.' })} onDecide={() => {}} />);
    expect(screen.getByText('Create this widget.')).toBeTruthy();
    expect(details().open).toBe(true);
    expect(details().querySelector('pre')?.textContent).toContain('"name": "Gizmo"');
  });

  it('says what happened in plain words, with a link to the saved record', () => {
    const resolved = (confirm: ConfirmState, extra: Partial<ToolPart> = {}) =>
      render(
        <MemoryRouter>
          <ToolConfirmCard part={part({ confirm, ...extra })} onDecide={() => {}} />
        </MemoryRouter>,
      );
    const cases: Array<[ConfirmState, string, string]> = [
      [
        {
          phase: 'resolved',
          decision: 'approve',
          outcome: 'done',
          result: { id: 3 },
          record: { title: 'Gizmo', url: '/example/widgets/3' },
        },
        'Done',
        'Saved.',
      ],
      [
        { phase: 'resolved', decision: 'approve', outcome: 'error', error: 'name taken' },
        "That didn't work",
        "That didn't work. Nothing was changed: name taken",
      ],
      [
        { phase: 'resolved', decision: 'approve', outcome: 'uncertain', error: 'timed out' },
        'Not sure it happened',
        'Not sure it happened (timed out). Check before asking Ada again.',
      ],
      [{ phase: 'resolved', decision: 'deny', outcome: 'denied' }, 'You said no', 'Nothing was changed.'],
      [
        { phase: 'resolved', decision: 'approve', outcome: 'stale' },
        'Nothing ran',
        'Nothing ran: the app was updated after Ada suggested this. Ask again.',
      ],
    ];
    for (const [confirm, title, outcome] of cases) {
      const { unmount } = resolved(confirm);
      expect(screen.getByText(title)).toBeTruthy();
      expect(screen.getByText(outcome, { exact: false })).toBeTruthy();
      expect(screen.queryByRole('button', { name: 'Approve' })).toBeNull();
      expect(screen.queryByText('Changes shared data')).toBeNull();
      expect(details().open).toBe(false);
      if (confirm.phase === 'resolved' && confirm.outcome === 'done') {
        expect(screen.getByRole('link', { name: 'Open Gizmo' }).getAttribute('href')).toBe('/example/widgets/3');
        expect(within(details()).getByText('What came back:')).toBeTruthy();
      }
      if (confirm.phase === 'resolved' && confirm.error)
        expect(within(details()).getByText(confirm.error)).toBeTruthy();
      unmount();
    }
  });

  it('a done that saved nothing new links the existing record; a tainted read says Done', () => {
    const confirm: ConfirmState = {
      phase: 'resolved',
      decision: 'approve',
      outcome: 'done',
      result: { created: false, reason: 'An organization with this name already exists.' },
      record: { title: 'Example Bakery', url: '/contacts/organizations/2' },
    };
    const { unmount } = render(
      <MemoryRouter>
        <ToolConfirmCard part={part({ confirm })} onDecide={() => {}} />
      </MemoryRouter>,
    );
    expect(screen.getByText(/Nothing new was saved: An organization with this name already exists\./)).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Open the existing record: Example Bakery' })).toBeTruthy();
    unmount();
    const done: ConfirmState = { phase: 'resolved', decision: 'approve', outcome: 'done', result: {} };
    render(<ToolConfirmCard part={part({ confirm: done, why: 'outside_content' })} onDecide={() => {}} />);
    expect(screen.getByText('Done.')).toBeTruthy();
  });

  it('a deny says what the agent was told', () => {
    const onDecide = vi.fn();
    const { rerender } = render(<ToolConfirmCard part={part()} onDecide={onDecide} />);
    fireEvent.click(screen.getByRole('button', { name: 'Say no and tell Ada why…' }));
    fireEvent.change(screen.getByLabelText('Reason for denying (optional)'), { target: { value: ' Wrong one ' } });
    rerender(
      <ToolConfirmCard
        part={part({ confirm: { phase: 'resolved', decision: 'deny', outcome: 'denied' } })}
        onDecide={onDecide}
      />,
    );
    expect(screen.getByText('Nothing was changed. Ada was told: “Wrong one”')).toBeTruthy();
  });
});
