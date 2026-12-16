"""File channel cases (project cases T0602-96 to T0602-99 and T0203-52 to T0203-58): `upload`, `download`, `files`, and
the one-time URLs. The 0602 table has no free id after 99, so the later cases sit in the 0203 table beside the team folders."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import PUBLIC, Gateway, err, run, token_of
from gw_testkit.mcp import McpClient, RpcError

DEFAULT_MARKER = "integration"  # added by conftest to every test without its own level marker
MARKER = ".mcp-agent-gateway-team"
TICKET_URL = re.compile(r"^https?://[^/]+(/[a-z]+)/files/([A-Za-z0-9_-]{43})$")


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def team_root(gw: Gateway) -> Path:
    return Path(gw.config["workspaces"]["root"])


def open_team(client: McpClient, cwd: Path | None = None, name: str = "f") -> str:
    """Open a team with one finished job; return its label."""
    receipt = run(client, cwd, "echo hi", name=name)
    assert client.wait_job(receipt["job"])["state"] == "done"
    return str(receipt["team"])


def mine(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Entries without the fake agent's own session folder."""
    return [e for e in entries if e["path"] != ".fake-sessions"]


def local_path(url: str) -> str:
    """The path part of a ticket URL; the tests reach the gateway on loopback whatever the URL's host."""
    return "/" + url.split("/", 3)[3]


def fetch(gw: Gateway, url: str, method: str = "GET", host: str | None = None, **kw: Any) -> httpx.Response:
    headers = {"Host": host or gw.host, **kw.pop("headers", {})}
    return httpx.request(method, gw.base + local_path(url), headers=headers, trust_env=False, timeout=30, **kw)


def test_t0602_96_file_tools_listed_by_scope(gateway_factory, workdir: Path) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory()
    with gw.client(gw.key(tools="simple")) as simple, gw.client(gw.key()) as full, \
            gw.client(gw.key("read")) as reader:
        assert [t["name"] for t in simple.list_tools()][-3:] == ["upload", "download", "files"]
        assert [t["name"] for t in full.list_tools()][-3:] == ["upload", "download", "files"]
        tools = {t["name"]: t for t in reader.list_tools()}
        assert "download" in tools and "files" in tools and "upload" not in tools
        for tool in ("upload", "download", "files"):
            schema = next(t for t in full.list_tools() if t["name"] == tool)
            assert schema["inputSchema"]["additionalProperties"] is False and "outputSchema" in schema
        team = open_team(simple, name="t96")
        res = err(reader.call("upload", {"team": team, "path": "a.txt", "content": b64(b"x")}))
        assert res["code"] == "insufficient_scope" and res["scope"] == "run"
        assert err(simple.call("upload", {"team": team, "path": "a.txt", "content": b64(b"x"), "foo": 1}))[
            "field"] == "foo"
        assert err(simple.call("upload", {"team": team, "content": b64(b"x")}))["field"] == "path"
        job = run(simple, workdir, "token-file w96.json\nwait", name="t96-w")
        with gw.client(token_of(workdir, "w96.json")) as worker:
            assert not {"upload", "download", "files"} & {t["name"] for t in worker.list_tools()}
            res = err(worker.call("upload", {"team": team, "path": "a.txt", "content": b64(b"x")}))
            assert res["code"] == "insufficient_scope"
        simple.call("stop", {"job": job["job"]})
    off = gateway_factory(config={"files": {"enabled": False}})
    with off.client(off.key(tools="simple")) as client:
        assert not {"upload", "download", "files"} & {t["name"] for t in client.list_tools()}
        with pytest.raises(RpcError) as unknown:
            client.call_raw("upload", {"team": "1.1", "path": "a", "content": ""})
        assert unknown.value.code == -32602 and "unknown tool" in str(unknown.value.message)
    route = off.base + "/mcp/files/" + "A" * 43
    assert httpx.get(route, headers={"Host": off.host}, trust_env=False).status_code == 404


