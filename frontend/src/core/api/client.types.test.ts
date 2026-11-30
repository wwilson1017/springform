/**
 * Compile-time checks of the typed helpers; `npm run typecheck` compiles this file, so a check
 * that stops holding fails the type check. The refusals are asserted on the pieces the helpers'
 * signatures are built from: the typed form takes `Plain<M>` or `ApiUrl<Route<M>>`, and the
 * untyped form takes `S & Untyped<S>`, so a literal outside the first is refused by the second.
 */
import { expect, expectTypeOf, it } from 'vitest';
import {
  apiUrl,
  del,
  fetchJson,
  postJson,
  type ApiUrl,
  type Plain,
  type Res,
  type Route,
  type Untyped,
} from './client';
import type { paths } from './types.gen';
import { useJson } from './useJson';

// Typechecked, never called: it would issue requests.
function useRouteAssertions(name: string, runtimeUrl: string, flag: boolean) {
  // The typed form infers the response from the route.
  const jobs = useJson('/api/core/jobs');
  expectTypeOf(jobs.data?.[0].name).toEqualTypeOf<string | undefined>();
  expectTypeOf(postJson(apiUrl('/api/core/jobs/{name}/run', { name })))
    .resolves.toHaveProperty('started')
    .toEqualTypeOf<boolean>();
  expectTypeOf(del(apiUrl('/api/core/files/{file_id}', { file_id: 1 }))).resolves.toEqualTypeOf<void>();
  // A URL that is one of two routes answers with either route's body.
  const either = flag
    ? apiUrl('/api/core/files/{file_id}', { file_id: 1 })
    : apiUrl('/api/core/settings/{key}', { key: 'k' });
  expectTypeOf(del(either)).resolves.toEqualTypeOf<void | Res<'/api/core/settings/{key}', 'delete'>>();
  // A runtime string, or an explicit type argument, takes the untyped form.
  expectTypeOf(fetchJson(runtimeUrl)).resolves.toEqualTypeOf<unknown>();
  expectTypeOf(fetchJson<number>('/unlisted')).resolves.toEqualTypeOf<number>();
}
void useRouteAssertions;

it('refuses wrong routes, wrong methods and wrong fields at compile time', () => {
  // A field the route does not return.
  expectTypeOf<Res<'/api/core/jobs', 'get'>[number]>().not.toHaveProperty('started');
  // A misspelled route is not typed, and the untyped form refuses a literal.
  expectTypeOf<'/api/core/setings'>().not.toExtend<Plain<'put'>>();
  expectTypeOf<'/api/core/setings'>().not.toExtend<Untyped<'/api/core/setings'>>();
  expectTypeOf<string>().toExtend<Untyped<string>>();
  // A real route sent with a method it does not have, as a literal or an apiUrl.
  expectTypeOf<'/api/core/jobs'>().not.toExtend<Route<'post'>>();
  expectTypeOf<ApiUrl<'/api/core/jobs'>>().not.toExtend<Untyped<ApiUrl<'/api/core/jobs'>>>();
  // A raw template is not a literal route.
  expectTypeOf<'/api/core/jobs/{name}/run'>().not.toExtend<Plain<'post'>>();
  // apiUrl takes only a known template, with every path param.
  expectTypeOf<'/api/core/jobz/{name}/run'>().not.toExtend<keyof paths>();
  expectTypeOf<object>().not.toExtend<Parameters<typeof apiUrl<'/api/core/jobs/{name}/run'>>[1]>();
  expectTypeOf<{ name: string }>().toExtend<Parameters<typeof apiUrl<'/api/core/jobs/{name}/run'>>[1]>();
  expect(true).toBe(true);
});

it('encodes path and query values and omits empty query parameters', () => {
  expect(
    apiUrl('/api/core/jobs/{name}/run', {
      name: 'a/b c',
      q: 'x & y',
      limit: 0,
      active: false,
      a: '',
      b: null,
      c: undefined,
    }),
  ).toBe('/api/core/jobs/a%2Fb%20c/run?q=x+%26+y&limit=0&active=false');
  expect(apiUrl('/api/core/jobs/runs', { job: '' })).toBe('/api/core/jobs/runs');
});
