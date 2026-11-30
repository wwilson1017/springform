### Changed

- Frontend API helpers (`fetchJson`, `postJson`, `patchJson`, `putJson`, `del`, `upload`, `useJson`) read the response type from the route in `types.gen.ts`: pass the route itself, or build one with ids or a query string with `apiUrl()`. A misspelled route or a route sent with the wrong method now fails the type check, and a test stops new hand-typed calls.
