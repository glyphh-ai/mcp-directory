"""mcp_directory: an open directory of public MCP servers, kept in the rrotor's graph (SOURCE, PUBLISH, PRESENT).

`crawl` runs each day on its schedule. It reads two public listings over HTTPS, with no key:

- **the official MCP registry** (`registry.modelcontextprotocol.io/v0.1/servers`, `version=latest`), a page of 100
  at a time by its `cursor`: read whole once, 300 pages a run (a sweep, resumed from the cursor the last run left as
  a watermark), and after that only what changed since (`updated_since`, the newest `updatedAt` it saw);
- **the modelcontextprotocol/servers README**, its reference servers and the archived ones, read again only when its
  text changed (its watermark is its SHA-256).

It stages every server as a row and publishes the dataset `servers` with `ctx.duck.publish`: merged by `key`, each
row held to the dataset's checks (a bad row is quarantined by rrotor, not dropped silently), the publication proved
against the ruleset `mcp_directory_servers`, and the watermarks moved in the same transaction. A server the registry
marks deleted, or the README no longer lists, is published deleted (a tombstone). Only once the publication stands is
the graph written: an `mcp_server` node per server, with `listed_in` its listing, `by` its publisher and `in_repo` its
repository, and the tombstoned servers removed. Each key is the source's own name for the server, so a crawl run
again changes nothing it should not.

`suggest` is how people add to it, signed in through Glyphh on the hosted rrotor: a new server, or a correction of
one already listed (`corrects`), with the tools it offers. The contributor confirms the entry first (the approval
`send`); it is then kept as its own `mcp_server` node, `origin: contributed`, under their name, never over what a
crawl wrote. A correction is linked to the entry it corrects (`corrects`).

`browse` is an applet (`ui`: browse.html): the directory searched by its words, or one server whole."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from typing import Any
from urllib.parse import urlsplit

from rrotor import Ctx, DuckError, Result
from rrotor.http import HttpError

REGISTRY = "https://registry.modelcontextprotocol.io/v0.1/servers"
README = "https://raw.githubusercontent.com/modelcontextprotocol/servers/main/README.md"
SERVERS_REPO = "https://github.com/modelcontextprotocol/servers"
OFFICIAL = "io.modelcontextprotocol.registry/official"
PAGE = 100
SWEEP_PAGES = 300  # 30,000 servers a run while the registry is read whole (81,825 on 2026-12-04: three runs)
TABLE = "servers"

LISTINGS = {
    "official_registry": {
        "title": "The official MCP registry",
        "props": {"url": "https://registry.modelcontextprotocol.io", "api": REGISTRY},
    },
    "modelcontextprotocol_servers": {
        "title": "modelcontextprotocol/servers README",
        "props": {"url": SERVERS_REPO, "readme": README},
    },
    "contributions": {
        "title": "Contributed to the open MCP directory",
        "props": {"url": "https://github.com/glyphh-ai/mcp-directory"},
    },
}
RULESET = {
    "type": "ruleset",
    "key": "mcp_directory_servers",
    "title": "What a publication of the MCP directory's servers must hold",
    "props": {
        "vars": {},
        "rules": ["duplicate_keys == 0", "rows_quarantined * 10 <= rows_in", "rows_deleted <= rows_in + 100"],
    },
}
COLUMNS = (
    "key",
    "name",
    "title",
    "description",
    "version",
    "repo_url",
    "website_url",
    "transport",
    "remote_url",
    "packages",
    "publisher",
    "source",
    "section",
    "status",
    "updated_at",
)


# ---- shaping


def text(value: Any) -> str | None:
    """A value as trimmed text; None when there is none."""
    if value is None:
        return None
    said = str(value).strip()
    return said or None


def repository(url: str | None) -> str | None:
    """A repository's key: its host, owner and name, lower-cased, with no scheme, `.git` or path past the name
    (`github.com/modelcontextprotocol/servers`). None for an address that names no repository."""
    if not url:
        return None
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = [p for p in parts.path.split("/") if p]
    if not host or len(path) < 2:
        return None
    return f"{host}/{path[0].lower()}/{path[1].lower().removesuffix('.git')}"


def owner_namespace(url: str | None) -> str | None:
    """A GitHub repository's owner as the registry names a namespace: `io.github.<owner>`."""
    repo = repository(url)
    if not repo or not repo.startswith("github.com/"):
        return None
    return f"io.github.{repo.split('/')[1]}"


