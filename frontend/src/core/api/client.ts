/**
 * The API client. Auth is a session cookie (`credentials: 'same-origin'`), so nothing here
 * stores a token. Vite proxies /api to the backend in development.
 */

import createClient from 'openapi-fetch';
import type { paths } from './types.gen';

/**
 * A failed response, carrying the HTTP status so a caller can tell a REFUSAL (4xx: nothing was
 * written) from an UNKNOWN outcome (5xx or a dropped connection: it may have committed).
 */
export class ApiError extends Error {
  // Declared explicitly: `erasableSyntaxOnly` bans constructor parameter properties.
  status: number;
  detail: string;

  constructor(status: number, detail: string) {
    super(`API error ${status}: ${detail}`);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

/** On these pages a 401 is an answer ("wrong password", "wrong 2FA code"), not an expired session. */
const AUTH_PAGES = /^\/(login|setup)$|^\/(invite|reset-password)\//;

/**
 * True when it navigated away. Outside the auth pages a 401 means the session is gone, so the
 * page goes to /login.
 */
function redirectOn401(status: number): boolean {
  if (status !== 401 || AUTH_PAGES.test(window.location.pathname)) return false;
  window.location.assign('/login');
  return true;
}

/**
 * A validation 422's `detail` is a list of `{loc, msg}`, so `detail` stays a string: one
 * `field: message` per entry, e.g. "value_cents: Input should be a valid integer". `loc` starts
 * with where the value came from (`body`, `query`, `path`), which a person doesn't need.
 */
function validationText(detail: unknown): string {
  if (!Array.isArray(detail)) return '';
  return detail
    .map((e: { loc?: unknown; msg?: unknown }) => {
      if (typeof e?.msg !== 'string') return '';
      const loc = Array.isArray(e.loc) ? e.loc : [];
      const field = loc.slice(['body', 'query', 'path'].includes(loc[0]) ? 1 : 0).join('.');
      return field ? `${field}: ${e.msg}` : e.msg;
    })
    .filter(Boolean)
    .join('; ');
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, { credentials: 'same-origin', ...init });
  // Never settle: the page is navigating away, and throwing would flash every caller's
  // "Couldn't save" state in the instant before it does.
  if (redirectOn401(res.status)) return new Promise<never>(() => {});
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (typeof body.detail === 'string' && body.detail) detail = body.detail;
      else detail = validationText(body.detail) || detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

type Method = 'get' | 'post' | 'patch' | 'put' | 'delete';
type Json<R> = R extends { content: { 'application/json': infer J } } ? J : never;
/** The body route P answers method M with: its 200/201/202 JSON, `void` for a 204, `never` when
 * no success is JSON (an image route), which leaves the route to the untyped form. */
export type Res<P extends keyof paths, M extends Method> = P extends keyof paths // one route at a time
  ? paths[P][M] extends { responses: infer R }
    ? Json<R[(200 | 201 | 202) & keyof R]> | (204 extends keyof R ? void : never)
    : never
  : never;
/** The routes that answer method M with JSON (or nothing). */
export type Route<M extends Method> = {
  [P in keyof paths]: [Res<P, M>] extends [never] ? never : P;
}[keyof paths];
/** Routes with no `{param}`, which may be passed as a literal. */
export type Plain<M extends Method> = Exclude<Route<M>, `${string}{${string}`>;
type ParamNames<P> = P extends `${string}{${infer Name}}${infer Tail}` ? Name | ParamNames<Tail> : never;
type NotARoute = {
  'Not a route for this method in types.gen.ts: build it with apiUrl(), or pass a type argument': never;
};
/** The untyped form's path: any runtime string, but not a literal or `ApiUrl` the typed form refused. */
export type Untyped<S extends string> = string extends S ? S : NotARoute;
declare const route: unique symbol;
export type ApiUrl<P extends keyof paths> = string & { readonly [route]: P };

/** Use a literal for a plain route, e.g. fetchJson('/api/core/jobs'). For parameters use
 * postJson(apiUrl('/api/core/jobs/{name}/run', { name })). Extra keys become query parameters. */
export function apiUrl<P extends keyof paths>(
  path: P,
  params: Record<ParamNames<P>, string | number> & Record<string, string | number | boolean | null | undefined>,
): ApiUrl<P> {
  const pathKeys = new Set<string>();
  const url = path.replace(/\{([^}]+)\}/g, (_, key: string) => {
    pathKeys.add(key);
    return encodeURIComponent(String(params[key]));
  });
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (!pathKeys.has(key) && value != null && value !== '') query.set(key, String(value));
  }
  const qs = query.toString(); // not query.size: Safari < 17 lacks it
  return (qs ? `${url}?${qs}` : url) as ApiUrl<P>;
}

