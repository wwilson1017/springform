import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mockFetch } from '../../testing';
import { BatchConfirmCard } from './BatchConfirmCard';
import type { CardPart } from './chatModel';
import type { ToolPreview } from './types';
import { setAgentName } from './useAgentName';

beforeEach(() => setAgentName('Ada'));
afterEach(() => vi.unstubAllGlobals());

const preview = (name: string): ToolPreview => ({
  headline: `Mark the todo “${name}” done.`,
  fields: [{ name: 'id', label: 'Todo', kind: 'text', text: name, items: [], groups: [] }],
  records: [],
});

const member = (id: string, args: Record<string, unknown>, extra: Partial<CardPart> = {}): CardPart => ({
  kind: 'tool',
  tool: 'example_create_widget',
  toolUseId: id,
  args,
  status: 'pending',
  runId: 1,
  batch: 'k',
  confirm: { phase: 'pending' },
  ...extra,
});

describe('BatchConfirmCard', () => {
  it('gives each member a line by name with its values and outcome; the raw table is under Show details', () => {
    render(
      <BatchConfirmCard
        members={[
          member('a', { name: 'One', n: 1 }, { preview: preview('Order flour'), why: 'hides' }),
          member(
            'b',
            { name: 'Two', n: '1' },
            {
              preview: preview('Call the plumber'),
              why: 'hides',
              confirm: { phase: 'resolved', decision: 'approve', outcome: 'done' },
            },
          ),
        ]}
        onDecide={() => {}}
      />,
    );
    const card = screen.getByTestId('batch-confirm-card');
    expect(screen.getByText('Ada needs your OK · 2 changes')).toBeTruthy();
    expect(screen.getByText('Takes a record out of view')).toBeTruthy();
    const lines = within(card).getAllByRole('listitem');
    expect(lines[0].textContent).toContain('Mark the todo “Order flour” done.');
    expect(lines[0].textContent).toContain('Waiting');
    expect(lines[1].textContent).toContain('Mark the todo “Call the plumber” done.');
    expect(lines[1].textContent).toContain('Saved.');
    const details = card.querySelector('details')!;
    expect(details.open).toBe(false);
    expect(within(details).getByText('example_create_widget')).toBeTruthy();
    // JSON, so "1" and 1 read differently
    for (const text of ['"One"', '"Two"', '1', '"1"']) expect(within(details).getByText(text)).toBeTruthy();
    expect(screen.queryByRole('checkbox')).toBeNull(); // no member offered Always allow
  });

  it('puts the reason on each line when the members ask for different reasons', () => {
    render(
      <BatchConfirmCard
        members={[
          member('a', { id: 1 }, { preview: preview('A'), why: 'hides' }),
          member('b', { id: 2 }, { preview: preview('B'), why: 'shared' }),
        ]}
        onDecide={() => {}}
      />,
    );
    const lines = within(screen.getByTestId('batch-confirm-card')).getAllByRole('listitem');
    expect(within(lines[0]).getByText('Takes a record out of view')).toBeTruthy();
    expect(within(lines[1]).getByText('Changes shared data')).toBeTruthy();
  });

  it('keeps Approve all disabled until every change list has loaded', async () => {
    const list = (id: number) => ({
      tool_run_id: id,
      status: 'staged',
      rows: [
        {
          entity_type: 'todos.item',
          entity_id: id,
          title: `Todo ${id}`,
          field: 'status',
          label: 'Status',
          old: 'next_action',
          new: 'done',
          old_text: 'next action',
          new_text: 'done',
        },
      ],
      notes: [],
      hidden: 0,
      reverted: null,
      skipped: [],
    });
    mockFetch({
      'GET /api/agent/change-lists/1': { body: list(1) },
      'GET /api/agent/change-lists/2': { body: list(2) },
    });
    render(
      <BatchConfirmCard
        members={[
          member('a', { id: 1 }, { runId: 1, changeList: true, preview: preview('A') }),
          member('b', { id: 2 }, { runId: 2, changeList: true, preview: preview('B') }),
        ]}
        onDecide={() => {}}
      />,
    );
    const approve = screen.getByRole('button', { name: 'Approve all 2' }) as HTMLButtonElement;
    expect(approve.disabled).toBe(true);
    await waitFor(() => expect(approve.disabled).toBe(false));
    expect(screen.getAllByText('1 change on 1 record')).toHaveLength(2);
  });

  it('warns to check carefully in a chat that read outside content', () => {
    render(
      <BatchConfirmCard
        members={[
          member('a', { id: 1 }, { why: 'outside_content' }),
          member('b', { id: 2 }, { why: 'outside_content' }),
        ]}
        onDecide={() => {}}
      />,
    );
    expect(screen.getByText('Check this one carefully.')).toBeTruthy();
  });

  it('Approve all decides each pending member in order, and skips one already decided', async () => {
    const onDecide = vi.fn(async () => {});
    render(
      <BatchConfirmCard
        members={[
          member('a', { name: 'One' }, { canAlwaysAllow: true }),
          member('b', { name: 'Two' }, { canAlwaysAllow: true }),
          member(
            'c',
            { name: 'Three' },
            {
              canAlwaysAllow: true,
              confirm: { phase: 'resolved', decision: 'approve', outcome: 'stale' },
            },
          ),
        ]}
        onDecide={onDecide}
      />,
    );
    expect(screen.getByText('Nothing ran: the app was updated after Ada suggested this. Ask again.')).toBeTruthy();
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: 'Approve all 2' }));
    await waitFor(() => expect(onDecide).toHaveBeenCalledTimes(2));
    expect(onDecide.mock.calls).toEqual([
      ['a', 'approve', { alwaysAllow: true }],
      ['b', 'approve', { alwaysAllow: true }],
    ]);
  });

  it('shows a member whose request failed as still waiting, with the failure', () => {
    render(
      <BatchConfirmCard
        members={[
          member('a', { name: 'One' }, { confirm: { phase: 'pending', failure: 'Could not reach the server.' } }),
          member('b', { name: 'Two' }, { confirm: { phase: 'resolved', decision: 'approve', outcome: 'done' } }),
        ]}
        onDecide={() => {}}
      />,
    );
    expect(screen.getByText('Could not reach the server.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Approve all 1' })).toBeTruthy();
  });

  it('Deny all sends the reason with each', async () => {
    const onDecide = vi.fn();
    render(
      <BatchConfirmCard members={[member('a', { name: 'One' }), member('b', { name: 'Two' })]} onDecide={onDecide} />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Say no and tell Ada why…' }));
    fireEvent.change(screen.getByLabelText('Reason for denying (optional)'), { target: { value: 'No' } });
    fireEvent.click(screen.getByRole('button', { name: 'Deny all' }));
    await waitFor(() => expect(onDecide).toHaveBeenCalledTimes(2));
    expect(onDecide).toHaveBeenLastCalledWith('b', 'deny', { reason: 'No' });
  });
});
