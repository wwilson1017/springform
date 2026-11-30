import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiUrl, del, fetchJson, postJson } from './client';

function stub(status: number, body?: unknown, pathname = '/example') {
  const assign = vi.fn();
  vi.stubGlobal('location', { pathname, assign });
  const fetchMock = vi.fn(async () => new Response(body === undefined ? null : JSON.stringify(body), { status }));
  vi.stubGlobal('fetch', fetchMock);
  return { assign, fetchMock };
}

afterEach(() => vi.unstubAllGlobals());

describe('client', () => {
  it('sends the session cookie and parses JSON', async () => {
    const { fetchMock } = stub(200, { id: 1 });
    expect(await postJson('/api/example/widgets', { name: 'a' })).toEqual({ id: 1 });
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/example/widgets',
      expect.objectContaining({
        credentials: 'same-origin',
        method: 'POST',
        body: '{"name":"a"}',
      }),
    );
  });

  it('redirects a 401 to /login and never settles', async () => {
    const { assign } = stub(401, { detail: 'not_signed_in' });
    const settled = vi.fn();
    fetchJson('/api/example/widgets').then(settled, settled);
    await vi.waitFor(() => expect(assign).toHaveBeenCalledWith('/login'));
    await new Promise((r) => setTimeout(r, 10));
    expect(settled).not.toHaveBeenCalled();
  });

  it('on the login page a 401 is an ApiError, not a redirect', async () => {
    const { assign } = stub(401, { detail: 'invalid_credentials' }, '/login');
    await expect(postJson('/api/auth/login', {})).rejects.toMatchObject({ status: 401, detail: 'invalid_credentials' });
    expect(assign).not.toHaveBeenCalled();
  });

  it('turns a FastAPI 422 array into field: message text, and maps 204 to undefined', async () => {
    stub(422, {
      detail: [
        { loc: ['body', 'value_cents'], msg: 'Input should be a valid integer', type: 'int_parsing' },
        { loc: ['body'], msg: 'Field required', type: 'missing' },
      ],
    });
    const err = await fetchJson<never>('/api/x').catch((e: ApiError) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.detail).toBe('value_cents: Input should be a valid integer; Field required');
    stub(422, { detail: [{ nonsense: true }] });
    const bare = await fetchJson<never>('/api/x').catch((e: ApiError) => e);
    expect(bare.detail).toBe('');
    stub(204);
    expect(await del(apiUrl('/api/core/files/{file_id}', { file_id: 1 }))).toBeUndefined();
  });
});
