"""Guarded preparation execution without readiness or delivery evidence."""

import json
import shlex
import subprocess  # nosec B404 -- completed-command type only
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NotRequired, Protocol, TypedDict

from signetum.git import git_output, run_git
from signetum.operations import AdmissionError, OperationError, OperationFailed
from signetum.validation import PREPARED_ENVIRONMENT, ValidationGraph, substitute
from signetum.validation.prepared import PreparedEnvironmentError, PreparedEnvironments
from signetum.workspaces import require_clean


class PreparationResult(TypedDict):
    status: str
    worktree: str
    executed: list[str]
    prepared_environment: NotRequired[dict[str, object]]
    """The declared environment's key and whether its published entry was reused."""


class PreparationRunner(Protocol):
    def __call__(
        self, repository: Path, command: tuple[str, ...], *, timeout_seconds: float
    ) -> subprocess.CompletedProcess[str]:
        """Run one declared preparation command or raise an infrastructure failure."""


def _adapter_expected(output: str) -> str | None:
    """The expected action a repository adapter printed as one JSON result line."""
    for line in reversed(output.splitlines()):
        try:
            document = json.loads(line)
        except ValueError:
            continue
        if isinstance(document, dict) and isinstance(document.get("expected"), str):
            return f"the preparation adapter expects: {document['expected']}"
    return None


def prepare_workspace(
    repository: Path,
    resolve_graph: Callable[[], ValidationGraph],
    runner: PreparationRunner,
    *,
    allow_merge: bool = False,
    temporary: str | None = None,
    resolve_prepared: Callable[[], PreparedEnvironments | None] | None = None,
) -> PreparationResult:
    """Prepare only a clean tree or fully staged merge, preserving source identity.

    A prepare shard may rebuild ignored or derived state, such as a stale
    environment; preparation continues when it exits zero and the tracked source
    and index are unchanged. ``temporary`` names the operation whose checkout is
    removed after it, so a failure points at its committed source, not the path.
    With a declared prepared environment its shard runs only when no published
    entry exists for the current key, and commands receive the entry's root.
    """
    index_tree = None
    if allow_merge:
        index_tree = git_output(repository, "write-tree")
        if run_git(repository, "diff", "--quiet").returncode or git_output(
            repository, "ls-files", "--others", "--exclude-standard"
        ):
            raise AdmissionError("preparation requires all merge resolutions staged")
    else:
        require_clean(repository)
    before = git_output(repository, "rev-parse", "HEAD")
    graph = resolve_graph()
    if not any(gate.name == "prepare" for gate in graph.gates):
        raise AdmissionError("declare a prepare gate before preparing this workspace")
    prepared = resolve_prepared() if resolve_prepared is not None else None
    by_name = {shard.name: shard for shard in graph.shards}
    executed: list[str] = []
    environment: dict[str, object] | None = None
    for name in graph.execution_order("prepare"):
        shard = by_name[name]
        outputs: list[subprocess.CompletedProcess[str]] = []

        def run(root: Path | None = None, *, shard=shard, outputs=outputs) -> None:
            command = substitute(shard.command, {PREPARED_ENVIRONMENT: str(root)})
            outputs.append(runner(repository, command, timeout_seconds=shard.timeout_seconds))

        try:
            if prepared is not None and name == prepared.shard:
                environment = prepared.provide(run)
                if environment["reused"]:
                    continue
            elif prepared is not None and PREPARED_ENVIRONMENT in shard.command:
                with prepared.held() as root:
                    run(root)
            else:
                run()
        except PreparedEnvironmentError:
            raise
        except OperationError as error:
            declared = shlex.join(shard.command)
            if temporary is None:
                failed = f"preparation shard {name} failed: {declared}"
                action = (
                    f"run the declared command {declared} in {repository} to "
                    "rebuild or repair the prepared state, then retry"
                )
            else:
                failed = f"preparation shard {name} failed for commit {before}: {declared}"
                action = (
                    f"fix the cause, commit it and run {temporary} again; it prepares a fresh "
                    f"checkout of the committed source and runs the declared command {declared} "
                    f"there (this run used commit {before})"
                )
            raise type(error)(
                f"{failed}\n{error}", expected=_adapter_expected(str(error)) or action
            ) from error
        for completed in outputs:
            if completed.stdout:
                print(completed.stdout, file=sys.stderr, end="")
            if completed.stderr:
                print(completed.stderr, file=sys.stderr, end="")
        executed.append(name)
    if allow_merge:
        if (
            git_output(repository, "write-tree") != index_tree
            or run_git(repository, "diff", "--quiet").returncode
        ):
            raise OperationFailed("preparation changed the staged merge")
    else:
        require_clean(repository)
    if git_output(repository, "rev-parse", "HEAD") != before:
        raise OperationFailed("preparation changed the committed source identity")
    result: PreparationResult = {
        "status": "prepared",
        "worktree": str(repository),
        "executed": executed,
    }
    if environment is not None:
        result["prepared_environment"] = environment
    return result