def slug(value: str) -> str:
    """Words as a key's part: lower-case letters, digits and single dashes."""
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "x"


# ---- extract: the official registry


def registry_pages(
    ctx: Ctx, since: str | None, cursor: str | None, pages: int | None
) -> tuple[list[dict[str, Any]], str | None]:
    """The registry's servers (each one's latest version), a page at a time from `cursor`: only those updated since
    `since` when it is given, and at most `pages` pages when that is given. Answers the entries and the cursor of the
    page after the last read (None once the listing is read to its end)."""
    entries: list[dict[str, Any]] = []
    read = 0
    while pages is None or read < pages:
        params: dict[str, Any] = {"limit": PAGE, "version": "latest"}
        if since:
            params["updated_since"] = since
        if cursor:
            params["cursor"] = cursor
        page = ctx.http.get(REGISTRY, params=params, timeout=60.0).raise_for_status().json()
        entries += page.get("servers") or []
        read += 1
        cursor = (page.get("metadata") or {}).get("nextCursor") or None
        if not cursor:
            break
    return entries, cursor


def instant(value: str | None) -> dt.datetime | None:
    """An RFC 3339 time as a datetime (UTC); None for none."""
    return dt.datetime.fromisoformat(value) if value else None


def registry_row(entry: dict[str, Any]) -> dict[str, Any] | None:
    """One registry entry (`{server, _meta}`) as a row of `servers`; None for one with no name."""
    server = entry.get("server") or {}
    meta = (entry.get("_meta") or {}).get(OFFICIAL) or {}
    name = text(server.get("name"))
    if not name:
        return None
    remotes = [r for r in server.get("remotes") or [] if isinstance(r, dict)]
    packages = [p for p in server.get("packages") or [] if isinstance(p, dict)]
    transports = {text(r.get("type")) for r in remotes} | {
        text((p.get("transport") or {}).get("type")) for p in packages
    }
    repo = server.get("repository") or {}
    repo_url = text(repo.get("url"))
    if repo_url and text(repo.get("subfolder")):
        repo_url = f"{repo_url.rstrip('/')}/tree/HEAD/{str(repo['subfolder']).strip('/')}"
    shipped = sorted({f"{p.get('registryType')}:{p.get('identifier')}" for p in packages if p.get("identifier")})
    return {
        "key": f"registry:{name}",
        "name": name,
        "title": text(server.get("title")) or name,
        "description": text(server.get("description")),
        "version": text(server.get("version")),
        "repo_url": repo_url,
        "website_url": text(server.get("websiteUrl")),
        "transport": ",".join(sorted(t for t in transports if t)) or None,
        "remote_url": next((text(r.get("url")) for r in remotes if text(r.get("url"))), None),
        "packages": ",".join(shipped) or None,
        "publisher": name.split("/", 1)[0] if "/" in name else None,
        "source": "official_registry",
        "section": None,
        "status": text(meta.get("status")) or "active",
        "updated_at": text(meta.get("updatedAt")),
    }


# ---- extract: the modelcontextprotocol/servers README

ENTRY = re.compile(r"^\s*[-*]\s+\*\*\[(?P<name>[^\]]+)\]\((?P<link>[^)\s]+)\)\*\*\s*[-:–—]?\s*(?P<about>.*)$")
SECTIONS = {"reference servers": ("reference", "active"), "archived": ("archived", "archived")}


