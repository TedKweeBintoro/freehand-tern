"""Read-only Git inspection for the native chat's repository picker."""
import os
import selectors
import stat
import subprocess
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

import tern_sdk as tern
from tern_sdk import ui

from model_picker import ModelPicker


WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="git-review")
STATUS_LIMIT = 1024 * 1024
DIFF_LIMIT = 64 * 1024
ITEM_LIMIT = 500
STATUS_NAMES = {"M": "Modified", "A": "Added", "D": "Deleted", "T": "Type changed", "?": "New file"}


class GitError(Exception):
    pass


def git(root: Path, *args: str, limit: int = STATUS_LIMIT,
        codes: tuple[int, ...] = (0,)) -> tuple[bytes, bool]:
    # Always inspect the checkout containing the session directory, not an
    # alternate repository or index inherited from the launching shell.
    env = {k: v for k, v in os.environ.items() if k not in {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
        "GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS",
    }}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1")
    command = ["git", "--no-pager", "--no-optional-locks", "--literal-pathspecs",
               "-c", "core.fsmonitor=false", *args]
    try:
        with subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            deadline = monotonic() + 3
            try:
                data = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            raise subprocess.TimeoutExpired(command, 3)
                        part = os.read(proc.stdout.fileno(), min(65536, limit + 1 - len(data)))
                        if not part:
                            break
                        data.extend(part)
                        if len(data) > limit:
                            return bytes(data[:limit]), True
                if proc.wait(timeout=max(0, deadline - monotonic())) not in codes:
                    if args[0] == "rev-parse":
                        raise GitError("No Git working tree found for this session.")
                    raise GitError(f"Git could not read the {args[0]} for this checkout.")
                return bytes(data), False
            finally:
                if proc.poll() is None:
                    proc.kill()
    except FileNotFoundError:
        raise GitError("Git or the session directory could not be found.") from None
    except subprocess.TimeoutExpired:
        raise GitError("Git took too long. Try Refresh to retry.") from None
    except OSError as exc:
        raise GitError(f"Could not run Git: {exc.strerror or exc}") from None


def display(value: bytes) -> str:
    # Filenames may contain newlines, control characters, or non-UTF-8 bytes.
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in value.decode("utf-8", "surrogateescape"))


@dataclass(frozen=True)
class Change:
    path: bytes
    group: str
    status: str

    @property
    def id(self) -> str:
        return f"{self.group}:{self.path.hex()}"


@dataclass(frozen=True)
class Snapshot:
    root: Path
    branch: str
    upstream: str
    changes: list[Change]


def read_status(cwd: Path) -> Snapshot:
    raw_root, _ = git(cwd, "rev-parse", "--show-toplevel")
    root = Path(os.fsdecode(raw_root.removesuffix(b"\n")))
    raw, truncated = git(root, "status", "--porcelain=v2", "--branch", "-z", "--no-renames",
                         "--untracked-files=all", "--ignore-submodules=none")
    if truncated:
        raise GitError("The Git status is too large to display.")
    headers: dict[bytes, bytes] = {}
    changes: list[Change] = []
    for record in raw.split(b"\0"):
        if record.startswith(b"# "):
            key, _, value = record[2:].partition(b" ")
            headers[key] = value
        elif record.startswith(b"? "):
            changes.append(Change(record[2:], "Untracked", "?"))
        elif record.startswith(b"u "):
            _, xy, *_, path = record.split(b" ", 10)
            changes.append(Change(path, "Conflicts", xy.decode("ascii")))
        elif record.startswith(b"1 "):
            _, xy, *_, path = record.split(b" ", 8)
            for code, group in zip(xy.decode("ascii"), ("Staged", "Unstaged")):
                if code != ".":
                    changes.append(Change(path, group, code))
    branch, oid = headers.get(b"branch.head", b""), headers.get(b"branch.oid", b"")
    title = f"Detached HEAD at {display(oid[:8])}" if branch == b"(detached)" else display(branch)
    if oid == b"(initial)":
        title += " (no commits yet)"
    upstream = display(headers.get(b"branch.upstream", b""))
    if upstream:
        counts = headers.get(b"branch.ab", b"").split()
        if len(counts) == 2:
            upstream += f" · {int(counts[0])} ahead, {-int(counts[1])} behind"
    else:
        upstream = "No upstream"
    return Snapshot(root, title, upstream, changes)


