"""Content-addressed, immutable prepared environments shared by checkouts of one repository.

An entry lives at ``<git-common-dir>/signetum/prepared/<key>/``: ``root/`` is the
value of ``{signetum.prepared_environment}`` and ``entry.json`` its published
manifest. The root's path is fixed because tools record absolute paths in what
they build, such as virtual environment script shebangs; publication is the
atomic rename of the manifest after the cached shard succeeded and the root was
made read-only. A per-key lock file beside the entries serializes population
(exclusive), marks use by a running command (shared) and lets cleanup skip an
entry in use (exclusive, non-blocking).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import platform
import shutil
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from signetum.git import GitError, git_output, repository_path
from signetum.manifest import PreparedEnvironment as Declaration
from signetum.manifest import RepositoryManifest
from signetum.operations import InfrastructureError
from signetum.validation import PREPARED_ENVIRONMENT, ToolDeclaration, ValidationShard

PROTOCOL = "signetum.prepared-environment@1"
_GITLINK = "160000"


class PreparedEnvironmentError(InfrastructureError):
    """A prepared environment is unavailable, incomplete or was modified after publication."""


def _store(repository: Path) -> Path:
    common = repository_path(repository, "rev-parse", "--git-common-dir").resolve()
    return common / "signetum" / "prepared"


def _index_entries(repository: Path) -> list[tuple[str, str, str]]:
    """``(path, mode, object)`` for every index entry: the commit when clean, else the
    staged resolution. Unmerged entries are refused."""
    try:
        listing = git_output(repository, "ls-files", "--stage", "-z", strip=False)
    except GitError as error:
        raise PreparedEnvironmentError(
            f"prepared environment inputs unreadable: {error}"
        ) from error
    entries: list[tuple[str, str, str]] = []
    for record in listing.split("\0"):
        if not record:
            continue
        metadata, path = record.split("\t", 1)
        mode, obj, stage = metadata.split(" ")
        if stage != "0":
            raise PreparedEnvironmentError(f"prepared environment input is unmerged: {path}")
        entries.append((path, mode, obj))
    return entries


def _requires_closure(shards: dict[str, ValidationShard], name: str) -> list[str]:
    closure = {name}
    pending = [name]
    while pending:
        for dependency in shards[pending.pop()].requires:
            if dependency not in closure:
                closure.add(dependency)
                pending.append(dependency)
    return sorted(closure)


def environment_key(
    repository: Path,
    declaration: Declaration,
    shards: tuple[ValidationShard, ...],
    tools: tuple[ToolDeclaration, ...],
    identify: Callable[[ToolDeclaration], str],
) -> str:
    """The sha256 of everything the declaration says determines the environment."""
    entries = _index_entries(repository)
    inputs: list[list[str]] = []
    for declared in declaration.inputs:
        prefix = declared.rstrip("/") + "/"
        matched = [
            [path, mode, obj]
            for path, mode, obj in entries
            if mode != _GITLINK and (path == declared or path.startswith(prefix))
        ]
        if not matched and not any(path == declared for path, mode, _ in entries):
            raise PreparedEnvironmentError(
                f"declared prepared environment input is not in the committed source: {declared}",
                expected="commit the input or correct validation.prepared_environment.inputs",
            )
        inputs.extend(matched)
    by_name = {shard.name: shard for shard in shards}
    by_tool = {tool.name: tool for tool in tools}
    document = {
        "protocol": PROTOCOL,
        "shard": declaration.shard,
        "outputs": sorted(declaration.outputs),
        "inputs": sorted(inputs),
        "gitlinks": sorted([path, obj] for path, mode, obj in entries if mode == _GITLINK),
        "commands": {
            name: by_name[name].digest for name in _requires_closure(by_name, declaration.shard)
        },
        "tools": {name: identify(by_tool[name]) for name in sorted(declaration.tools)},
        "platform": {"system": platform.system(), "machine": platform.machine()},
    }
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def tree_digest(root: Path) -> str:
    """Digest of every entry's path, type, permissions, size, mtime and link target.

    It reads no file content: a rewrite that keeps size and mtime is not detected.
    """
    lines: list[str] = []
    for directory, names, files in os.walk(root):
        names.sort()
        for name in sorted((*names, *files)):
            path = Path(directory) / name
            info = path.lstat()
            kind = stat.S_IFMT(info.st_mode)
            target = os.readlink(path) if stat.S_ISLNK(info.st_mode) else ""
            size = info.st_size if stat.S_ISREG(info.st_mode) else 0
            lines.append(
                json.dumps(
                    [
                        path.relative_to(root).as_posix(),
                        kind,
                        stat.S_IMODE(info.st_mode),
                        size,
                        info.st_mtime_ns,
                        target,
                    ]
                )
            )
    return "sha256:" + hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _set_writable(root: Path, writable: bool) -> None:
    write = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    paths = [root]
    for directory, names, files in os.walk(root):
        paths.extend(Path(directory) / name for name in (*names, *files))
    for path in paths:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            continue
        mode = stat.S_IMODE(info.st_mode)
        os.chmod(path, (mode | stat.S_IWUSR) if writable else (mode & ~write))


def _remove(entry: Path) -> None:
    if not entry.exists():
        return
    root = entry / "root"
    if root.exists() and not root.is_symlink():
        _set_writable(root, True)
    shutil.rmtree(entry)


@contextmanager
def _locked(path: Path, operation: int) -> Iterator[bool]:
    """Hold ``flock`` on the lock file currently at ``path``; yields False when a
    non-blocking request is refused. A file cleanup unlinked while we waited is
    reopened, so every holder locks the same file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            try:
                fcntl.flock(descriptor, operation)
            except BlockingIOError:
                yield False
                return
            try:
                current = os.stat(path).st_ino
            except FileNotFoundError:
                current = None
            if current != os.fstat(descriptor).st_ino:
                continue
            yield True
            return
        finally:
            os.close(descriptor)