def test_t0602_97_inline_round_trip(gateway: Gateway) -> None:
    root = team_root(gateway)
    with gateway.client(gateway.key(tools="simple")) as client:
        team = open_team(client, name="t97")
        data = bytes(range(256)) * 3
        up = client.call("upload", {"team": team, "path": "in/data.bin", "content": b64(data)})
        assert up == {"path": "in/data.bin", "size": len(data), "digest": sha(data)}
        assert (root / team / "in" / "data.bin").read_bytes() == data
        down = client.call("download", {"team": team, "path": "in/data.bin", "inline": True})
        assert base64.b64decode(down["content"]) == data and down["size"] == len(data) and down["digest"] == sha(data)
        assert "url" not in down
        listing = client.call("files", {"team": team})
        assert listing["folder"] == os.path.realpath(root / team)
        assert [(e["path"], e["type"]) for e in mine(listing["entries"])] == [("in", "dir")]
        sub = client.call("files", {"team": team, "path": "in"})
        (entry,) = sub["entries"]
        assert entry["path"] == "in/data.bin" and entry["size"] == len(data) and entry["type"] == "file"
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", entry["modified"])
        assert MARKER not in [e["path"] for e in listing["entries"]]
        assert err(client.call("files", {"team": team, "path": "nope"}))["code"] == "not_found"
        assert err(client.call("download", {"team": team, "path": "missing.txt"}))["code"] == "not_found"
        assert err(client.call("download", {"team": team, "path": "in"}))["code"] == "not_found"
        assert err(client.call("upload", {"team": team, "path": "x", "content": "@@@"}))["field"] == "content"
    rows = {r["action"]: r for r in gateway.query("SELECT * FROM audit WHERE action LIKE 'file:%' ORDER BY id")}
    assert rows["file:upload"]["outcome"] == "ok" and rows["file:download"]["outcome"] == "ok"
    detail = rows["file:upload"]["detail"]
    assert detail["digest"] == sha(data) and detail["size"] == len(data) and detail["path"] == "in/data.bin"
    assert rows["file:download"]["detail"]["digest"] == sha(data) and detail["team"] == team
    assert team in rows["file:upload"]["target"] and "in/data.bin" in rows["file:upload"]["target"]
    tool_rows = gateway.query("SELECT detail FROM audit WHERE action = 'tool:upload'")
    assert tool_rows and all(b64(data) not in json.dumps(r["detail"]) for r in tool_rows)    # no file bytes in the audit table


def test_t0602_98_ticket_upload_then_download(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"public_path": "/agents"})
    root = team_root(gw)
    data = os.urandom(300_000)
    with gw.client(gw.key(tools="simple")) as client:
        team = open_team(client, name="t98")
        ticket = client.call("upload", {"team": team, "path": "big/input é.bin"})
        match = TICKET_URL.match(ticket["url"])
        assert match and match[1] == "/mcp" and ticket["url"].startswith(f"http://127.0.0.1:{gw.port}/mcp/files/")
        assert ticket["method"] == "PUT" and ticket["form_url"] == ticket["url"] + "/form"
        assert ticket["maxSize"] == 100 * 1024 * 1024 and re.fullmatch(r"\d{4}-.*Z", ticket["expiresAt"])
        put = fetch(gw, ticket["url"], "PUT", content=data)
        assert put.status_code == 201 and put.json() == {"path": "big/input é.bin", "size": len(data),
                                                          "digest": sha(data)}
        assert (root / team / "big" / "input é.bin").read_bytes() == data
        assert not [p for p in (root / team / "big").iterdir() if p.name.startswith(".gw-upload")]
        down = client.call("download", {"team": team, "path": "big/input é.bin"})
        assert down["size"] == len(data) and down["digest"] == sha(data) and "content" not in down
        got = fetch(gw, down["url"])
        assert got.status_code == 200 and got.content == data
        assert got.headers["content-type"] == "application/octet-stream"
        assert got.headers["content-disposition"] == "attachment; filename*=UTF-8''input%20%C3%A9.bin"
        assert got.headers["x-content-type-options"] == "nosniff" and got.headers["cache-control"] == "no-store"
        assert int(got.headers["content-length"]) == len(data)
        # a call that came through the public host gets the public HTTPS URL, on `public_path` when set
        public = client.call("download", {"team": team, "path": "big/input é.bin"}, headers={"Host": "gw.example.test"})
        assert public["url"].startswith(f"https://{PUBLIC}/agents/files/")
        assert fetch(gw, public["url"], host=PUBLIC).content == data
        assert fetch(gw, public["url"].replace("/agents/", "/mcp/"), host=PUBLIC).status_code == 404   # used
        again = client.call("download", {"team": team, "path": "big/input é.bin"},
                            headers={"Host": "gw.example.test"})
        assert fetch(gw, again["url"].replace("/agents/", "/mcp/"), host=PUBLIC).content == data   # both paths serve
    rows = gw.query("SELECT action, outcome, detail FROM audit WHERE action LIKE 'file:%' ORDER BY id")
    assert [(r["action"], r["outcome"]) for r in rows[:2]] == [("file:upload", "ok"), ("file:download", "ok")]
    assert rows[0]["detail"]["digest"] == sha(data) and rows[1]["detail"]["digest"] == sha(data)
    assert rows[1]["detail"]["via"] == "ticket" and rows[1]["detail"]["size"] == len(data)


