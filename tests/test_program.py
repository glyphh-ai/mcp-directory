"""mcp_directory through rrotor.testing: the registry and the README answered by fakes (in the shapes the real
listings answered on 2026-12-04), the dataset published on a real DuckDB in memory (FakeDuck) and the graph kept in
memory (FakeGraph)."""

from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from rrotor import Result
from rrotor.http import Response
from rrotor.testing import FakeDuck, FakeGraph, FakeHttp, Harness

HERE = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
REGISTRY = "https://registry.modelcontextprotocol.io/v0.1/servers"
README = "https://raw.githubusercontent.com/modelcontextprotocol/servers/main/README.md"
OFFICIAL = "io.modelcontextprotocol.registry/official"


def entry(name: str, updated: str, status: str = "active", **server: Any) -> dict[str, Any]:
    """A registry entry as /v0.1/servers lists it: the server, and the registry's own word on it."""
    meta = {"status": status, "publishedAt": updated, "updatedAt": updated, "statusChangedAt": updated}
    schema = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    return {
        "server": {"$schema": schema, "name": name, "version": "1.0.0", **server},
        "_meta": {OFFICIAL: {**meta, "isLatest": True}},
    }


REMOTE = entry(
    "ac.compare/air-conditioners",
    "2026-11-30T02:53:33.592743Z",
    title="compare.ac: US air conditioner prices",
    description="US air conditioners, heat pumps and space heaters in stock, with dated store prices.",
    websiteUrl="https://compare.ac/ai-assistants",
    remotes=[{"type": "streamable-http", "url": "https://compare.ac/api/mcp"}],
)
PACKAGED = entry(
    "agency.extremely/agency",
    "2026-11-05T13:13:18.17912Z",
    title="EXTREMELY agency",
    description="Your agency of AI agents in your AI app.",
    repository={
        "url": "https://github.com/maxkxd/extremely-autonomous-agents",
        "source": "github",
        "subfolder": "packages/agency-mcp",
    },
    packages=[
        {
            "registryType": "npm",
            "identifier": "@extremely-agency/mcp",
            "version": "0.1.1",
            "transport": {"type": "stdio"},
        }
    ],
)
GITHUB = entry(
    "io.github.octo/notes",
    "2026-10-01T08:00:00Z",
    status="deprecated",
    description="Notes, kept in git.",
    repository={"url": "https://github.com/Octo/notes-mcp.git", "source": "github"},
    packages=[{"registryType": "pypi", "identifier": "notes-mcp", "transport": {"type": "stdio"}}],
    remotes=[{"type": "sse", "url": "https://notes.example.com/sse"}],
)
NAMELESS = {"server": {"description": "no name"}, "_meta": {}}
FIRST = [REMOTE, PACKAGED, GITHUB, NAMELESS]


def registry(entries: list[dict[str, Any]], per_page: int = 2, broken: bool = False):
    """The registry's /v0.1/servers over `entries`: `per_page` a page by its cursor, `updated_since` answering the
    entries updated at it or after (so the program must leave out the one its watermark stands on)."""

    def answer(method: str, url: str, body: bytes | None) -> Response:
        if broken:
            return Response(503, b"upstream unavailable")
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert query["version"] == "latest" and query["limit"] == "100"
        since = query.get("updated_since")
        listed = [e for e in entries if not since or e["_meta"].get(OFFICIAL, {}).get("updatedAt", "") >= since]
        start = int(query.get("cursor") or 0)
        page = listed[start : start + per_page]
        after = start + per_page
        metadata = {"count": len(page), **({"nextCursor": str(after)} if after < len(listed) else {})}
        return Response(200, json.dumps({"servers": page, "metadata": metadata}).encode())

    return answer


def readme(text: str | None = None) -> Response:
    body = text if text is not None else (FIXTURES / "readme.md").read_text()
    return Response(200, body.encode(), {"Content-Type": "text/plain"})


