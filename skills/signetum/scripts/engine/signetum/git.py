"""The repository-owned Git subprocess boundary for development tooling."""

from __future__ import annotations

import os
import re

# Git uses a resolved executable, explicit argv and no shell.
import subprocess  # nosec B404
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from shutil import which

from signetum.operations import AdmissionError, OperationStatus


class GitError(AdmissionError):
    """Git could not establish or change the requested repository state."""


class GitInfrastructureError(GitError):
    """Git is unavailable, without changing ordinary Git refusal semantics."""

    status = OperationStatus.INFRASTRUCTURE_ERROR


_READS: ContextVar[dict[tuple[Path, tuple[str, ...]], subprocess.CompletedProcess[str]] | None] = (
    ContextVar("immutable_git_reads", default=None)
)


_HISTORY_FLAGS = {
    "diff-tree": {"--no-commit-id", "--name-only", "-r"},
    "rev-list": {"--first-parent", "--merges", "--no-merges", "--reverse", "--not"},
    "log": {"--first-parent", "--reverse", "--format=%H%x09%P"},
    "ls-tree": {"-r", "-d", "-z", "--name-only"},
}


@contextmanager
def immutable_git_reads() -> Iterator[None]:
    """Reuse exact object and ancestry queries only within one review lifetime."""
    if _READS.get() is not None:
        yield
        return
    token = _READS.set({})
    try:
        yield
    finally:
        _READS.reset(token)


def _immutable_query(arguments: tuple[str, ...]) -> bool:
    identity = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
    if len(arguments) == 4 and arguments[:2] == ("merge-base", "--is-ancestor"):
        return all(re.fullmatch(identity, value) for value in arguments[2:])
    if len(arguments) >= 3 and arguments[:2] == ("cat-file", "blob"):
        return len(arguments) == 3 and re.fullmatch(identity, arguments[2]) is not None
    if len(arguments) >= 4 and arguments[:2] == ("ls-tree", "-z"):
        return re.fullmatch(identity, arguments[2]) is not None and arguments[3] == "--"
    if arguments and arguments[0] == "diff":
        flags = [value for value in arguments[1:] if value.startswith("-")]
        operands = [value for value in arguments[1:] if not value.startswith("-")]
        return (
            set(flags) <= {"--name-only", "-z", "--no-renames", "--quiet"}
            and "--no-renames" in flags
            and len(operands) == 2
            and all(re.fullmatch(identity, value) for value in operands)
        )
    if arguments and arguments[0] in _HISTORY_FLAGS:
        # Exact commits and path filters; any other flag could name refs or tolerate absence.
        end = arguments.index("--") if "--" in arguments else len(arguments)
        flags = {value for value in arguments[1:end] if value.startswith("-")}
        operands = [value for value in arguments[1:end] if not value.startswith("-")]
        return (
            flags <= _HISTORY_FLAGS[arguments[0]]
            and bool(operands)
            and all(re.fullmatch(rf"{identity}(\.\.{identity})?", value) for value in operands)
        )
    if arguments == ("rev-parse", "--git-common-dir"):
        return True
    if not arguments or arguments[0] not in {"show", "cat-file", "ls-tree", "rev-parse"}:
        return False
    operands = [value for value in arguments[1:] if not value.startswith("-")]
    return bool(operands) and all(re.match(rf"^{identity}(?=$|[:^])", value) for value in operands)


def isolated_git_environment(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """Do not let inherited Git context redirect a command's declared repository."""
    repository_context = {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
    environment = {
        name: value
        for name, value in (source if source is not None else os.environ).items()
        if name not in repository_context
    }
    environment["GIT_TERMINAL_PROMPT"] = "0"
    # A refs/replace entry would answer for a commit with another commit's content.
    environment["GIT_NO_REPLACE_OBJECTS"] = "1"
    return environment


def run_git(
    repository: Path,
    *arguments: str,
    environment: Mapping[str, str] | None = None,
    index_file: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    executable = which("git")
    if executable is None:
        raise GitInfrastructureError(
            "Git executable is unavailable", expected="restore the Git executable and retry"
        )
    reads = (
        _READS.get()
        if environment is None and index_file is None and _immutable_query(arguments)
        else None
    )
    key = (repository.resolve(), arguments)
    if reads is not None and key in reads:
        previous = reads[key]
        return subprocess.CompletedProcess(
            previous.args, previous.returncode, previous.stdout, previous.stderr
        )
    # An inherited index must not redirect the repository. An explicit index is
    # a private tree the caller is building and is applied after that isolation.
    env = isolated_git_environment(environment)
    if index_file is not None:
        env["GIT_INDEX_FILE"] = str(index_file)
    result = subprocess.run(  # noqa: S603  # nosec B603 -- resolved Git, explicit argv, no shell
        (executable, "-C", str(repository), *arguments),
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    # Only a settled answer is reused: an object a query could not find may be
    # written later in the same operation.
    if reads is not None and (
        result.returncode == 0 or (result.returncode == 1 and arguments[0] == "merge-base")
    ):
        reads[key] = result
    return result


def git_output(repository: Path, *arguments: str, check: bool = True, strip: bool = True) -> str:
    completed = run_git(repository, *arguments)
    if check and completed.returncode:
        diagnostic = completed.stderr.strip() or completed.stdout.strip()
        raise GitError(diagnostic or f"git {' '.join(arguments)} failed")
    return completed.stdout.strip() if strip else completed.stdout


def repository_path(repository: Path, *arguments: str) -> Path:
    """Resolve a Git path. A relative result is joined to the repository."""
    reported = Path(git_output(repository, *arguments))
    if reported.is_absolute():
        return reported
    return (repository / reported).resolve()


def read_blob_contents(repository: Path, identities: tuple[str, ...]) -> dict[str, bytes]:
    """Read exact immutable blobs in one Git process, including non-UTF8 source."""
    if any(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value) is None for value in identities):
        raise GitError("blob reads require exact Git object identities")
    if not identities:
        return {}
    executable = which("git")
    if executable is None:
        raise GitInfrastructureError("Git executable is unavailable")
    result = subprocess.run(  # noqa: S603  # nosec B603 -- exact object identities, no shell
        (executable, "-C", str(repository), "cat-file", "--batch"),
        input=("\n".join(identities) + "\n").encode(),
        capture_output=True,
        check=False,
        env=isolated_git_environment(),
    )
    if result.returncode:
        raise GitError("committed blob inventory is unavailable")
    offset = 0
    blobs = {}
    for identity in identities:
        end = result.stdout.index(b"\n", offset)
        header = result.stdout[offset:end].decode().split()
        if len(header) != 3 or header[:2] != [identity, "blob"]:
            raise GitError("unexpected committed blob response")
        length = int(header[2])
        start = end + 1
        blobs[identity] = result.stdout[start : start + length]
        if result.stdout[start + length : start + length + 1] != b"\n":
            raise GitError("incomplete committed blob response")
        offset = start + length + 1
    if offset != len(result.stdout):
        raise GitError("unexpected trailing blob data")
    return blobs


def regular_tree_files(repository: Path, source: str) -> dict[str, str]:
    """One regular-file inventory from the exact committed tree."""
    result = {}
    for entry in git_output(repository, "ls-tree", "-r", "-z", source, strip=False).split("\0"):
        if not entry:
            continue
        header, path = entry.split("\t", 1)
        mode, kind, identity = header.split()
        if kind == "blob" and mode in {"100644", "100755"}:
            result[path] = identity
    return result
