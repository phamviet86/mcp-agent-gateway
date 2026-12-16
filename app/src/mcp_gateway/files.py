"""The file channel: `upload`, `download`, and `files`, and the one-time URLs beside the MCP endpoint.

MCP has no usable file transfer yet, so a client moves files in and out of a team's current folder in two ways:
inline as base64 for a small file, or through a one-time ticket URL `<endpoint>/files/<token>` for a large one.
The token is the credential of the URL; the tool call that issued it was authorized with the client's key and
the team must belong to that key. A ticket lives in memory only, is bound to one folder, path, direction, and
maximum size, works once, and expires after `[files].ticket_ttl_s`.

The folder is the team's current folder (`TeamJobEngine.team_files_folder`). Every path is relative, has no `..`
segment, resolves inside the folder (a symlink that leaves it is refused), and never reaches the gateway's data
or configuration folder. A write goes to a temporary file in the target folder and is renamed into place.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import errno
import hashlib
import html
import logging
import os
import re
import secrets
import stat
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

from gw_jobs import Caller, EngineError, JobEngine
from gw_jobs.workspaces import MARKER, ensure_team_dir, is_team_dir
from gw_store import Store, iso
from gw_tooling.front import CallContext
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from mcp_gateway.clock import Clock
from mcp_gateway.settings import Settings

log = logging.getLogger("mcp_gateway.files")

MAX_TICKETS = 1000
LIST_CAP = 500
CHUNK = 1024 * 1024
MULTIPART_OVERHEAD = 1024 * 1024        # headers and boundaries of a multipart upload, beyond the file itself
TOKEN = r"[A-Za-z0-9_-]{43}"
Direction = Literal["upload", "download"]

FORM_STYLE = ("body{font:16px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:34rem;padding:0 1rem}"
              "code{background:#eee;padding:0 .25em}button{margin-left:.5rem}")
FORM_SCRIPT = (
    "const f=document.getElementById('f'),o=document.getElementById('out');"
    "f.addEventListener('submit',async e=>{e.preventDefault();const file=f.elements.file.files[0];"
    "if(!file)return;o.textContent='Uploading...';"
    "try{const r=await fetch(f.action,{method:'PUT',body:file});"
    "const j=await r.json().catch(()=>({}));"
    "o.textContent=r.ok?'Uploaded '+j.path+' ('+j.size+' bytes).':"
    "'Failed: '+((j.error&&j.error.message)||r.status);"
    "if(r.ok)f.elements.go.disabled=true}catch(x){o.textContent='Failed: '+x}});")


def _csp_hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


FORM_CSP = ("default-src 'none'; script-src " + _csp_hash(FORM_SCRIPT) + "; style-src " + _csp_hash(FORM_STYLE)
            + "; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
SAFE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


@dataclass
class Ticket:
    token: str
    direction: Direction
    folder: str                 # real path of the team's folder when the ticket was issued
    segments: list[str]         # the relative path, normalized
    max_size: int               # upload: bytes accepted
    expires: float              # clock time
    overwrite: bool
    team: str
    principal: str
    key_id: str | None
    correlation: str

    @property
    def path(self) -> str:
        return "/".join(self.segments)


class TooLarge(Exception):
    pass


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def invalid(field: str, message: str) -> EngineError:
    return EngineError("invalid_argument", message, field=field)


def split_path(raw: str, field: str = "path") -> list[str]:
    """The segments of a relative path; refuse an absolute path, `..`, NUL, backslash, and an empty path."""
    if "\x00" in raw:
        raise invalid(field, f"{field} may not contain a NUL byte")
    if raw.startswith("/") or "\\" in raw:
        raise invalid(field, f"{field} must be relative to the team's folder, with / separators")
    segments = [s for s in raw.split("/") if s not in ("", ".")]
    if any(s == ".." for s in segments):
        raise invalid(field, f"{field} may not contain .. segments")
    if not segments:
        raise invalid(field, f"{field} must name a file")
    return segments


def os_failure(exc: OSError, path: str) -> EngineError:
    if exc.errno == errno.ENOENT:
        return EngineError("not_found", f"no such file or folder: {path}", handle=path)
    if exc.errno in (errno.ENAMETOOLONG, errno.ENOTDIR, errno.EISDIR, errno.EEXIST, errno.ELOOP):
        return invalid("path", f"{path} cannot be used: {exc.strerror}")
    return EngineError("conflict", f"{path}: {exc.strerror or exc}", reason="file system error")


class Writer:
    """One atomic write: a temporary file next to the target, renamed into place by `commit`."""

    def __init__(self, channel: FileChannel, folder: str, segments: list[str], overwrite: bool, max_size: int) -> None:
        self.channel = channel
        self.folder = folder
        self.segments = segments
        self.overwrite = overwrite
        self.max_size = max_size
        self.size = 0
        self.digest = hashlib.sha256()
        self.fd: int | None = None
        self.tmp: str | None = None
        self.final = ""

    def open(self) -> None:
        if self.segments[-1] == MARKER:
            raise invalid("path", f"{MARKER} is reserved")
        parent, self.final = self.channel.target(self.folder, self.segments)
        try:
            os.makedirs(parent, mode=0o755, exist_ok=True)
        except OSError as exc:
            raise os_failure(exc, "/".join(self.segments[:-1])) from exc
        # the folders now exist: resolve again, so a link made meanwhile cannot lead out
        parent, self.final = self.channel.target(self.folder, self.segments)
        self.channel.check_final(self.final, self.overwrite)
        try:
            self.fd, self.tmp = tempfile.mkstemp(prefix=".gw-upload-", dir=parent)
        except OSError as exc:
            raise os_failure(exc, "/".join(self.segments)) from exc

    def write(self, chunk: bytes) -> None:
        assert self.fd is not None
        self.size += len(chunk)
        if self.size > self.max_size:
            raise TooLarge
        self.digest.update(chunk)
        view = memoryview(chunk)
        while view:
            view = view[os.write(self.fd, view):]

    def commit(self) -> tuple[int, str]:
        assert self.fd is not None and self.tmp is not None
        os.fchmod(self.fd, 0o644)
        os.close(self.fd)
        self.fd = None
        try:
            if self.overwrite:
                self.channel.check_final(self.final, True)
                os.replace(self.tmp, self.final)
            else:
                os.link(self.tmp, self.final)      # fails when the target appeared meanwhile; never overwrites
                os.unlink(self.tmp)
        except FileExistsError as exc:
            raise EngineError("conflict", f"{'/'.join(self.segments)} exists; pass overwrite: true to replace it",
                              reason="exists") from exc
        except OSError as exc:
            raise os_failure(exc, "/".join(self.segments)) from exc
        finally:
            self.tmp_cleanup()
        return self.size, "sha256:" + self.digest.hexdigest()

    def tmp_cleanup(self) -> None:
        if self.tmp is not None:
            try:
                os.unlink(self.tmp)
            except OSError:
                pass
            self.tmp = None

    def abort(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        self.tmp_cleanup()


class FileChannel:
    """The three tools and the HTTP side of the tickets; also the `FileGate` of the guard."""

    def __init__(self, settings: Settings, store: Store, engine: JobEngine, clock: Clock) -> None:
        self.settings = settings
        self.store = store
        self.engine = engine
        self.clock = clock
        self.tickets: dict[str, Ticket] = {}
        self.prefixes = tuple(dict.fromkeys(p for p in ("/mcp", settings.public_path) if p))
        self.route = re.compile("^(?:" + "|".join(re.escape(p) for p in self.prefixes) + ")/files/(" + TOKEN
                                + r")(/form)?$")
        self.gateway_dirs = (os.path.realpath(settings.data_dir), os.path.realpath(settings.config_dir))
        # Team folders in the default root <data folder>/teams are data the clients work in (ADR 0027): a path
        # strictly inside that root is not a gateway folder.
        self.team_area = os.path.realpath(settings.workspace_root) if settings.workspace_root else None

    # ---- limits and URLs ----------------------------------------------------------------------

    @property
    def max_size(self) -> int:
        return self.settings.files_max_upload_mb * 1024 * 1024

    @property
    def inline_max(self) -> int:
        return self.settings.files_inline_max_kb * 1024

    def base_url(self, local: bool) -> str:
        """`<public base><endpoint path>`: the public HTTPS URL for a call that came through it, else loopback."""
        if local or not self.settings.public_hostname:
            return self.settings.mcp_url
        return f"https://{self.settings.public_hostname}{self.settings.public_path or '/mcp'}"

    # ---- path safety (synchronous; call through a thread) -------------------------------------

    def _gateway_check(self, real: str, field: str = "path") -> None:
        if self.team_area and real != self.team_area and inside(real, self.team_area):
            return
        if any(inside(real, g) or inside(g, real) for g in self.gateway_dirs):
            raise invalid(field, "that path is in a gateway folder")

    def target(self, folder: str, segments: list[str]) -> tuple[str, str]:
        """The real parent folder of the target and the target's path; the parent must stay inside `folder`."""
        parent = os.path.realpath(os.path.join(folder, *segments[:-1]))
        if not inside(parent, folder):
            raise invalid("path", "path leaves the team's folder")
        self._gateway_check(parent)
        return parent, os.path.join(parent, segments[-1])

    def check_final(self, final: str, overwrite: bool) -> None:
        try:
            mode = os.lstat(final).st_mode
        except FileNotFoundError:
            return
        except OSError as exc:
            raise os_failure(exc, final) from exc
        if stat.S_ISLNK(mode):
            raise invalid("path", "path is a symlink; the gateway never writes through one")
        if not stat.S_ISREG(mode):
            raise invalid("path", "path is a folder or a special file")
        if not overwrite:
            raise EngineError("conflict", "the file exists; pass overwrite: true to replace it", reason="exists")

    def readable(self, folder: str, segments: list[str]) -> tuple[str, os.stat_result]:
        """The real path and stat of a regular file inside `folder`; `not_found` when there is none."""
        real = os.path.realpath(os.path.join(folder, *segments))
        if not inside(real, folder) or real == folder:
            raise invalid("path", "path leaves the team's folder")
        self._gateway_check(real)
        try:
            info = os.stat(real)
        except OSError as exc:
            raise os_failure(exc, "/".join(segments)) from exc
        if not stat.S_ISREG(info.st_mode):
            raise EngineError("not_found", f"{'/'.join(segments)} is not a file", handle="/".join(segments))
        return real, info

    @staticmethod
    def digest_of(real: str) -> str:
        h = hashlib.sha256()
        with open(real, "rb") as handle:
            while chunk := handle.read(CHUNK):
                h.update(chunk)
        return "sha256:" + h.hexdigest()

    # ---- tickets ------------------------------------------------------------------------------

    def issue(self, direction: Direction, folder: str, segments: list[str], max_size: int, overwrite: bool,
              team: str, ctx: CallContext) -> Ticket:
        now = self.clock.now()
        for token in [t for t, ticket in self.tickets.items() if ticket.expires <= now]:
            del self.tickets[token]
        if len(self.tickets) >= MAX_TICKETS:
            raise EngineError("limit_exceeded", "too many open file tickets; use or wait out the existing ones",
                              limit="file tickets")
        ticket = Ticket(secrets.token_urlsafe(32), direction, folder, segments, max_size,
                        now + self.settings.files_ticket_ttl_s, overwrite, team, ctx.principal.id,
                        ctx.principal.key_id, ctx.correlation)
        self.tickets[ticket.token] = ticket
        return ticket

    def take(self, token: str) -> Ticket | None:
        """The live ticket, removed: a ticket works once, whatever the transfer's outcome."""
        ticket = self.tickets.pop(token, None)
        if ticket is None or ticket.expires <= self.clock.now():
            return None
        return ticket

    def peek(self, token: str) -> Ticket | None:
        ticket = self.tickets.get(token)
        if ticket is None:
            return None
        if ticket.expires <= self.clock.now():
            del self.tickets[token]
            return None
        return ticket

    # ---- audit --------------------------------------------------------------------------------

    async def audit(self, action: str, outcome: str, *, correlation: str, principal: str, key_id: str | None,
                    team: str, path: str, size: int | None, digest: str | None, via: str) -> None:
        try:
            await asyncio.to_thread(self.store.audit, correlation_id=correlation, actor="client", action=action,
                                    outcome=outcome, principal=principal, key_id=key_id, target=f"{team}:{path}",
                                    detail={"team": team, "path": path, "size": size, "digest": digest, "via": via})
        except Exception:  # noqa: BLE001
            log.exception("audit write failed for %s", action)

    # ---- the tools ----------------------------------------------------------------------------

    async def folder_of(self, caller: Caller, args: dict[str, Any]) -> tuple[str, str]:
        label = str(args["team"])
        return label, await self.engine.team_files_folder(caller, label)

    async def upload(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
        segments = split_path(str(args["path"]))
        overwrite = bool(args.get("overwrite", False))
        content = args.get("content")
        data = b""
        if content is not None:
            if len(content) * 3 // 4 > self.inline_max + 3:
                raise self._too_big_inline()
            try:
                data = base64.b64decode(str(content), validate=True)
            except (binascii.Error, ValueError) as exc:
                raise invalid("content", "content must be valid base64") from exc
            if len(data) > self.inline_max:
                raise self._too_big_inline()
        label, folder = await self.folder_of(caller, args)
        if content is not None:
            def write() -> tuple[int, str]:
                writer = Writer(self, folder, segments, overwrite, self.max_size)
                try:
                    writer.open()
                    writer.write(data)
                    return writer.commit()
                finally:
                    writer.abort()
            size, digest = await asyncio.to_thread(write)
            await self.audit("file:upload", "ok", correlation=ctx.correlation, principal=ctx.principal.id,
                             key_id=ctx.principal.key_id, team=label, path="/".join(segments), size=size,
                             digest=digest, via="inline")
            return {"path": "/".join(segments), "size": size, "digest": digest}
        await asyncio.to_thread(self._precheck, folder, segments, overwrite)
        ticket = self.issue("upload", folder, segments, self.max_size, overwrite, label, ctx)
        base = f"{self.base_url(ctx.local_host)}/files/{ticket.token}"
        return {"path": ticket.path, "url": base, "method": "PUT", "form_url": f"{base}/form",
                "expiresAt": iso(ticket.expires), "maxSize": ticket.max_size}

    def _too_big_inline(self) -> EngineError:
        return invalid("content", f"content is larger than inline_max_kb ({self.settings.files_inline_max_kb} KB); "
                                  "omit content to get an upload ticket")

    def _precheck(self, folder: str, segments: list[str], overwrite: bool) -> None:
        """Refuse at ticket time what the upload would refuse: a bad target, or an existing file."""
        if segments[-1] == MARKER:
            raise invalid("path", f"{MARKER} is reserved")
        _, final = self.target(folder, segments)
        self.check_final(final, overwrite)

    async def download(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
        segments = split_path(str(args["path"]))
        label, folder = await self.folder_of(caller, args)
        inline = bool(args.get("inline", False))

        def read() -> tuple[int, str, bytes | None]:
            real, info = self.readable(folder, segments)
            if inline and info.st_size <= self.inline_max:
                with open(real, "rb") as handle:
                    body = handle.read(self.inline_max + 1)
                return len(body), "sha256:" + hashlib.sha256(body).hexdigest(), body
            return info.st_size, self.digest_of(real), None
        size, digest, body = await asyncio.to_thread(read)
        out: dict[str, Any] = {"path": "/".join(segments), "size": size, "digest": digest}
        if body is not None:
            out["content"] = base64.b64encode(body).decode()
            await self.audit("file:download", "ok", correlation=ctx.correlation, principal=ctx.principal.id,
                             key_id=ctx.principal.key_id, team=label, path=out["path"], size=size, digest=digest,
                             via="inline")
            return out
        ticket = self.issue("download", folder, segments, size, False, label, ctx)
        out["url"] = f"{self.base_url(ctx.local_host)}/files/{ticket.token}"
        out["expiresAt"] = iso(ticket.expires)
        return out

    async def files(self, ctx: CallContext, caller: Caller, args: dict[str, Any]) -> dict[str, Any]:
        raw = str(args.get("path") or "")
        segments = split_path(raw + "/x")[:-1] if raw else []    # the same rules; "x" stands for a file name
        _, folder = await self.folder_of(caller, args)
        return await asyncio.to_thread(self._list, folder, segments)

    def _list(self, folder: str, segments: list[str]) -> dict[str, Any]:
        real = os.path.realpath(os.path.join(folder, *segments))
        if not inside(real, folder):
            raise invalid("path", "path leaves the team's folder")
        self._gateway_check(real)
        if not os.path.isdir(real):
            raise EngineError("not_found", f"no folder {'/'.join(segments) or '.'}", handle="/".join(segments))
        entries: list[dict[str, Any]] = []
        truncated = False
        try:
            with os.scandir(real) as scan:
                names = sorted(scan, key=lambda e: e.name)
        except OSError as exc:
            raise os_failure(exc, "/".join(segments)) from exc
        for entry in names:
            if entry.name == MARKER or entry.name.startswith(".gw-upload-"):
                continue
            if len(entries) >= LIST_CAP:
                truncated = True
                break
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            kind = "link" if stat.S_ISLNK(info.st_mode) else "dir" if stat.S_ISDIR(info.st_mode) else "file"
            entries.append({"path": os.path.relpath(entry.path, folder), "size": info.st_size,
                            "modified": iso(info.st_mtime), "type": kind})
        return {"folder": folder, "entries": entries, "truncated": truncated}

    # ---- HTTP: the FileGate of the guard ------------------------------------------------------

    def match(self, path: str) -> bool:
        return self.settings.files_enabled and self.route.match(path) is not None

    def cors(self, request: Request) -> dict[str, str]:
        origin = request.headers.get("origin")
        if origin is None or origin not in self.settings.allowed_origins:
            return {}
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin",
                "Access-Control-Allow-Methods": "GET, PUT, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type",
                "Access-Control-Expose-Headers": "Content-Disposition, Content-Length"}

    def _reply(self, request: Request, status: int, body: Any = None) -> Response:
        headers = {**SAFE_HEADERS, **self.cors(request)}
        if body is None:
            return Response(status_code=status, headers=headers)
        return JSONResponse(body, status_code=status, headers=headers)

    async def handle(self, request: Request) -> Response:
        found = self.route.match(request.url.path)
        if found is None:
            return Response(status_code=404, headers=SAFE_HEADERS)
        token, form = found.group(1), found.group(2) is not None
        method = request.method
        if method == "OPTIONS":
            return Response(status_code=204, headers={**SAFE_HEADERS, **self.cors(request)})
        ticket = self.peek(token)
        if ticket is None:
            return Response(status_code=404, headers=SAFE_HEADERS)
        if form:
            if ticket.direction != "upload" or method not in ("GET", "HEAD"):
                return Response(status_code=404, headers=SAFE_HEADERS)
            return self.form_page(request, ticket)
        if ticket.direction == "download":
            if method != "GET":
                return Response(status_code=405, headers={**SAFE_HEADERS, "Allow": "GET"})
            return await self.send_file(request, token)
        if method not in ("PUT", "POST"):
            return Response(status_code=405, headers={**SAFE_HEADERS, "Allow": "PUT, POST"})
        return await self.receive_file(request, token)

    def form_page(self, request: Request, ticket: Ticket) -> Response:
        action = html.escape(request.url.path.removesuffix("/form"), quote=True)
        limit_mb = max(1, ticket.max_size // (1024 * 1024))
        page = (
            "<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Upload a file</title>"
            f"<style>{FORM_STYLE}</style></head><body><h1>Upload a file</h1>"
            f"<p>The file is saved as <code>{html.escape(ticket.path)}</code> in the folder of team "
            f"<code>{html.escape(ticket.team)}</code>, up to {limit_mb} MB. This page works once.</p>"
            f"<form id=\"f\" method=\"post\" action=\"{action}\" enctype=\"multipart/form-data\">"
            "<input type=\"file\" name=\"file\" required><button name=\"go\" type=\"submit\">Upload</button></form>"
            f"<p id=\"out\" role=\"status\"></p><script>{FORM_SCRIPT}</script></body></html>")
        headers = {**SAFE_HEADERS, "Content-Security-Policy": FORM_CSP, "X-Frame-Options": "DENY"}
        return Response(page, media_type="text/html; charset=utf-8", headers=headers)

    # ---- download ----

    async def send_file(self, request: Request, token: str) -> Response:
        ticket = self.take(token)
        if ticket is None:
            return Response(status_code=404, headers=SAFE_HEADERS)
        try:
            real, info = await asyncio.to_thread(self.readable, ticket.folder, ticket.segments)
            fd = await asyncio.to_thread(os.open, real, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except (EngineError, OSError):
            await self.audit_ticket(ticket, "not_found", None, None)
            return Response(status_code=404, headers=SAFE_HEADERS)
        name = ticket.segments[-1]
        headers = {**SAFE_HEADERS, **self.cors(request), "Content-Length": str(info.st_size),
                   "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe="")}

        async def body() -> AsyncIterator[bytes]:
            digest = hashlib.sha256()
            sent = 0
            outcome = "ok"
            try:
                with os.fdopen(fd, "rb") as handle:
                    while sent < info.st_size:
                        chunk = await asyncio.to_thread(handle.read, min(CHUNK, info.st_size - sent))
                        if not chunk:
                            outcome = "truncated"
                            break
                        digest.update(chunk)
                        sent += len(chunk)
                        yield chunk
            except BaseException:
                outcome = "aborted"
                raise
            finally:
                await self.audit_ticket(ticket, outcome, sent, "sha256:" + digest.hexdigest())
        return StreamingResponse(body(), media_type="application/octet-stream", headers=headers)

    async def audit_ticket(self, ticket: Ticket, outcome: str, size: int | None, digest: str | None) -> None:
        await self.audit(f"file:{ticket.direction}", outcome, correlation=ticket.correlation,
                         principal=ticket.principal, key_id=ticket.key_id, team=ticket.team, path=ticket.path,
                         size=size, digest=digest, via="ticket")

    # ---- upload ----

    async def receive_file(self, request: Request, token: str) -> Response:
        ticket = self.take(token)        # consumed at once: a failed upload needs a new ticket
        if ticket is None:
            return Response(status_code=404, headers=SAFE_HEADERS)
        multipart = request.method == "POST"
        length = request.headers.get("content-length")
        declared = int(length) if length and length.isdigit() else None
        if multipart and declared is None:
            return await self._failure(request, ticket, 411, "length_required", "send a Content-Length")
        limit = ticket.max_size + (MULTIPART_OVERHEAD if multipart else 0)
        if declared is not None and declared > limit:
            return await self._failure(request, ticket, 413, "too_large", f"the file is larger than {ticket.max_size} bytes")
        writer = Writer(self, ticket.folder, ticket.segments, ticket.overwrite, ticket.max_size)
        try:
            await asyncio.to_thread(self._open_writer, writer, ticket)
            if multipart:
                await self.copy_multipart(request, writer)
            else:
                async for chunk in request.stream():
                    if chunk:
                        await asyncio.to_thread(writer.write, chunk)
            size, digest = await asyncio.to_thread(writer.commit)
        except TooLarge:
            writer.abort()
            return await self._failure(request, ticket, 413, "too_large", f"the file is larger than {ticket.max_size} bytes")
        except EngineError as failure:
            writer.abort()
            status = 409 if failure.code == "conflict" else 404 if failure.code == "not_found" else 400
            return await self._failure(request, ticket, status, failure.code, failure.message)
        except BaseException:
            writer.abort()
            await self.audit_ticket(ticket, "aborted", writer.size, None)
            raise
        await self.audit_ticket(ticket, "ok", size, digest)
        result = {"path": ticket.path, "size": size, "digest": digest}
        if multipart and "text/html" in request.headers.get("accept", ""):
            text = f"Uploaded {html.escape(ticket.path)} ({size} bytes). You can close this page."
            headers = {**SAFE_HEADERS, "Content-Security-Policy": "default-src 'none'"}
            return Response(f"<!doctype html><meta charset=\"utf-8\"><title>Uploaded</title><p>{text}</p>",
                            status_code=201, media_type="text/html; charset=utf-8", headers=headers)
        return self._reply(request, 201, result)

    @staticmethod
    def _open_writer(writer: Writer, ticket: Ticket) -> None:
        if not os.path.isdir(ticket.folder):
            # the team folder was cleaned after the ticket was issued: make it again, as a follow-up job does
            parent, name = os.path.split(ticket.folder)
            if not is_team_dir(parent, ticket.folder):
                raise EngineError("not_found", "the team's folder no longer exists", handle=ticket.team)
            ensure_team_dir(parent, name)
        writer.open()

    async def _failure(self, request: Request, ticket: Ticket, status: int, code: str, message: str) -> Response:
        await self.audit_ticket(ticket, code, None, None)
        if request.method == "POST" and "text/html" in request.headers.get("accept", ""):
            return Response(f"<!doctype html><meta charset=\"utf-8\"><title>Failed</title>"
                            f"<p>Upload failed: {html.escape(message)}</p>", status_code=status,
                            media_type="text/html; charset=utf-8",
                            headers={**SAFE_HEADERS, "Content-Security-Policy": "default-src 'none'"})
        return self._reply(request, status, {"error": {"code": code, "message": message}})

    async def copy_multipart(self, request: Request, writer: Writer) -> None:
        form = await request.form(max_files=1, max_fields=8)
        try:
            for value in form.values():
                if isinstance(value, str):
                    continue
                if value.size is not None and value.size > writer.max_size:
                    raise TooLarge
                while chunk := await value.read(CHUNK):
                    await asyncio.to_thread(writer.write, chunk)
                return
            raise EngineError("invalid_argument", "the form has no file part", field="file")
        finally:
            await form.close()