def program() -> ModuleType:
    spec = importlib.util.spec_from_file_location("mcp_directory_program", HERE / "program.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def manifest() -> dict[str, Any]:
    return json.loads((HERE / "glyphh.json").read_text())


def harness(tmp_path: Path, entries: list[dict[str, Any]] | None = None, **routes: Any) -> Harness:
    keys = {t: list(d["key"]) for t, d in manifest()["datasets"].items()}
    http = FakeHttp(
        {
            REGISTRY: routes.get("registry") or registry(FIRST if entries is None else entries),
            README: routes.get("readme") or readme(),
        }
    )
    return Harness(
        program(),
        tmp_path,
        http=http,
        duck=FakeDuck("write", keys=keys),
        graph=FakeGraph("write"),
        approvals={"suggest": {"send"}},
    )


def table(h: Harness) -> dict[str, dict[str, Any]]:
    """The published servers, live and tombstoned, by key."""
    found = h.duck.ask({"duck": "query", "sql": "select * from servers", "limit": 10_000})["data"]
    columns = [c["name"] for c in found["columns"]]
    return {r["key"]: r for r in (dict(zip(columns, row, strict=True)) for row in found["rows"])}


def done(result: Result) -> dict[str, Any]:
    assert result.status == "done", result.data
    return dict(result.data)


def out(h: Harness, type_: str, key: str) -> set[tuple[str, str, str]]:
    """A node's edges out, as (rel, type, key)."""
    return {(rel, b[0], b[1]) for (a, rel, b) in h.graph.edges if a == (type_, key)}


# ---- the manifest


def test_the_manifest_names_only_functions_program_py_defines_and_pages_it_has() -> None:
    m = manifest()
    defined = {n.name for n in ast.parse((HERE / "program.py").read_text()).body if isinstance(n, ast.FunctionDef)}
    assert set(m["functions"]) <= defined and not {"load", "end"} & set(m["functions"])
    assert all((HERE / f["ui"]).is_file() for f in m["functions"].values() if "ui" in f)
    assert set(m["hosts"]) == {urlsplit(REGISTRY).hostname, urlsplit(README).hostname}
    assert m["datasets"]["servers"]["rules"] == f"ruleset/{program().RULESET['key']}"
    assert set(m["datasets"]["servers"]["columns"]) == set(program().COLUMNS)
    assert m["schedules"] == [{"function": "crawl", "cron": "17 4 * * *", "tz": "UTC", "name": "each_day"}]
    assert m["functions"]["suggest"]["approvals"] == ["send"] and "secrets" not in m


# ---- shaping each source


def test_a_registry_entry_becomes_a_row_with_its_transports_repository_and_publisher() -> None:
    p = program()
    remote, packaged, github = p.registry_row(REMOTE), p.registry_row(PACKAGED), p.registry_row(GITHUB)
    assert remote["key"] == "registry:ac.compare/air-conditioners" and remote["publisher"] == "ac.compare"
    assert (remote["transport"], remote["remote_url"], remote["repo_url"]) == (
        "streamable-http",
        "https://compare.ac/api/mcp",
        None,
    )
    assert packaged["repo_url"] == "https://github.com/maxkxd/extremely-autonomous-agents/tree/HEAD/packages/agency-mcp"
    assert packaged["packages"] == "npm:@extremely-agency/mcp" and packaged["transport"] == "stdio"
    assert github["transport"] == "sse,stdio" and github["status"] == "deprecated"
    assert github["title"] == "io.github.octo/notes"  # no title: its name
    assert p.registry_row(NAMELESS) is None
    assert p.repository(github["repo_url"]) == "github.com/octo/notes-mcp"
    assert p.repository(packaged["repo_url"]) == "github.com/maxkxd/extremely-autonomous-agents"


def test_the_readme_lists_its_reference_servers_as_stdio_and_its_archived_ones_as_archived() -> None:
    rows = program().readme_rows((FIXTURES / "readme.md").read_text())
    reference = [r for r in rows if r["section"] == "reference"]
    archived = [r for r in rows if r["section"] == "archived"]
    assert len(reference) == 7 and len(archived) == 13 and len(rows) == 20  # the License item is not a server
    fetch = next(r for r in reference if r["name"] == "Fetch")
    assert fetch["key"] == "readme:github.com/modelcontextprotocol/servers/src/fetch"
    assert fetch["repo_url"] == "https://github.com/modelcontextprotocol/servers/tree/main/src/fetch"
    assert (fetch["transport"], fetch["status"], fetch["publisher"]) == (
        "stdio",
        "active",
        "io.github.modelcontextprotocol",
    )
    brave = next(r for r in archived if r["name"] == "Brave Search")
    assert brave["key"] == "readme:github.com/modelcontextprotocol/servers-archived/src/brave-search"
    assert (brave["transport"], brave["status"]) == (None, "archived")
    assert "[official server]" not in brave["description"] and "official server" in brave["description"]
    assert len({r["key"] for r in rows}) == len(rows)


# ---- crawl


def test_a_first_crawl_publishes_every_server_then_writes_the_graph(tmp_path: Path) -> None:
    h = harness(tmp_path)
    said = done(h.call("crawl"))
    assert (said["registry"], said["servers_from_registry"], said["servers_from_readme"]) == ("sweep_done", 3, 20)
    assert said["published"] is True and said["rows_in"] == 23 and said["merged"] == 23
    rows = table(h)
    assert len(rows) == 23 and all(r["_deleted_at"] is None for r in rows.values())
    marks = h.duck.watermarks
    assert marks["registry"] and marks["registry_cursor"] == "" and marks["registry_sweep"] == ""
    assert len(marks["readme"]) == 64

    assert ("ruleset", "mcp_directory_servers") in h.graph.nodes
    node = h.graph.nodes[("mcp_server", "registry:io.github.octo/notes")]
    assert node["props"]["origin"] == "crawled" and node["text"] == "Notes, kept in git."
    assert out(h, "mcp_server", "registry:io.github.octo/notes") == {
        ("listed_in", "listing", "official_registry"),
        ("by", "publisher", "io.github.octo"),
        ("in_repo", "repository", "github.com/octo/notes-mcp"),
    }
    assert ("listed_in", "listing", "modelcontextprotocol_servers") in out(
        h, "mcp_server", "readme:github.com/modelcontextprotocol/servers/src/memory"
    )
    assert h.graph.nodes[("listing", "official_registry")]["title"] == "The official MCP registry"
    assert sum(1 for n in h.graph.nodes if n[0] == "mcp_server") == 23


def test_a_crawl_with_nothing_new_publishes_nothing(tmp_path: Path) -> None:
    h = harness(tmp_path)
    done(h.call("crawl"))
    h.duck.watermarks["registry"] = REMOTE["_meta"][OFFICIAL]["updatedAt"]  # the newest entry: answered again
    again = done(h.call("crawl"))
    assert (again["published"], again["registry"]) == (False, "changes") and len(h.duck.published) == 1


def test_the_registry_is_swept_a_page_count_a_run_and_resumed_from_its_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    h = harness(tmp_path)
    monkeypatch.setattr(h.program, "SWEEP_PAGES", 1)
    first = done(h.call("crawl"))
    assert (first["registry"], first["servers_from_registry"]) == ("sweep", 2)
    marks = dict(h.duck.watermarks)
    assert marks["registry_cursor"] == "2" and marks["registry_sweep"] and "registry" not in marks
    second = done(h.call("crawl"))
    assert (second["registry"], second["servers_from_registry"], second["servers_from_readme"]) == ("sweep_done", 1, 0)
    assert h.duck.watermarks["registry"] == marks["registry_sweep"] and h.duck.watermarks["registry_cursor"] == ""
    assert len(table(h)) == 23


def test_a_change_publishes_only_what_changed_and_a_deleted_server_leaves_the_directory(tmp_path: Path) -> None:
    h = harness(tmp_path)
    done(h.call("crawl"))
    h.duck.watermarks["registry"] = "2026-12-01T00:00:00Z"
    changed = entry("ac.compare/air-conditioners", "2026-12-03T10:00:00.5Z", description="Now with heat pumps.")
    gone = entry("agency.extremely/agency", "2026-12-03T11:00:00Z", status="deleted")
    h.http = FakeHttp({REGISTRY: registry([*FIRST, changed, gone]), README: readme()})
    said = done(h.call("crawl"))
    assert (said["registry"], said["servers_from_registry"], said["servers_from_readme"]) == ("changes", 1, 0)
    assert said["deleted"] == 1 and h.duck.watermarks["registry"] == "2026-12-03T11:00:00Z"
    rows = table(h)
    assert rows["registry:ac.compare/air-conditioners"]["description"] == "Now with heat pumps."
    assert rows["registry:agency.extremely/agency"]["_deleted_at"] is not None
    assert ("mcp_server", "registry:agency.extremely/agency") not in h.graph.nodes
    assert h.graph.nodes[("mcp_server", "registry:ac.compare/air-conditioners")]["text"] == "Now with heat pumps."


def test_a_server_the_readme_drops_is_tombstoned(tmp_path: Path) -> None:
    h = harness(tmp_path)
    done(h.call("crawl"))
    text = "\n".join(line for line in (FIXTURES / "readme.md").read_text().splitlines() if "[Time]" not in line)
    h.http = FakeHttp({REGISTRY: registry(FIRST), README: readme(text)})
    h.duck.watermarks["registry"] = REMOTE["_meta"][OFFICIAL]["updatedAt"]
    said = done(h.call("crawl"))
    key = "readme:github.com/modelcontextprotocol/servers/src/time"
    assert said["servers_from_readme"] == 19 and said["deleted"] == 1
    assert table(h)[key]["_deleted_at"] is not None and ("mcp_server", key) not in h.graph.nodes


def test_a_listing_that_cannot_be_read_stops_the_crawl_before_anything_is_published(tmp_path: Path) -> None:
    h = harness(tmp_path, registry=registry(FIRST, broken=True))
    failed = h.call("crawl")
    assert (failed.status, failed.step) == ("failed", "extract") and "503" in failed.data["reason"]
    assert h.duck.published == [] and h.graph.nodes == {}
    empty = harness(tmp_path, readme=readme("# Model Context Protocol servers\n\nNothing here.\n"))
    refused = empty.call("crawl")
    assert (refused.status, refused.step) == ("failed", "extract") and empty.graph.nodes == {}


def test_a_crawl_run_again_with_the_same_watermarks_is_one_publication(tmp_path: Path) -> None:
    h = harness(tmp_path)
    first = done(h.call("crawl"))
    h.duck.watermarks.clear()
    h.program.now = lambda: first["watermark"]["registry"]  # the same sweep, begun at the same moment
    again = done(h.call("crawl"))
    assert again["repeated"] is True and len(h.duck.published) == 1


def test_a_crawl_that_cannot_publish_fails_with_the_runtimes_code(tmp_path: Path) -> None:
    h = harness(tmp_path)
    h.duck.keys.pop("servers")
    failed = h.call("crawl")
    assert (failed.status, failed.data["code"]) == ("failed", "E_PUBLISH")
    assert not any(n[0] == "mcp_server" for n in h.graph.nodes)  # the graph never runs ahead of the publication


# ---- suggest


SUGGESTED = {
    "name": "Weather",
    "contributor": "octocat",
    "description": "Forecasts by city.",
    "repo_url": "https://github.com/octocat/weather-mcp",
    "remote_url": "https://weather.example.com/mcp",
    "transport": "streamable-http",
    "tools": [{"name": "forecast", "description": "The forecast for a city"}, {"name": "alerts"}],
}


def test_a_suggestion_waits_for_the_contributor_then_is_kept_as_a_contributed_entry(tmp_path: Path) -> None:
    h = harness(tmp_path)
    asked = h.call("suggest", SUGGESTED)
    assert asked.status == "needs_approval" and asked.step == "send" and asked.prompt
    assert "under the name octocat" in asked.prompt and "forecast, alerts" in asked.prompt
    assert h.graph.nodes == {}
    said = done(h.resume({"approved": True}))
    key = "contributed:octocat/weather"
    assert said == {"sent": True, "key": key, "corrects": None, "tools": 2}
    node = h.graph.nodes[("mcp_server", key)]
    assert node["props"]["origin"] == "contributed" and node["props"]["contributed_by"] == "octocat"
    assert node["props"]["contributed_at"] and node["props"]["remote_url"] == "https://weather.example.com/mcp"
    assert out(h, "mcp_server", key) == {
        ("listed_in", "listing", "contributions"),
        ("by", "publisher", "io.github.octocat"),
        ("in_repo", "repository", "github.com/octocat/weather-mcp"),
        ("has_tool", "tool", f"{key}#forecast"),
        ("has_tool", "tool", f"{key}#alerts"),
    }
    assert h.graph.nodes[("tool", f"{key}#forecast")]["text"] == "The forecast for a city"


def test_a_declined_suggestion_writes_nothing(tmp_path: Path) -> None:
    h = harness(tmp_path)
    h.call("suggest", SUGGESTED)
    said = done(h.resume({"approved": False}))
    assert said["sent"] is False and h.graph.nodes == {}


def test_a_correction_is_linked_to_the_entry_and_never_written_over_it(tmp_path: Path) -> None:
    h = harness(tmp_path)
    done(h.call("crawl"))
    target = "registry:ac.compare/air-conditioners"
    before = dict(h.graph.nodes[("mcp_server", target)])
    fix = {"name": "compare.ac", "contributor": "Dana Ruiz", "corrects": target, "note": "It serves heat pumps too."}
    h.call("suggest", fix)
    said = done(h.resume({"approved": True}))
    assert said["key"] == "contributed:dana-ruiz/registry-ac-compare-air-conditioners"
    assert ("corrects", "mcp_server", target) in out(h, "mcp_server", said["key"])
    assert h.graph.nodes[("mcp_server", target)] == before
    assert h.graph.nodes[("mcp_server", said["key"])]["props"]["note"] == "It serves heat pumps too."


def test_a_correction_of_an_entry_not_there_is_refused(tmp_path: Path) -> None:
    h = harness(tmp_path)
    failed = h.call("suggest", {"name": "x", "contributor": "y", "corrects": "registry:nope"})
    assert failed.status == "failed" and "registry:nope" in failed.data["reason"] and h.graph.nodes == {}


# ---- browse


def test_browse_searches_the_directory_and_shows_one_server_whole(tmp_path: Path) -> None:
    h = harness(tmp_path)
    done(h.call("crawl"))
    h.call("suggest", SUGGESTED)
    done(h.resume({"approved": True}))
    found = done(h.call("browse", {"q": "heat pumps"}))
    assert [s["key"] for s in found["servers"]] == ["registry:ac.compare/air-conditioners"]
    listed = done(h.call("browse", {"limit": 5}))
    assert listed["count"] == 5 and all(s["key"] for s in listed["servers"])
    whole = done(h.call("browse", {"key": "contributed:octocat/weather"}))["server"]
    tools = {t["key"]: t["text"] for t in whole["out"] if t["rel"] == "has_tool"}
    assert tools["contributed:octocat/weather#forecast"] == "The forecast for a city"
    missing = h.call("browse", {"key": "registry:nope"})
    assert missing.status == "failed" and missing.data["code"] == "E_GRAPH_NODE"