def test_t0602_99_single_use_and_expiry(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"files": {"ticket_ttl_s": 60}})
    with gw.client(gw.key(tools="simple")) as client:
        team = open_team(client, name="t99")
        up = client.call("upload", {"team": team, "path": "once.txt"})
        assert fetch(gw, up["url"], "PUT", content=b"one").status_code == 201
        assert fetch(gw, up["url"], "PUT", content=b"two").status_code == 404           # used
        assert fetch(gw, up["form_url"]).status_code == 404
        old = client.call("upload", {"team": team, "path": "late.txt"})
        down = client.call("download", {"team": team, "path": "once.txt"})
        gw.advance(59)
        assert fetch(gw, down["url"]).content == b"one"
        assert fetch(gw, down["url"]).status_code == 404                                  # used
        gw.advance(2)
        assert fetch(gw, old["url"], "PUT", content=b"x").status_code == 404              # expired
        assert fetch(gw, old["form_url"]).status_code == 404
        stale = client.call("download", {"team": team, "path": "once.txt"})
        gw.advance(61)
        assert fetch(gw, stale["url"]).status_code == 404
        for bad in ("A" * 43, "short", "A" * 43 + "/x", "../" + "A" * 40):
            assert fetch(gw, f"http://x/mcp/files/{bad}").status_code == 404
        res = fetch(gw, down["url"])
        assert res.status_code == 404 and res.content == b""                              # no detail
        # a failed upload consumes the ticket too: a refused overwrite needs a new ticket
        ticket = client.call("upload", {"team": team, "path": "keep.txt2"})
        client.call("upload", {"team": team, "path": "keep.txt2", "content": b64(b"race")})
        assert fetch(gw, ticket["url"], "PUT", content=b"v2").status_code == 409
        assert fetch(gw, ticket["url"], "PUT", content=b"v2").status_code == 404
    assert gw.query("SELECT outcome FROM audit WHERE action = 'file:upload' ORDER BY id")[-1]["outcome"] == "conflict"