def readme_rows(readme: str) -> list[dict[str, Any]]:
    """The servers the README lists: those under "Reference Servers" (stdio, which the README says every one of them
    serves by default) and under "Archived", each a row of `servers`."""
    rows: list[dict[str, Any]] = []
    section: tuple[str, str] | None = None
    for line in readme.splitlines():
        heading = re.match(r"^(#{2,3})\s+(.*)$", line)
        if heading:
            words = re.sub(r"[^a-z ]", "", heading[2].lower()).strip()
            found = next((s for k, s in SECTIONS.items() if words.endswith(k)), None)
            if found or heading[1] == "##":
                section = found
            continue
        entry = ENTRY.match(line)
        if section is None or entry is None:
            continue
        link = entry["link"]
        url = link if link.startswith("http") else f"{SERVERS_REPO}/tree/main/{link.lstrip('./')}"
        where = urlsplit(url)
        path = re.sub(r"/tree/[^/]+/", "/", where.path).strip("/").lower()
        about = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", entry["about"]).strip() or None
        rows.append(
            {
                "key": f"readme:{(where.hostname or '').lower()}/{path}",
                "name": entry["name"].strip(),
                "title": entry["name"].strip(),
                "description": about,
                "version": None,
                "repo_url": url,
                "website_url": None,
                "transport": "stdio" if section[0] == "reference" else None,
                "remote_url": None,
                "packages": None,
                "publisher": owner_namespace(url),
                "source": "modelcontextprotocol_servers",
                "section": section[0],
                "status": section[1],
                "updated_at": None,
            }
        )
    return rows


# ---- store: the graph, after the publication


def server_node(row: dict[str, Any], origin: str) -> dict[str, Any]:
    props = {k: row[k] for k in COLUMNS if k not in ("key", "title", "description") and row.get(k) is not None}
    return {
        "type": "mcp_server",
        "key": row["key"],
        "title": row.get("title") or row["name"],
        "props": {**props, "origin": origin},
        "text": row.get("description") or "",
    }


def server_edges(row: dict[str, Any], listing: str) -> list[dict[str, Any]]:
    """A server's edges: the listing it is in, its publisher and its repository."""
    here = {"type": "mcp_server", "key": row["key"]}
    edges = [{"from": here, "rel": "listed_in", "to": {"type": "listing", "key": listing}}]
    if row.get("publisher"):
        edges.append({"from": here, "rel": "by", "to": {"type": "publisher", "key": row["publisher"]}})
    repo = repository(row.get("repo_url"))
    if repo:
        edges.append({"from": here, "rel": "in_repo", "to": {"type": "repository", "key": repo}})
    return edges


