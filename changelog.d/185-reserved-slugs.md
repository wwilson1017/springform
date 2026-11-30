### Fixed

- The app scaffold now rejects every reserved slug, including `reports`. Core also reserves
  `docs`, `redoc`, `register`, `authorize` and `token` as app slugs and MCP server prefixes:
  core's own routes already answered those paths, so an app there lost its page on reload. A fork
  with an app under one of these slugs no longer starts (`slug '<name>' is reserved`), and there is
  no supported way to rename an installed app: check your app slugs before upgrading, and open an
  issue upstream if one matches.