def test_t0203_52_path_escapes_refused(gateway: Gateway, workdir: Path, tmp_path: Path) -> None:
    root = team_root(gateway)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    with gateway.client(gateway.key(tools="simple")) as client:
        team = open_team(client, name="t100")
        folder = root / team
        (folder / "link").symlink_to(outside)
        (folder / "file-link").symlink_to(outside / "secret.txt")
        (folder / "inside-target.txt").write_text("ok")
        (folder / "inside-link").symlink_to(folder / "inside-target.txt")
        (folder / "sub").mkdir()
        (folder / "sub" / "to-data").symlink_to(gateway.data_dir)
        bad = ["../x.txt", "a/../../x.txt", "/etc/passwd", "a\x00b", "link/x.txt", "link/new/x.txt", "file-link",
               "sub/to-data/gateway.db", "a\\b", ".", ""]
        for path in bad:
            for tool, extra in (("upload", {"content": b64(b"x")}), ("upload", {}), ("download", {}),
                                ("download", {"inline": True})):
                res = err(client.call(tool, {"team": team, "path": path, **extra}))
                assert res["code"] in ("invalid_argument", "not_found"), (tool, path, res)
        assert err(client.call("upload", {"team": team, "path": MARKER, "content": b64(b"x")}))["field"] == "path"
        assert (outside / "secret.txt").read_text() == "secret" and sorted(p.name for p in outside.iterdir()) == [
            "secret.txt"]
        assert err(client.call("files", {"team": team, "path": "../"}))["code"] == "invalid_argument"
        assert err(client.call("files", {"team": team, "path": "link"}))["code"] == "invalid_argument"
        assert err(client.call("files", {"team": team, "path": "sub/to-data"}))["code"] == "invalid_argument"
        # a symlink that stays inside the folder reads fine, but is never written through
        assert base64.b64decode(client.call("download", {"team": team, "path": "inside-link",
                                                         "inline": True})["content"]) == b"ok"
        res = err(client.call("upload", {"team": team, "path": "inside-link", "content": b64(b"z"),
                                         "overwrite": True}))
        assert res["code"] == "invalid_argument" and (folder / "inside-target.txt").read_text() == "ok"
        entries = {e["path"]: e["type"] for e in client.call("files", {"team": team})["entries"]}
        assert entries["link"] == "link" and entries["inside-link"] == "link" and entries["sub"] == "dir"
        # a ticket re-checks at transfer time: a link planted after the ticket was issued is refused
        ticket = client.call("upload", {"team": team, "path": "later/x.txt"})
        (folder / "later").symlink_to(outside)
        assert fetch(gateway, ticket["url"], "PUT", content=b"x").status_code == 400
        assert not (outside / "x.txt").exists()
        down = client.call("download", {"team": team, "path": "inside-target.txt"})
        (folder / "inside-target.txt").unlink()
        (folder / "inside-target.txt").symlink_to(outside / "secret.txt")
        assert fetch(gateway, down["url"]).status_code == 404


def test_t0203_53_overwrite_refused_unless_asked(gateway: Gateway) -> None:
    root = team_root(gateway)
    with gateway.client(gateway.key(tools="simple")) as client:
        team = open_team(client, name="t101")
        client.call("upload", {"team": team, "path": "r.txt", "content": b64(b"first")})
        res = err(client.call("upload", {"team": team, "path": "r.txt", "content": b64(b"second")}))
        assert res["code"] == "conflict" and res["reason"] == "exists"
        assert (root / team / "r.txt").read_bytes() == b"first"
        res = err(client.call("upload", {"team": team, "path": "r.txt"}))                  # refused at ticket time
        assert res["code"] == "conflict"
        res = err(client.call("upload", {"team": team, "path": "r.txt", "content": b64(b"s"), "overwrite": False}))
        assert res["code"] == "conflict"
        up = client.call("upload", {"team": team, "path": "r.txt", "content": b64(b"second"), "overwrite": True})
        assert up["digest"] == sha(b"second") and (root / team / "r.txt").read_bytes() == b"second"
        ticket = client.call("upload", {"team": team, "path": "r.txt", "overwrite": True})
        assert fetch(gateway, ticket["url"], "PUT", content=b"third").status_code == 201
        assert (root / team / "r.txt").read_bytes() == b"third"
        (root / team / "d").mkdir()
        assert err(client.call("upload", {"team": team, "path": "d", "content": b64(b"x"), "overwrite": True})
                   )["code"] == "invalid_argument"
        assert sorted(p.name for p in (root / team).iterdir() if p.name != ".fake-sessions") == [MARKER, "d", "r.txt"]


