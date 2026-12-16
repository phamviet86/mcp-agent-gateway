"""Team folders: one shared working folder per team under `[workspaces].root`, and their cleanup.

A new session that names no `cwd` works in its team's folder `<root>/<team label>`, such as
`~/.local/share/mcp-agent-gateway/teams/1.3` (the default root in the data folder since layout v3), so every worker and peer of the team reads and writes the same files.
The gateway removes a team folder once the team has no queued or running job and no activity for
`[workspaces].idle_days`; `gw-admin teams clean` removes them on demand.

Safety rules of the cleanup: it looks only at the direct children of the root; a child is removed only when
its name is a team label, it is a real folder and not a symlink, and it holds the marker file that the gateway
wrote when it made the folder. A `cwd` that a client names is never a team folder unless it is one of these.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

MARKER = ".mcp-agent-gateway-team"
LABEL_DIR = re.compile(r"^([1-9][0-9]*)\.([1-9][0-9]*)$")
MARKER_TEXT = ("This folder is the shared working folder of an mcp-agent-gateway team. The gateway removes it with "
               "everything in it after the team has been idle for [workspaces].idle_days.\n")


class WorkspaceStore(Protocol):
    def team_by_numbers(self, client_number: int, team_number: int) -> dict[str, Any] | None: ...
    def team_activity(self, team_id: int, cwd: str) -> tuple[int, float]: ...
    def archive_sessions_under(self, cwd: str) -> list[str]: ...


@dataclass(frozen=True)
class CleanResult:
    team: str
    path: str
    removed: bool
    reason: str                      # removed: "idle" or "forced"; kept: why
    archived_sessions: tuple[str, ...] = ()
    idle_s: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"team": self.team, "path": self.path, "removed": self.removed, "reason": self.reason,
                "archived_sessions": list(self.archived_sessions),
                "idle_s": None if self.idle_s is None else int(self.idle_s)}


def team_dir(root: str, label: str) -> str:
    if not LABEL_DIR.match(label):
        raise ValueError(f"not a team label: {label}")
    return os.path.join(root, label)


def is_team_dir(root: str | None, path: str) -> bool:
    """True when `path` is a team folder of `root`: a direct child whose name is a team label."""
    if not root:
        return False
    parent, name = os.path.split(os.path.normpath(path))
    return parent == os.path.normpath(root) and bool(LABEL_DIR.match(name))


def ensure_team_dir(root: str, label: str) -> str:
    """Create the team folder (and the root) when missing, with the marker file; return its real path.

    Refuses a team path that exists as a symlink or a file, so a link planted under the root cannot make the
    gateway hand out a folder elsewhere.
    """
    os.makedirs(root, mode=0o700, exist_ok=True)
    path = team_dir(root, label)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        mode = os.lstat(path).st_mode
        if not stat.S_ISDIR(mode):
            raise ValueError(f"{path} exists and is not a folder") from None
    marker = os.path.join(path, MARKER)
    if not os.path.lexists(marker):
        with open(marker, "w", encoding="utf-8") as handle:
            handle.write(MARKER_TEXT)
    return os.path.realpath(path)


def _removable(path: Path) -> str | None:
    """None when the folder may be removed, else the reason it is kept."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return "gone"
    if stat.S_ISLNK(mode):
        return "symlink"
    if not stat.S_ISDIR(mode):
        return "not a folder"
    if not os.path.isfile(path / MARKER) or os.path.islink(path / MARKER):
        return "no marker file"
    return None


def clean(store: WorkspaceStore, root: str | None, now: float, idle_s: int, *, team: str | None = None,
          force: bool = False, dry_run: bool = False,
          on_remove: Callable[[CleanResult], None] | None = None) -> list[CleanResult]:
    """Remove idle team folders under `root`; return one result per team folder looked at.

    `idle_s` 0 removes nothing unless `force`. `team` limits the pass to one label. `force` removes the folder
    whatever its idle time, but never while the team has a queued or running job. `dry_run` reports without
    removing. A folder whose team is unknown (a database made afresh) counts its idle time from the folder's
    own modification time.
    """
    if not root or not os.path.isdir(root):
        return []
    results: list[CleanResult] = []
    for entry in sorted(Path(root).iterdir(), key=lambda p: p.name):
        match = LABEL_DIR.match(entry.name)
        if not match or (team is not None and entry.name != team):
            continue
        path = str(entry)
        kept = _removable(entry)
        if kept is not None:
            results.append(CleanResult(entry.name, path, False, kept))
            continue
        row = store.team_by_numbers(int(match[1]), int(match[2]))
        if row is not None:
            active, last = store.team_activity(int(row["id"]), path)
        else:
            active, last = 0, entry.stat().st_mtime
        idle = max(0.0, now - last)
        if active:
            results.append(CleanResult(entry.name, path, False, "active jobs", idle_s=idle))
            continue
        if not force and (idle_s <= 0 or idle < idle_s):
            results.append(CleanResult(entry.name, path, False, "recent activity" if idle_s > 0 else
                                       "cleanup off", idle_s=idle))
            continue
        reason = "forced" if force and (idle_s <= 0 or idle < idle_s) else "idle"
        if dry_run:
            results.append(CleanResult(entry.name, path, False, f"dry run ({reason})", idle_s=idle))
            continue
        shutil.rmtree(entry)
        archived = tuple(store.archive_sessions_under(os.path.realpath(path)))
        result = CleanResult(entry.name, path, True, reason, archived, idle)
        results.append(result)
        if on_remove is not None:
            on_remove(result)
    return results