def _cleanup_action(store: Path) -> str:
    return (
        "find the check that wrote into {signetum.prepared_environment}; checks must "
        "only read it. Then run `maintenance cleanup --prepared` to remove the entry "
        f"under {store}; the next preparation builds it again"
    )


@dataclass(frozen=True)
class Entry:
    key: str
    directory: Path

    @property
    def root(self) -> Path:
        return self.directory / "root"

    @property
    def manifest(self) -> Path:
        return self.directory / "entry.json"

    def published(self) -> dict[str, object] | None:
        try:
            document = json.loads(self.manifest.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as error:
            raise PreparedEnvironmentError(
                f"prepared environment {self.key} has an unreadable manifest: {error}",
                expected=_cleanup_action(self.directory.parent),
            ) from error
        if not isinstance(document, dict) or document.get("key") != self.key:
            raise PreparedEnvironmentError(
                f"prepared environment {self.key} has an invalid manifest",
                expected=_cleanup_action(self.directory.parent),
            )
        return document

    def verify(self) -> None:
        document = self.published()
        if document is None:
            raise PreparedEnvironmentError(f"prepared environment {self.key} is not published")
        if not self.root.is_dir() or tree_digest(self.root) != document.get("digest"):
            raise PreparedEnvironmentError(
                f"prepared environment {self.key} at {self.root} changed after it was "
                "published; it is not used",
                expected=_cleanup_action(self.directory.parent),
            )

    def touch(self) -> None:
        # Recency for cleanup; the entry directory itself stays writable.
        (self.directory / "used").write_text(str(time.time_ns()), encoding="utf-8")


class PreparedEnvironments:
    """The declared prepared environment as one checkout of a repository sees it."""

    def __init__(
        self,
        repository: Path,
        declaration: Declaration,
        shards: tuple[ValidationShard, ...],
        tools: tuple[ToolDeclaration, ...],
        identify: Callable[[ToolDeclaration], str],
    ) -> None:
        self.repository = repository
        self.declaration = declaration
        self._shards = shards
        self._tools = tools
        self._identify = identify
        self._key: str | None = None

    @classmethod
    def declared(
        cls,
        repository: Path,
        manifest: RepositoryManifest,
        identify: Callable[[ToolDeclaration], str],
    ) -> PreparedEnvironments | None:
        declaration = manifest.validation.prepared_environment
        if declaration is None:
            return None
        return cls(
            repository, declaration, manifest.validation.shards, manifest.validation.tools, identify
        )

    @property
    def shard(self) -> str:
        return self.declaration.shard

    def key(self) -> str:
        if self._key is None:
            self._key = environment_key(
                self.repository, self.declaration, self._shards, self._tools, self._identify
            )
        return self._key

    def _entry(self) -> tuple[Entry, Path]:
        store = _store(self.repository)
        key = self.key()
        return Entry(key, store / key), store / f"{key}.lock"

    def provide(self, populate: Callable[[Path], None]) -> dict[str, object]:
        """Reuse the published entry for this key, or populate and publish it once.

        ``populate`` runs the cached shard with the placeholder naming the root and
        raises when it fails; an unpublished entry is then removed.
        """
        entry, lock = self._entry()
        with _locked(lock, fcntl.LOCK_EX):
            if entry.published() is not None:
                entry.verify()
                entry.touch()
                return {"key": entry.key, "reused": True}
            _remove(entry.directory)
            entry.root.mkdir(parents=True)
            try:
                populate(entry.root)
                missing = [
                    output
                    for output in self.declaration.outputs
                    if not os.path.lexists(entry.root / output)
                ]
                if missing:
                    raise PreparedEnvironmentError(
                        f"{self.shard} did not produce the declared prepared outputs "
                        f"{', '.join(missing)} under {PREPARED_ENVIRONMENT}",
                        expected=(
                            f"make {self.shard} write its outputs under the directory "
                            f"{PREPARED_ENVIRONMENT} names"
                        ),
                    )
                _set_writable(entry.root, False)
                document = {
                    "key": entry.key,
                    "protocol": PROTOCOL,
                    "shard": self.shard,
                    "outputs": list(self.declaration.outputs),
                    "digest": tree_digest(entry.root),
                }
                staged = entry.directory / "entry.json.tmp"
                staged.write_text(json.dumps(document, sort_keys=True) + "\n", encoding="utf-8")
                os.replace(staged, entry.manifest)
            except BaseException:
                _remove(entry.directory)
                raise
            entry.touch()
            return {"key": entry.key, "reused": False}

    @contextmanager
    def held(self) -> Iterator[Path]:
        """The verified root of the published entry, held shared while in use."""
        entry, lock = self._entry()
        with _locked(lock, fcntl.LOCK_SH):
            if entry.published() is None:
                raise PreparedEnvironmentError(
                    f"no prepared environment {entry.key} exists for this source",
                    expected=(
                        f"run `maintenance worktree-prepare {self.repository}` or a gate "
                        f"that runs {self.shard} first"
                    ),
                )
            entry.verify()
            entry.touch()
            yield entry.root


def prune(repository: Path, keep: int) -> dict[str, object]:
    """Remove entries that fail verification and the least recently used beyond ``keep``.

    An entry whose lock another process holds is in use and always retained.
    """
    if keep < 0:
        raise InfrastructureError("--keep must be zero or more")
    store = _store(repository)
    keys = sorted(
        path.name
        for path in (store.iterdir() if store.is_dir() else ())
        if path.is_dir() and len(path.name) == 64
    )

    def recency(key: str) -> int:
        try:
            return int((store / key / "used").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0

    ordered = sorted(keys, key=recency, reverse=True)
    removed: list[dict[str, str]] = []
    retained: list[dict[str, str]] = []
    kept = 0
    for key in ordered:
        entry = Entry(key, store / key)
        lock = store / f"{key}.lock"
        with _locked(lock, fcntl.LOCK_EX | fcntl.LOCK_NB) as acquired:
            if not acquired:
                retained.append({"key": key, "reason": "in use"})
                continue
            try:
                valid = entry.published() is not None
                if valid:
                    entry.verify()
            except PreparedEnvironmentError:
                valid = False
            if valid and kept < keep:
                kept += 1
                retained.append({"key": key, "reason": "recently used"})
                continue
            _remove(entry.directory)
            lock.unlink(missing_ok=True)
            removed.append({"key": key, "reason": "evicted" if valid else "unverified"})
    return {"store": str(store), "keep": keep, "removed": removed, "retained": retained}


__all__ = [
    "PROTOCOL",
    "Entry",
    "PreparedEnvironmentError",
    "PreparedEnvironments",
    "environment_key",
    "prune",
    "tree_digest",
]
