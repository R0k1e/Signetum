"""Preserve ignored data outside reproducible paths and caches."""

import importlib.util
import os
import stat
import tempfile
from pathlib import Path

from signetum.git import git_output, run_git
from signetum.manifest import parse_manifest
from signetum.operations import AdmissionError

_CACHE_SIGNATURE = b"Signature: 8a477f597d28d172789f06886806bc55"


def reproducible_paths(repository: Path, tip: str) -> tuple[str, ...]:
    return parse_manifest(
        git_output(repository, "show", f"{tip}:signetum.toml")
    ).repository.reproducible


def _declared(path: Path, patterns: tuple[str, ...]) -> set[str]:
    if not patterns:
        return set()
    # Git applies the ordered patterns separately from its ordinary ignore sources.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8") as rules:
        rules.write("\n".join(patterns) + "\n")
        rules.flush()
        return _ignored(path, f"--exclude-from={rules.name}", "--directory")


def _ignored(path: Path, *options: str) -> set[str]:
    return set(
        git_output(path, "ls-files", "--others", "--ignored", *options, "-z", strip=False).split(
            "\0"
        )
    )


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


def _nested(path: Path, name: str, declared: bool) -> None:
    nested = path / name
    if declared and not (
        git_output(nested, "rev-list", "--all", "--max-count=1")
        or run_git(nested, "rev-parse", "--verify", "--quiet", "HEAD").returncode == 0
        or dirty(nested)
        or git_output(nested, "ls-files", "--others", "--ignored", "--exclude-standard")
    ):
        return
    raise AdmissionError(f"nested repository {name}; move it outside the checkout and retry")


def local_data(path: Path, patterns: tuple[str, ...]) -> list[Path]:
    """Descend only into ignored paths requiring preservation.

    Git's native inventory also identifies nested repositories inside opaque
    directories. A trailing slash in the uncollapsed listing names a repository.
    """
    tracked = set(git_output(path, "ls-files", "-z", strip=False).split("\0"))
    declared = _declared(path, patterns)
    roots = {Path(entry) for entry in _ignored(path, "--exclude-standard", "--directory") if entry}
    saved = []
    opaque = []

    def visit(name: Path) -> None:
        item = path / name
        relative = str(name)
        mode = item.lstat().st_mode
        if stat.S_ISDIR(mode):
            if relative + "/" in declared or _cache(item):
                opaque.append(relative + "/")
                return
            if (item / ".git").exists() or (item / ".git").is_symlink():
                _nested(path, relative, False)
            for child in item.iterdir():
                visit(name / child.name)
        elif relative in declared:
            return
        elif stat.S_ISLNK(mode) or stat.S_ISREG(mode):
            if stat.S_ISLNK(mode) or not _compiled(path, name, tracked):
                saved.append(name)
        else:
            kind = (
                "FIFO"
                if stat.S_ISFIFO(mode)
                else "socket"
                if stat.S_ISSOCK(mode)
                else "special file"
            )
            raise AdmissionError(
                f"{kind} {name}; stop its owner and move or remove it before retrying"
            )

    # Git can list a directory and its descendants, but omits sockets and
    # pipes among tracked files or at the root. Walk to the outermost ignored
    # entries once, leaving their traversal and cache exclusions to visit.
    directories = [Path()]
    while directories:
        directory = directories.pop()
        with os.scandir(path / directory) as entries:
            for entry in entries:
                if entry.name == ".git":
                    continue
                name = directory / entry.name
                if name in roots:
                    visit(name)
                elif entry.is_dir(follow_symlinks=False):
                    directories.append(name)
                elif not entry.is_symlink() and not entry.is_file(follow_symlinks=False):
                    visit(name)
    if opaque:
        prefixes = tuple(opaque)
        for entry in _ignored(path, "--exclude-standard"):
            if entry.endswith("/") and entry.startswith(prefixes):
                _nested(path, entry.rstrip("/"), True)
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
        "bytes": sum(
            info.st_size
            for info in (file.lstat() for file in destination.rglob("*"))
            if stat.S_ISREG(info.st_mode)
        ),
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