def test_t0203_54_size_limits(gateway_factory) -> None:  # type: ignore[no-untyped-def]
    gw = gateway_factory(config={"files": {"max_upload_mb": 1, "inline_max_kb": 4}})
    root = team_root(gw)
    limit = 1024 * 1024

    def chunks(total: int) -> Iterator[bytes]:
        for _ in range(total // 65536):
            yield b"x" * 65536

    with gw.client(gw.key(tools="simple")) as client:
        team = open_team(client, name="t102")
        res = err(client.call("upload", {"team": team, "path": "i.bin", "content": b64(b"x" * 4097)}))
        assert res["code"] == "invalid_argument" and res["field"] == "content" and "inline_max_kb" in res["message"]
        assert client.call("upload", {"team": team, "path": "i.bin", "content": b64(b"x" * 4096)})["size"] == 4096
        big = root / team / "big.bin"
        big.write_bytes(b"y" * 5000)
        down = client.call("download", {"team": team, "path": "big.bin", "inline": True})
        assert "content" not in down and down["url"] and down["size"] == 5000          # over inline_max_kb: a URL
        ticket = client.call("upload", {"team": team, "path": "p1.bin"})
        assert ticket["maxSize"] == limit
        assert fetch(gw, ticket["url"], "PUT", content=b"x" * (limit + 1)).status_code == 413
        assert not (root / team / "p1.bin").exists()
        ticket = client.call("upload", {"team": team, "path": "p2.bin"})
        assert fetch(gw, ticket["url"], "PUT", content=chunks(limit + 65536)).status_code == 413   # no Content-Length
        assert not (root / team / "p2.bin").exists()
        assert not [p for p in (root / team).iterdir() if p.name.startswith(".gw-upload")]
        ticket = client.call("upload", {"team": team, "path": "p3.bin"})
        assert fetch(gw, ticket["url"], "PUT", content=chunks(limit)).status_code == 201     # exactly the limit
        assert (root / team / "p3.bin").stat().st_size == limit
        ticket = client.call("upload", {"team": team, "path": "p4.bin"})
        assert fetch(gw, ticket["url"], "PUT", content=b"").status_code == 201               # an empty file is fine
        assert (root / team / "p4.bin").read_bytes() == b""
    assert "too_large" in [r["outcome"] for r in gw.query("SELECT outcome FROM audit WHERE action = 'file:upload'")]


def test_t0203_55_team_belongs_to_caller(gateway: Gateway) -> None:
    with gateway.client(gateway.key(tools="simple", principal="alice")) as alice, \
            gateway.client(gateway.key(tools="simple", principal="bob")) as bob:
        team = open_team(alice, name="t103")
        alice.call("upload", {"team": team, "path": "mine.txt", "content": b64(b"a")})
        for tool, args in (("upload", {"path": "x.txt", "content": b64(b"x")}), ("upload", {"path": "x.txt"}),
                           ("download", {"path": "mine.txt"}), ("files", {})):
            res = err(bob.call(tool, {"team": team, **args}))
            assert res["code"] == "not_found", (tool, res)
        assert err(bob.call("files", {"team": "9.9"}))["code"] == "not_found"
        assert err(bob.call("files", {"team": "x"}))["code"] == "invalid_argument"
        assert err(alice.call("files", {"team": "9.9"}))["code"] == "not_found"
        # a ticket is bound to its folder: bob's own team is another folder, so the same path is another file
        other = open_team(bob, name="t103-b")
        assert other != team
        assert err(bob.call("download", {"team": other, "path": "mine.txt"}))["code"] == "not_found"


def test_t0203_56_upload_form_page(gateway: Gateway) -> None:
    root = team_root(gateway)
    with gateway.client(gateway.key(tools="simple")) as client:
        team = open_team(client, name="t104")
        ticket = client.call("upload", {"team": team, "path": "form <b>.txt"})
        page = fetch(gateway, ticket["form_url"])
        assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
        csp = page.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "script-src 'sha256-" in csp and "unsafe-inline" not in csp
        assert "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert page.headers["cache-control"] == "no-store" and page.headers["referrer-policy"] == "no-referrer"
        text = page.text
        assert 'type="file"' in text and "form &lt;b&gt;.txt" in text and "<b>" not in text
        assert not re.search(r"(src|href)=\"https?:", text) and "<link" not in text       # no external assets
        assert fetch(gateway, ticket["form_url"]).status_code == 200                        # viewing does not consume
        assert fetch(gateway, ticket["form_url"], "POST").status_code == 404
        # the page's fallback: a multipart POST to the ticket
        files = {"file": ("whatever.txt", b"from a browser", "text/plain")}
        post = fetch(gateway, ticket["url"], "POST", files=files, headers={"Accept": "text/html"})
        assert post.status_code == 201 and "Uploaded" in post.text and post.headers["content-type"].startswith(
            "text/html")
        assert (root / team / "form <b>.txt").read_bytes() == b"from a browser"
        assert fetch(gateway, ticket["form_url"]).status_code == 404
        second = client.call("upload", {"team": team, "path": "m.bin"})
        post = fetch(gateway, second["url"], "POST", files={"file": ("m", b"json please")})
        assert post.status_code == 201 and post.json()["digest"] == sha(b"json please")
        third = client.call("upload", {"team": team, "path": "n.bin"})
        assert fetch(gateway, third["url"], "POST", data={"a": "b"}).status_code in (400, 411)
        # a download ticket has no form page and takes no PUT
        down = client.call("download", {"team": team, "path": "m.bin"})
        assert fetch(gateway, down["url"] + "/form").status_code == 404
        assert fetch(gateway, down["url"], "PUT", content=b"x").status_code == 405
        assert fetch(gateway, down["url"]).content == b"json please"


def test_t0203_57_team_folder_or_project_folder(gateway: Gateway, workdir: Path) -> None:
    root = team_root(gateway)
    with gateway.client(gateway.key(tools="simple")) as client:
        shared = open_team(client, name="t105-a")                                         # 1.1: the team folder
        client.call("upload", {"team": shared, "path": "in.txt", "content": b64(b"team")})
        assert (root / shared / "in.txt").read_bytes() == b"team"
        project = open_team(client, workdir, name="t105-b")                               # 1.2: a project folder
        client.call("upload", {"team": project, "path": "in.txt", "content": b64(b"project")})
        assert (workdir / "in.txt").read_bytes() == b"project" and not (root / project).exists()
        listing = client.call("files", {"team": project})
        assert listing["folder"] == os.path.realpath(workdir) and "in.txt" in [e["path"] for e in listing["entries"]]
        # naming the team folder moves the team back; the project folder keeps its file
        back = run(client, root / project, "echo back", team=project, name="t105-c")
        assert client.wait_job(back["job"])["state"] == "done"
        assert client.call("files", {"team": project})["folder"] == os.path.realpath(root / project)
        assert mine(client.call("files", {"team": project})["entries"]) == []
        assert (workdir / "in.txt").is_file()
        # the folder is the one new sessions use: a worker of the team writes there and the client downloads it
        job = run(client, None, "write out.txt from-worker", team=shared, name="t105-d")
        assert client.wait_job(job["job"])["state"] == "done"
        got = client.call("download", {"team": shared, "path": "out.txt", "inline": True})
        assert base64.b64decode(got["content"]).strip() == b"from-worker"


def test_t0203_58_http_guard_and_cors(gateway: Gateway) -> None:
    with gateway.client(gateway.key(tools="simple")) as client:
        team = open_team(client, name="t106")
        client.call("upload", {"team": team, "path": "c.txt", "content": b64(b"cors")})
        ticket = client.call("download", {"team": team, "path": "c.txt"})
        assert fetch(gateway, ticket["url"], host="evil.test").status_code == 421
        res = fetch(gateway, ticket["url"], headers={"Origin": "https://evil.test"})
        assert res.status_code == 403
        pre = fetch(gateway, ticket["url"], "OPTIONS", headers={"Origin": "https://client.example.test",
                                                                  "Access-Control-Request-Method": "PUT"})
        assert pre.status_code == 204 and pre.headers["access-control-allow-origin"] == "https://client.example.test"
        assert "PUT" in pre.headers["access-control-allow-methods"]
        res = fetch(gateway, ticket["url"], headers={"Origin": "https://client.example.test"})
        assert res.status_code == 200 and res.content == b"cors"
        assert res.headers["access-control-allow-origin"] == "https://client.example.test"
        assert "content-disposition" in res.headers["access-control-expose-headers"].lower()
        # the page's own origin is accepted (its PUT carries Origin), but gets no CORS grant
        up = client.call("upload", {"team": team, "path": "d.txt"})
        own = f"http://{gateway.host}"
        res = fetch(gateway, up["url"], "PUT", content=b"own", headers={"Origin": own})
        assert res.status_code == 201 and "access-control-allow-origin" not in res.headers
        # the MCP endpoint itself keeps its rules: no key, no answer; a ticket URL never accepts a key query
        assert httpx.post(gateway.url, json={}, headers={"Host": gateway.host}, trust_env=False).status_code == 401
        assert httpx.get(gateway.base + "/mcp/files", headers={"Host": gateway.host}, trust_env=False
                         ).status_code == 404
