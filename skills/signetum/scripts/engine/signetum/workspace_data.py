"""Workspace-local preparation evidence and permanent storage for ignored data."""

import importlib.util
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path

from signetum.git import git_output, repository_path, run_git
from signetum.operations import AdmissionError
from signetum.workspaces import write_local_json

_CACHE_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"


def _files(path: Path, *, checkout: bool = False) -> Iterator[tuple[Path, os.stat_result]]:
    """Walk without following links or silently dropping unreadable directories."""
    for folder, directories, files in os.walk(path, onerror=_raise):
        parent = Path(folder)
        if checkout and parent == path and ".git" in directories:
            directories.remove(".git")
        for name in [*directories, *files]:
            entry = parent / name
            info = entry.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            yield entry.relative_to(path), info


def _raise(error: OSError) -> None:
    raise error


def _stamp(info: os.stat_result) -> list[int]:
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _ignored(path: Path) -> set[str]:
    return set(
        git_output(
            path, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", strip=False
        ).split("\0")
    )


def _prepared_record(path: Path) -> Path:
    return repository_path(path, "rev-parse", "--git-dir") / "signetum-prepared.json"


def _prepared(path: Path) -> dict[str, list[int]]:
    try:
        document = json.loads(_prepared_record(path).read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(document, dict):
        raise AdmissionError("invalid preparation inventory")
    return document


def preparation_inventory(path: Path) -> dict[str, list[int]]:
    """Record files, not directory exemptions: later additions stay private."""
    ignored = _ignored(path)
    return {
        str(name): _stamp(info)
        for name, info in _files(path, checkout=True)
        if str(name) in ignored
    }


def record_preparation(path: Path, before: dict[str, list[int]]) -> None:
    previous = _prepared(path)
    after = preparation_inventory(path)
    outputs = {
        name: stamp
        for name, stamp in after.items()
        if name not in before or previous.get(name) == before[name]
    }
    write_local_json(_prepared_record(path), outputs)


def _compiled(path: Path, name: Path, tracked: set[str]) -> bool:
    if name.suffix != ".pyc":
        return False
    try:
        source = Path(importlib.util.source_from_cache(str(name)))
    except ValueError:
        source = name.with_suffix(".py")
    return str(source) in tracked and (path / source).is_file()


def _cache(directory: Path) -> bool:
    tag = directory / "CACHEDIR.TAG"
    if tag.is_symlink() or not tag.is_file():
        return False
    with tag.open("rb") as stream:
        return stream.read(len(_CACHE_SIGNATURE)) == _CACHE_SIGNATURE


def local_data(path: Path, *, discard: bool = False) -> list[Path]:
    """Only exact preparation products, marked caches and source-backed bytecode expire."""
    tracked = set(git_output(path, "ls-files", "-z", strip=False).split("\0"))
    ignored = _ignored(path)
    prepared = _prepared(path)
    caches: dict[Path, bool] = {}
    saved = []
    for name, info in _files(path, checkout=True):
        if str(name) in tracked or name == Path(".git"):
            continue
        if str(name) not in ignored:
            if discard:
                continue
            raise AdmissionError(f"untracked or nested checkout entry: {name}")
        if prepared.get(str(name)) == _stamp(info):
            continue
        if stat.S_ISREG(info.st_mode) and _compiled(path, name, tracked):
            continue
        for parent in name.parents:
            if parent not in caches:
                caches[parent] = _cache(path / parent)
            if caches[parent]:
                break
        else:
            saved.append(name)
    return saved


def move_local_data(path: Path, destination: Path, names: list[Path]) -> None:
    if destination.parent.is_symlink() or destination.is_symlink():
        raise AdmissionError("saved data directory must not be a symbolic link")
    for name in names:
        target = destination / name
        if not target.parent.resolve().is_relative_to(destination):
            raise AdmissionError(f"saved path escapes its directory: {name}")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if target.is_symlink() or target.exists():
            raise AdmissionError(f"saved path already exists or escapes its directory: {name}")
        (path / name).rename(target)


def saved_data(destination: Path) -> dict[str, object]:
    return {
        "path": str(destination),
        "bytes": sum(info.st_size for _, info in _files(destination) if stat.S_ISREG(info.st_mode)),
    }


def dirty(path: Path) -> bool:
    """Ask Git with all untracked paths and a fresh index for hidden entries."""
    settings = (
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.ignorestat=false",
        "-c",
        "core.untrackedCache=false",
    )
    status = ("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")
    if git_output(path, *settings, *status):
        return True
    entries = git_output(path, "ls-files", "-v", "-z", strip=False)
    if not any(entry and (entry[0].islower() or entry[0] == "S") for entry in entries.split("\0")):
        return False
    with tempfile.TemporaryDirectory() as temporary:
        index = Path(temporary) / "index"
        settings += ("-c", "core.sparseCheckout=false", "-c", "index.sparse=false")
        for arguments in (("read-tree", "HEAD"), status):
            result = run_git(path, *settings, *arguments, index_file=index)
            if result.returncode:
                raise AdmissionError(result.stderr.strip() or "cannot verify hidden edits")
            if result.stdout:
                return True
    return False