export function fetchJson<P extends Route<'get'>>(
  path: Extract<P, Plain<'get'>> | ApiUrl<P>,
  signal?: AbortSignal,
): Promise<Res<P, 'get'>>;
export function fetchJson<T = unknown, S extends string = string>(
  path: S & Untyped<S>,
  signal?: AbortSignal,
): Promise<T>;
export function fetchJson(path: string, signal?: AbortSignal) {
  return request(path, { signal });
}

export function postJson<P extends Route<'post'>>(
  path: Extract<P, Plain<'post'>> | ApiUrl<P>,
  body?: unknown,
): Promise<Res<P, 'post'>>;
export function postJson<T = unknown, S extends string = string>(path: S & Untyped<S>, body?: unknown): Promise<T>;
export function postJson(path: string, body?: unknown) {
  return send('POST', path, body);
}

export function patchJson<P extends Route<'patch'>>(
  path: Extract<P, Plain<'patch'>> | ApiUrl<P>,
  body: unknown,
): Promise<Res<P, 'patch'>>;
export function patchJson<T = unknown, S extends string = string>(path: S & Untyped<S>, body: unknown): Promise<T>;
export function patchJson(path: string, body: unknown) {
  return send('PATCH', path, body);
}

export function putJson<P extends Route<'put'>>(
  path: Extract<P, Plain<'put'>> | ApiUrl<P>,
  body: unknown,
): Promise<Res<P, 'put'>>;
export function putJson<T = unknown, S extends string = string>(path: S & Untyped<S>, body: unknown): Promise<T>;
export function putJson(path: string, body: unknown) {
  return send('PUT', path, body);
}

/** DELETE; a few routes (push unsubscribe) take a JSON body, and a few answer with one. */
export function del<P extends Route<'delete'>>(
  path: Extract<P, Plain<'delete'>> | ApiUrl<P>,
  body?: unknown,
): Promise<Res<P, 'delete'>>;
export function del<T = void, S extends string = string>(path: S & Untyped<S>, body?: unknown): Promise<T>;
export function del(path: string, body?: unknown) {
  return body === undefined ? request(path, { method: 'DELETE' }) : send('DELETE', path, body);
}

/** Multipart POST; the browser sets the boundary, so no Content-Type header here. */
export function upload<P extends Route<'post'>>(
  path: Extract<P, Plain<'post'>> | ApiUrl<P>,
  form: FormData,
): Promise<Res<P, 'post'>>;
export function upload<T = unknown, S extends string = string>(path: S & Untyped<S>, form: FormData): Promise<T>;
export function upload(path: string, form: FormData) {
  return request(path, { method: 'POST', body: form });
}

/**
 * The typed client over the generated OpenAPI `paths` (`api.GET('/api/todos/...')`). It returns
 * `{ data, error }` rather than throwing, and shares the 401 redirect above.
 */
export const api = createClient<paths>({ credentials: 'same-origin' });
api.use({
  onResponse: ({ response }) => {
    redirectOn401(response.status);
  },
});
