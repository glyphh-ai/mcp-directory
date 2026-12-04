# MCP directory

An open directory of public [MCP](https://modelcontextprotocol.io) servers: who publishes each one, where its code
is, how it is reached, which listings it is in and the tools people say it offers. It is a knowledge graph on a
[rrotor](https://github.com/glyphh-ai/rrotor), filled each day by a pipeline and open to contributions, and it is
the seed program of Glyphh's first public rrotor, `public.glyphh.app`.

This repository is the program: `glyphh.json` (the manifest), `program.py`, the `browse.html` page and its tests.
A version is a commit; what is merged to `main` is what gets deployed.

## What it holds

The function `crawl` runs each day at 04:17 UTC and reads two public listings over HTTPS, with no key:

| Listing | How it is read |
| --- | --- |
| The official MCP registry, `GET https://registry.modelcontextprotocol.io/v0.1/servers?version=latest&limit=100` | Each server's latest version, 100 a page, `metadata.nextCursor` to the next page. Read whole once (81,825 servers on 2026-12-04, so 300 pages a run, resumed where the last run stopped), then only what changed since (`updated_since`) |
| The [modelcontextprotocol/servers](https://github.com/modelcontextprotocol/servers) README, `https://raw.githubusercontent.com/modelcontextprotocol/servers/main/README.md` | Its "Reference Servers" (stdio, as that README says) and "Archived" lists, read again when the README's text changes |

Each server is a row of the dataset `servers` (`duck:mcp_directory/servers`), published with rrotor's
`ctx.duck.publish`: merged by its key, each row held to the dataset's checks (a row that fails one is quarantined, not
lost), the publication proved against the ruleset `mcp_directory_servers` (no key twice, at most one row in ten
quarantined, no mass deletion), and the watermarks moved in the same transaction. A server the registry marks
`deleted`, or the README no longer lists, is published deleted (a tombstone). Only once the publication stands is the
graph written, so the graph never holds what was not published:

| Node (`type/key`) | What |
| --- | --- |
| `mcp_server/registry:<name>` | A server in the registry, by its registry name (`registry:io.github.owner/server`) |
| `mcp_server/readme:<repository path>` | A server in the README (`readme:github.com/modelcontextprotocol/servers/src/fetch`) |
| `mcp_server/contributed:<contributor>/<name>` | A server someone added or corrected (below) |
| `listing/<name>` | `official_registry`, `modelcontextprotocol_servers`, `contributions` |
| `publisher/<namespace>` | Who publishes it, as the registry names a namespace (`io.github.<owner>`, `com.example`) |
| `repository/<host/owner/name>` | Its code (`github.com/modelcontextprotocol/servers`) |
| `tool/<server key>#<tool>` | A tool a contributor says the server offers |

An `mcp_server` carries its `name`, `title`, `description` (its text, for search), `version`, `repo_url`,
`website_url`, `transport` (`stdio`, `streamable-http`, `sse`, comma-joined when several), `remote_url`, `packages`,
`publisher`, `source`, `status` and `origin` (`crawled` or `contributed`). Its edges: `listed_in` a listing, `by` a
publisher, `in_repo` a repository, `has_tool` a tool, and a contributed correction `corrects` the entry it corrects.
Every key is the source's own name for the server, so a crawl run again changes nothing it should not.

The registry lists no tools, and the crawl never connects to a server: the tools in the directory are the ones
people add.

## Connecting to it

Once `public.glyphh.app` is live: in Claude, add a custom connector with the URL `https://public.glyphh.app/mcp`
and sign in through Glyphh. Then ask Claude, for example "find an MCP server for Postgres in the MCP directory".

- `mcp_directory__browse` shows the directory as a page inside Claude: search it, open a server to see it whole.
- `graph_search {query, types: ["mcp_server"]}`, `graph_node` and `graph_neighbours` read the graph directly.
- `program_call {program: "mcp_directory", function: "browse", inputs: {q}}` answers the same as data.

## Contributing

**Through the rrotor.** Signed in, ask Claude to add a server or correct one, which calls `suggest`:

```json
{
  "program": "mcp_directory",
  "function": "suggest",
  "inputs": {
    "name": "Weather",
    "contributor": "octocat",
    "description": "Forecasts by city.",
    "repo_url": "https://github.com/octocat/weather-mcp",
    "remote_url": "https://weather.example.com/mcp",
    "transport": "streamable-http",
    "tools": [{ "name": "forecast", "description": "The forecast for a city" }]
  }
}
```

A correction names the entry it corrects with `corrects` (its key, as `browse` shows it) and says what changes in
`note`. The run first asks the contributor to confirm the entry as it will be written (the approval `send`); then it
is kept as its own `mcp_server` node, `origin: contributed`, with `contributed_by` (the `contributor` given) and
`contributed_at`, listed in `contributions` and linked to what it corrects. It is never written over a crawled entry:
the crawl's entries and the contributions sit side by side, and a reader sees both. The rrotor's audit log keeps the
signed-in caller of every run, and every graph write is kept under the program that made it, so the rrotor's admin
can find a contribution's sender and take a bad entry out (`graph_delete`).

**By pull request.** Everything else (a new listing to crawl, a better parser, a fix) is a pull request to this
repository. A merged commit is what gets deployed, and where the rrotor reviews deploys, the new version waits for its
admin before it is made active.

## Deploying

On a rrotor (1.1.0 or later), deploy a commit of this repository:

```json
program_deploy {"repo": "glyphh-ai/mcp-directory", "commit": "<the full 40-character SHA of a commit on main>"}
```

No secret is needed. Then call `crawl` (`program_call {program: "mcp_directory", function: "crawl"}`) until it
answers `registry: "sweep_done"` (three runs for the whole registry), or let the daily schedule do it; after that each
crawl reads only what changed. `{"full": true}` reads the whole registry again.

The graph is readable by default. The DuckDB dataset is the program's own; to let readers query it too, grant it in
the access plan, for example `{"id": "mcp-directory-servers", "to": "*", "action": "read", "on": {"dataset":
"duck:mcp_directory/servers"}}`. Optional rules for every run of the program (`rules_set`):
`{"name": "mcp_directory", "vars": {"publications_refused": "int", "cli_calls": "int", "connections_called": "int"},
"rules": ["publications_refused == 0", "cli_calls == 0", "connections_called == 0"], "on_broken": "record"}`.

## Tests

The tests run each function through `rrotor.testing`, the listings answered by fakes in the shapes the real ones
answer, the dataset on a real DuckDB in memory and the graph in memory. With a checkout of
[rrotor](https://github.com/glyphh-ai/rrotor) beside this one:

```sh
PYTHONPATH=../rrotor/src uv run --no-project --python 3.13 --with pytest --with duckdb==2.0.1 python -m pytest
uvx ruff check . && uvx ruff format --check .
```

CI runs the same on every push and pull request, against rrotor 1.1.0.

## Licence

Apache License 2.0: see [LICENSE](LICENSE). The directory's data comes from the public listings it names, and from
the people who contribute to it.