def ends(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The publishers and repositories the rows name, as nodes with a title."""
    publishers = {r["publisher"] for r in rows if r.get("publisher")}
    repos = {repository(r.get("repo_url")) for r in rows} - {None}
    return [{"type": "publisher", "key": p, "title": p} for p in sorted(publishers)] + [
        {"type": "repository", "key": r, "title": r, "props": {"url": f"https://{r}"}} for r in sorted(repos)
    ]


def listings() -> list[dict[str, Any]]:
    return [{"type": "listing", "key": k, **v} for k, v in LISTINGS.items()]


def store(ctx: Ctx, rows: list[dict[str, Any]], gone: list[str]) -> dict[str, int]:
    """The published rows written to the graph, and the tombstoned servers taken out of it."""
    nodes = listings() + ends(rows) + [server_node(r, "crawled") for r in rows]
    edges = [e for r in rows for e in server_edges(r, r["source"])]
    wrote = ctx.graph.upsert(nodes=nodes, edges=edges)
    removed = ctx.graph.delete(nodes=[{"type": "mcp_server", "key": k} for k in gone]) if gone else {"nodes": 0}
    return {"nodes": wrote["nodes"], "edges": wrote["edges"], "removed": removed["nodes"]}


# ---- crawl


def live_keys(ctx: Ctx, source: str) -> set[str]:
    """The keys of a source's servers the published dataset holds now, 10,000 a query; none before its first
    publication."""
    if TABLE not in {t["name"] for t in ctx.duck.tables()}:
        return set()
    keys: set[str] = set()
    while True:
        held = ctx.duck.query(
            f"select key from {TABLE} where _deleted_at is null and source = ? order by key limit 10000 offset ?",  # noqa: S608
            [source, len(keys)],
            limit=10_000,
        )
        keys |= {r["key"] for r in held}
        if len(held) < 10_000:
            return keys


def now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def newest(marks: list[str | None]) -> str | None:
    """The latest of some RFC 3339 times, as it was written."""
    said = [m for m in marks if m]
    return max(said, key=lambda m: instant(m) or dt.datetime.min.replace(tzinfo=dt.UTC)) if said else None


def registry_read(ctx: Ctx, full: bool) -> tuple[list[dict[str, Any]], dict[str, str], str]:
    """The registry's rows to publish, the watermarks they move to, and how it was read.

    The registry is read whole once (a **sweep**: by name, `SWEEP_PAGES` pages a run, resumed from the cursor the last
    run left, so a crawl never outruns its limits), and after that only what changed since the sweep began and since
    each crawl after it (`updated_since`)."""
    since = ctx.duck.watermark("registry")
    cursor = ctx.duck.watermark("registry_cursor") or None
    started = ctx.duck.watermark("registry_sweep") or None
    if full or since is None or cursor is not None:  # a sweep: begun now, or resumed where the last run stopped
        if full or cursor is None:
            cursor, started = None, now()
        entries, after = registry_pages(ctx, None, cursor, SWEEP_PAGES)
        rows = [r for r in map(registry_row, entries) if r]
        marks = {"registry_cursor": after or "", "registry_sweep": started if after else ""}
        if after is None:  # read to its end: from now on, what changed since the sweep began
            marks["registry"] = str(started)
        elif since:
            marks["registry"] = since
        return rows, marks, "sweep" if after else "sweep_done"
    entries, _ = registry_pages(ctx, since, None, None)
    found = [r for r in map(registry_row, entries) if r]
    then = instant(since)
    rows = [r for r in found if then is None or (instant(r["updated_at"]) or then) > then]
    return rows, {"registry": newest([since, *(r["updated_at"] for r in rows)]) or since}, "changes"


def crawl(ctx: Ctx, inputs: dict[str, Any]) -> Result:
    full = bool(inputs.get("full"))
    try:
        found, marks, how = registry_read(ctx, full)
        readme = ctx.http.get(README, timeout=60.0).raise_for_status().text
    except (HttpError, ValueError) as err:  # a listing not read stops the crawl before anything is published
        return Result.failed("extract", f"A listing could not be read: {err}")

    latest = {r["key"]: r for r in found}  # a server's last entry wins
    registry = [r for r in latest.values() if r["status"] != "deleted"]
    deleted = sorted(k for k, r in latest.items() if r["status"] == "deleted")

    digest = hashlib.sha256(readme.encode()).hexdigest()
    listed: list[dict[str, Any]] = []
    if full or digest != ctx.duck.watermark("readme"):
        listed = readme_rows(readme)
        if not listed:
            return Result.failed("extract", "The README lists no servers where it used to: its layout changed.")
        deleted += sorted(live_keys(ctx, "modelcontextprotocol_servers") - {r["key"] for r in listed})
    marks["readme"] = digest

    rows = registry + listed
    if not rows and not deleted:
        return Result.done({"published": False, "registry": how, "watermark": marks})

    ctx.graph.upsert(nodes=[RULESET])  # the rules the publication is proved against, kept with the program
    once = hashlib.sha256(json.dumps(marks, sort_keys=True).encode()).hexdigest()[:16]
    try:
        done = ctx.duck.publish(TABLE, rows, deleted=deleted, watermark=marks, id=f"crawl-{once}")
    except DuckError as err:
        return Result.failed("publish", str(err), detail={"code": err.code})
    wrote = store(ctx, rows, deleted)  # the graph follows what was published, never ahead of it
    said = {k: done[k] for k in ("version", "rows_in", "merged", "quarantined", "deleted", "repeated")}
    ctx.log("published", table=TABLE, registry=len(registry), readme=len(listed), read=how, **said)
    counts = {"servers_from_registry": len(registry), "servers_from_readme": len(listed), "graph": wrote}
    return Result.done({"published": True, "registry": how, **counts, **said, "watermark": marks})


# ---- suggest


def contributed(inputs: dict[str, Any]) -> dict[str, Any]:
    """A contribution as a row: its key is the contributor's and the server's own, so sending it again changes it."""
    who = str(inputs["contributor"]).strip()
    named = slug(str(inputs.get("corrects") or inputs["name"]))
    row = {k: text(inputs.get(k)) for k in ("name", "description", "repo_url", "website_url", "remote_url")}
    return {
        **row,
        "key": f"contributed:{slug(who)}/{named}",
        "title": row["name"],
        "transport": text(inputs.get("transport")),
        "publisher": text(inputs.get("publisher")) or owner_namespace(row["repo_url"]),
        "source": "contributions",
        "contributed_by": who,
        "note": text(inputs.get("note")),
        "corrects": text(inputs.get("corrects")),
    }


def summary(row: dict[str, Any], tools: list[dict[str, Any]]) -> str:
    said = [
        f"{k}: {row[k]}" for k in ("name", "description", "repo_url", "remote_url", "transport", "publisher") if row[k]
    ]
    if tools:
        said.append("tools: " + ", ".join(t["name"] for t in tools))
    what = f"a correction of {row['corrects']}" if row["corrects"] else "a new MCP server"
    return f"Add {what} to the public MCP directory, under the name {row['contributed_by']}?\n" + "\n".join(said)


def suggest(ctx: Ctx, inputs: dict[str, Any]) -> Result:
    row = contributed(inputs)
    tools = list(inputs.get("tools") or [])
    if row["corrects"] and ctx.graph.node("mcp_server", row["corrects"]) is None:
        return Result.failed("suggest", f"The directory has no entry {row['corrects']}: browse finds its key.")
    if not ctx.ask_approval("send", summary(row, tools)):
        return Result.done({"sent": False, "key": row["key"]})

    node = server_node(row, "contributed")
    node["props"].update({k: row[k] for k in ("contributed_by", "note", "corrects") if row[k]})
    node["props"]["contributed_at"] = ctx.today()
    here = {"type": "mcp_server", "key": row["key"]}
    edges = server_edges(row, "contributions")
    if row["corrects"]:
        edges.append({"from": here, "rel": "corrects", "to": {"type": "mcp_server", "key": row["corrects"]}})
    nodes = [*listings(), *ends([row]), node]
    for tool in tools:
        key = f"{row['key']}#{tool['name']}"
        nodes.append({"type": "tool", "key": key, "title": tool["name"], "text": tool.get("description") or ""})
        edges.append({"from": here, "rel": "has_tool", "to": {"type": "tool", "key": key}})
    ctx.graph.upsert(nodes=nodes, edges=edges)
    ctx.log("contributed", key=row["key"], corrects=row["corrects"], tools=len(tools))
    return Result.done({"sent": True, "key": row["key"], "corrects": row["corrects"], "tools": len(tools)})


# ---- browse


def browse(ctx: Ctx, inputs: dict[str, Any]) -> Result:
    key, q, limit = inputs.get("key"), str(inputs.get("q") or "").strip(), int(inputs.get("limit") or 50)
    if key:
        found = ctx.graph.node("mcp_server", key)
        if found is None:
            return Result.failed("browse", f"The directory has no entry {key}.", detail={"code": "E_GRAPH_NODE"})
        tools = [e for e in found.get("out") or [] if e["rel"] == "has_tool"]
        for tool in tools:
            whole = ctx.graph.node("tool", tool["key"]) or {}
            tool["text"] = whole.get("text") or ""
        return Result.done({"server": found})
    if q:
        hits = ctx.graph.search(q, types=["mcp_server"], limit=limit)
        servers = [{k: h.get(k) for k in ("key", "title", "props", "snippet")} for h in hits]
    else:
        servers = [{k: n.get(k) for k in ("key", "title", "props")} for n in ctx.graph.nodes("mcp_server", limit=limit)]
    return Result.done({"servers": servers, "count": len(servers), "q": q})