def read_diff(root: Path, change: Change) -> tuple[str, bool]:
    path = os.fsdecode(change.path)
    options = ("--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short", "--no-renames")
    if change.group == "Untracked":
        target = root / path
        try:
            mode = target.lstat().st_mode
            if not target.parent.resolve().is_relative_to(root) or not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                raise GitError("This untracked path is not a regular file or symlink in the checkout.")
        except (OSError, RuntimeError):
            raise GitError("This path is no longer available. Refresh Git status.") from None
        raw, cut = git(root, "diff", "--no-index", *options, "--", "/dev/null", "./" + path,
                       limit=DIFF_LIMIT, codes=(0, 1))
    else:
        flags = ("--cached",) if change.group == "Staged" else ("--cc",) if change.group == "Conflicts" else ()
        raw, cut = git(root, "diff", *flags, *options, "--ignore-submodules=none", "--", path, limit=DIFF_LIMIT)
    return raw.decode("utf-8", "replace"), cut


class GitPanel(ModelPicker):
    def __init__(self, cwd: Path) -> None:
        super().__init__()
        self.cwd = cwd
        self.snapshot: Snapshot | None = None
        self.items: dict[str, Change] = {}
        self.preview = ""
        self.patch = ""
        self.truncated = False
        self.message = ""
        self.task: Future | None = None
        self.refresh()

    @property
    def shown(self) -> list[str]:
        query = self.query.casefold().strip()
        return [key for key, change in self.items.items() if query in display(change.path).casefold()][:ITEM_LIMIT]

    def cancel(self) -> None:
        if self.task is not None:
            self.task.cancel()

    def refresh(self) -> None:
        self.cancel()
        self.loading = True
        self.preview = self.patch = self.message = ""
        self.task = WORKER.submit(read_status, self.cwd)

    def inspect(self) -> None:
        if self.snapshot is not None and not self.loading and self.selected in self.shown:
            self.cancel()
            self.preview = self.selected
            self.patch = self.message = ""
            self.truncated = False
            self.task = WORKER.submit(read_diff, self.snapshot.root, self.items[self.selected])

    def poll(self) -> bool:
        if self.task is None or not self.task.done():
            return False
        task, self.task = self.task, None
        try:
            result = task.result()
            if self.loading:
                self.snapshot = result
                self.items = {change.id: change for group in ("Staged", "Unstaged", "Untracked", "Conflicts")
                              for change in result.changes if change.group == group}
                if self.selected not in self.shown:
                    self.selected = next(iter(self.shown), "")
            else:
                self.patch, self.truncated = result
        except GitError as exc:
            self.message = str(exc)
            if self.loading:
                self.snapshot = None
                self.items = {}
                self.selected = ""
        self.loading = False
        return True

    def view(self, current: str, effort: str) -> tern.Node:
        shown = self.shown
        order = []
        group = ""
        for key in shown:
            change = self.items[key]
            if group != change.group:
                group = change.group
                order.append({"group": group, "label": group})
            order.append(key)
        snapshot = self.snapshot
        subtitle = (f"{snapshot.branch} · {snapshot.upstream} · {len(self.items)} changes"
                    if snapshot else "Read-only checkout review")
        if len(shown) == ITEM_LIMIT and len(self.items) > ITEM_LIMIT:
            subtitle += " · Filter to find more"
        if self.preview and self.preview in self.items:
            change = self.items[self.preview]
            heading = f"{change.group} · {display(change.path)}"
            detail = ("Loading diff…" if self.task is not None else self.message or
                      ("Preview limited to 64 KiB." if self.truncated else "" if self.patch else
                       "No patch is available. Refresh if the file changed."))
        else:
            heading = display(os.fsencode(snapshot.root if snapshot else self.cwd))
            detail = "Choose a change to inspect its diff." if self.items else ""
        return ui.picker(
            ui.col(ui.text(heading, wrap="word"), ui.text(detail, tone="muted") if detail else None,
                   ui.code(self.patch, lang="diff", wrap=True) if self.patch else None, key="preview"),
            key="git", size="lg", preview="side", props={"anchor": "composer"}, title="Git review",
            subtitle=subtitle, noun="changes", query=self.query, placeholder="Filter changed files",
            state="loading" if self.loading else "error" if snapshot is None else "ready",
            message=self.message if snapshot is None else None,
            empty="No matching changes." if self.items else "Working tree is clean.",
            items=[{"id": key, "label": display(self.items[key].path), "detail": STATUS_NAMES.get(self.items[key].status, self.items[key].status)}
                   for key in shown], order=order, selected=self.selected,
            actions=[{"id": "close", "label": "Close", "keys": ["esc"]},
                     {"id": "refresh", "label": "Refresh"},
                     {"id": "choose", "label": "Inspect diff", "keys": ["enter"], "primary": True,
                      "disabled": self.loading or self.selected not in shown}],
        )
