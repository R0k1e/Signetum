"""Git repository adapter and durable receipt boundary for validation v2."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 -- declarative argv, never a shell
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import signetum.validation.resources as resources
from signetum.evidence.receipts import (
    EvidenceReceipt,
)
from signetum.findings import Finding, FindingsError, parse_findings
from signetum.git import GitError, git_output
from signetum.manifest import RepositoryManifest, load_manifest
from signetum.profiles import builtin_catalog
from signetum.validation import (
    ADMISSION_BASE,
    BASE,
    CONTRIBUTION_PATHS_FILE,
    NODE_REPORT_FILE,
    PREPARED_ENVIRONMENT,
    PRIORITY_NODES_FILE,
    RATCHET_BASELINE,
    RECOVERY_REPORT_FILE,
    SCHEDULE_FILE,
    VALIDATION_WORKERS,
    ToolDeclaration,
    ValidationGraph,
    ValidationShard,
    substitute,
)
from signetum.validation.configuration import configured_validation as _project_validation
from signetum.validation.execution import (
    ShardExecution,
    ValidationExecutionError,
    ValidationInfrastructureError,
    ValidationInputs,
    build_evidence_identity,
    execute_diagnostic_gate,
    execute_gate,
)
from signetum.validation.prepared import PreparedEnvironments
from signetum.validation.process import run_command
from signetum.validation.ratchet import member_values, run_ratchet
from signetum.validation.receipt_store import ReceiptStore
from signetum.validation.recovery import node_outcomes, shard_execution, write_node_list
from signetum.waivers import WaiverError, load_waivers
from signetum.worktrunk import declared_argv, declared_environment


class RepositoryValidationAdapter:
    """Execute a resolved graph against one clean repository worktree."""

    def __init__(
        self,
        repository: Path,
        *,
        member_base: str | None = None,
        admission_base: str | None = None,
    ) -> None:
        self.repository = repository.resolve()
        self.member_base = member_base
        # A batch gate's increment starts here; its shards select over the same range.
        self.admission_base = admission_base
        self.observed_tools: dict[str, str] = {}
        self._member_values: dict[str, str] | None = None
        self._prepared: tuple[PreparedEnvironments | None] | None = None

    def prepared_environment(self) -> PreparedEnvironments | None:
        """The checkout's declared prepared environment, resolved once per adapter."""
        if self._prepared is None:
            manifest = load_manifest(self.repository / "signetum.toml")
            self._prepared = (
                PreparedEnvironments.declared(self.repository, manifest, self.identify_tool),
            )
        return self._prepared[0]

    def member_values(self) -> dict[str, str]:
        """Range values for member and batch shards, observed once per gate; else empty."""

        if self.member_base is None:
            return {}
        if self._member_values is None:
            self._member_values = member_values(
                self.repository, self.member_base, self.commit_identity()
            )
        return dict(self._member_values)

    def _git(self, *arguments: str) -> str:
        try:
            return git_output(self.repository, *arguments)
        except GitError as error:
            raise ValidationInfrastructureError(str(error)) from error

    def require_clean(self) -> None:
        if status := self._git("status", "--porcelain"):
            raise ValidationExecutionError(f"worktree is not clean: {status}")

    def commit_identity(self) -> str:
        return self._git("rev-parse", "HEAD")

    def tree_identity(self) -> str:
        return self._git("rev-parse", "HEAD^{tree}")

    def read_file(self, path: str) -> bytes:
        candidate = (self.repository / path).resolve()
        if not candidate.is_relative_to(self.repository):
            raise ValidationExecutionError(f"file escapes repository: {path}")
        try:
            return candidate.read_bytes()
        except OSError as error:
            raise ValidationInfrastructureError(
                f"declared validation input is unavailable: {path}"
            ) from error

    def identify_tool(self, tool: ToolDeclaration) -> str:
        command = tuple(tool.identity_command)
        try:
            _require_executable(command)
            completed = run_command(
                self.repository,
                declared_argv(command),
                timeout_seconds=60,
                environment=declared_environment(),
            )
            _raise_if_unstarted(completed)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValidationInfrastructureError(
                f"tool identity unavailable: {tool.name}: {error}"
            ) from error
        if completed.returncode:
            raise ValidationInfrastructureError(f"tool identity command failed: {tool.name}")
        identity = completed.stdout.strip()
        if not identity:
            raise ValidationInfrastructureError(f"tool identity is empty: {tool.name}")
        self.observed_tools[tool.name] = identity
        return identity

    def run_shard(
        self, shard: ValidationShard, *, priority_nodes: tuple[str, ...] = ()
    ) -> ShardExecution:
        started = time.perf_counter()
        allocation = (
            resources.allocate_workers(
                shard.workers,
                shard.worker_memory_mb,
                resources.observe_resources(),
                limit=resources.worker_limit(),
            )
            if shard.workers
            else {"workers": 0, "declared_workers": 0}
        )
        if os.environ.get("PYTEST_XDIST_WORKER"):
            # Each xdist worker is one lane of its enclosing allocation.
            allocation["enclosing_worker_limit"] = 1
            allocation["workers"] = min(allocation["workers"], 1)
        values = self.member_values()
        if shard.ratchet_command and values:
            execution = run_ratchet(
                self.repository,
                shard,
                values,
                tuple(sorted(self.observed_tools.items())),
                configured_validation(load_manifest(self.repository / "signetum.toml"))[0],
                workers=allocation["workers"],
            )
        else:
            with tempfile.TemporaryDirectory(prefix="signetum-shard-") as scratch:
                try:
                    execution = self._run_shard(
                        shard, Path(scratch), allocation["workers"], values, priority_nodes
                    )
                except OSError as error:
                    raise ValidationInfrastructureError(
                        f"shard command unavailable: {shard.name}: {error}"
                    ) from error
        elapsed = time.perf_counter() - started
        print(
            json.dumps(
                {
                    "event": "validation.shard",
                    "shard": shard.name,
                    "elapsed_seconds": elapsed,
                    "command_succeeded": execution.succeeded,
                    "resource_allocation": allocation,
                }
            ),
            file=sys.stderr,
        )
        load = resources.load_average()
        return replace(
            execution,
            details={
                **execution.details,
                # The load a first failure happened under; it never changes the verdict.
                "resource_allocation": {
                    **allocation,
                    **({"load_average": load} if load is not None else {}),
                },
                "elapsed_seconds": elapsed,
                **({"member_values": values} if values else {}),
            },
        )

    def _run_shard(
        self,
        shard: ValidationShard,
        scratch: Path,
        workers: int,
        values: dict[str, str],
        priority_nodes: tuple[str, ...] = (),
    ) -> ShardExecution:
        """Run a shard; the cached prepare shard reuses or publishes its environment.

        Configuration lets only the cached shard and shards requiring it take the
        placeholder, so any other shard runs without reading the declaration.
        """
        if PREPARED_ENVIRONMENT not in shard.command:
            return self._execute(shard, scratch, workers, values, priority_nodes)
        prepared = self.prepared_environment()
        if prepared is None:
            raise ValidationInfrastructureError(
                f"{shard.name} takes {PREPARED_ENVIRONMENT} without a declared environment"
            )
        if shard.name == prepared.shard:
            attempts: list[ShardExecution] = []

            def populate(root: Path) -> None:
                attempts.append(
                    self._execute(shard, scratch, workers, values, priority_nodes, root)
                )
                if not attempts[-1].succeeded:
                    raise _PopulationFailed

            try:
                outcome = prepared.provide(populate)
            except _PopulationFailed:
                return attempts[-1]
            execution = attempts[-1] if attempts else ShardExecution(True)
            return replace(
                execution, details={**execution.details, "prepared_environment": outcome}
            )
        with prepared.held() as root:
            execution = self._execute(shard, scratch, workers, values, priority_nodes, root)
        return replace(
            execution,
            details={**execution.details, "prepared_environment": {"key": prepared.key()}},
        )

    def _execute(
        self,
        shard: ValidationShard,
        scratch: Path,
        workers: int,
        values: dict[str, str],
        priority_nodes: tuple[str, ...] = (),
        prepared_root: Path | None = None,
    ) -> ShardExecution:
        report = scratch / "recovered.json"
        nodes = scratch / "nodes.json"
        command = self._command(
            shard.command, scratch, workers, values, priority_nodes, prepared_root
        )
        try:
            _require_executable(command)
            completed = run_command(
                self.repository,
                declared_argv(command),
                timeout_seconds=shard.timeout_seconds,
                environment=declared_environment(),
            )
            _raise_if_unstarted(completed)
        except subprocess.TimeoutExpired:
            # A shard which never returns is otherwise indistinguishable from a
            # slow one, so the gate would wait forever and report nothing.
            # A node report written before the stop still counts.
            failed, passed, missed, checks, absent, terminal = node_outcomes(nodes)
            return ShardExecution(
                False,
                f"{shard.name} did not return within {shard.timeout_seconds}s",
                failed_nodes=failed,
                passed_nodes=passed,
                unreached_nodes=missed,
                failed_checks=checks,
                not_collected=absent,
                non_failing=terminal,
            )
        return shard_execution(shard.name, completed, report, nodes)

    def _command(
        self,
        command: tuple[str, ...],
        scratch: Path,
        workers: int,
        values: dict[str, str],
        priority_nodes: tuple[str, ...],
        prepared_root: Path | None = None,
    ) -> tuple[str, ...]:
        """Substitute the declared engine values; files are created only when declared."""

        priority = scratch / "priority-nodes.json"
        if PRIORITY_NODES_FILE in command:
            # Always present when declared, so a runner never guesses about absence.
            write_node_list(priority, priority_nodes)
        contribution = ""
        if CONTRIBUTION_PATHS_FILE in command and values:
            path = scratch / "contribution-paths.json"
            paths = json.loads(values["contribution_paths"])
            path.write_text(json.dumps({"schema_version": 1, "paths": paths}), encoding="utf-8")
            contribution = str(path)
        schedule = ""
        if SCHEDULE_FILE in command:
            manifest = load_manifest(self.repository / "signetum.toml")
            schedule = str(self.repository / manifest.validation.schedule_file)
        # A range value absent from this gate is an explicit empty argument.
        return substitute(
            command,
            {
                PRIORITY_NODES_FILE: str(priority),
                NODE_REPORT_FILE: str(scratch / "nodes.json"),
                RECOVERY_REPORT_FILE: str(scratch / "recovered.json"),
                VALIDATION_WORKERS: str(workers),
                SCHEDULE_FILE: schedule,
                BASE: values.get("base", ""),
                RATCHET_BASELINE: values.get("ratchet_baseline", ""),
                CONTRIBUTION_PATHS_FILE: contribution,
                ADMISSION_BASE: self.admission_base or "",
                PREPARED_ENVIRONMENT: str(prepared_root) if prepared_root else "",
            },
        )

    def report_findings(self, shard: ValidationShard) -> tuple[Finding, ...]:
        """Run the declared findings command and read the Signetum document.

        A findings command reports through its document, not its exit status: a
        tool which exits nonzero precisely because it found something is the
        ordinary case.
        """

        command = tuple(shard.findings_command)
        try:
            _require_executable(command)
            completed = run_command(
                self.repository,
                declared_argv(command),
                timeout_seconds=shard.timeout_seconds,
                environment=declared_environment(),
            )
            _raise_if_unstarted(completed)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValidationInfrastructureError(
                f"findings command unavailable: {shard.name}: {error}"
            ) from error
        try:
            return parse_findings(completed.stdout)
        except FindingsError as error:
            raise ValidationExecutionError(f"{shard.name}: {error}") from error


class _PopulationFailed(Exception):
    """The cached prepare shard failed; its unpublished environment is discarded."""


def _require_executable(command: tuple[str, ...]) -> None:
    program = command[0]
    if os.path.isabs(program) and not os.access(program, os.X_OK):
        raise FileNotFoundError(program)


def _raise_if_unstarted(completed: subprocess.CompletedProcess[str]) -> None:
    """Mise reports a missing command as exit 1, which is not that command's status."""

    if completed.returncode and "couldn't exec process" in completed.stderr:
        raise OSError(completed.stderr.strip())


def run_repository_gate(
    repository: Path,
    graph: ValidationGraph,
    gate: str,
    inputs: ValidationInputs,
    receipt_root: Path,
) -> tuple[EvidenceReceipt, Path]:
    """Run one gate against a clean tree and persist its v2 receipt."""

    adapter = RepositoryValidationAdapter(repository)
    adapter.require_clean()
    adapter.member_base = inputs.base if gate == "member" else None
    receipt = execute_gate(graph, gate, inputs, adapter)
    adapter.require_clean()
    return receipt, ReceiptStore(receipt_root).write(gate, receipt)


def verify_repository_gate(
    repository: Path,
    graph: ValidationGraph,
    gate: str,
    inputs: ValidationInputs,
    receipt_root: Path,
) -> Path:
    """Re-observe every bound input and locate evidence proving this gate."""

    adapter = RepositoryValidationAdapter(repository)
    adapter.require_clean()
    expected_identity = build_evidence_identity(graph, inputs, adapter)
    order = set(graph.execution_order(gate))
    required = frozenset(shard.digest for shard in graph.shards if shard.name in order)
    return ReceiptStore(receipt_root).matching(gate, expected_identity, required)


__all__ = [
    "RepositoryValidationAdapter",
    "run_repository_gate",
    "verify_repository_gate",
]


def configured_validation(
    manifest: RepositoryManifest, *, member_shards: tuple[str, ...] | None = None
):
    return _project_validation(manifest, catalog=builtin_catalog(), member_shards=member_shards)


def run_diagnostic_gate(
    repository: Path,
    graph: ValidationGraph,
    gate: str,
    *,
    executed: set[str] | None = None,
    advisory_world: bool = False,
    member_base: str | None = None,
    tools: tuple[ToolDeclaration, ...] = (),
    inputs: ValidationInputs | None = None,
    exact_source: bool = False,
    admission_base: str | None = None,
) -> dict[str, object]:
    """Execute checks without granting readiness or publishing delivery evidence."""
    adapter = RepositoryValidationAdapter(
        repository, member_base=member_base, admission_base=admission_base
    )
    if exact_source:
        if inputs is None:
            raise ValidationExecutionError("exact-source validation requires declared inputs")
        adapter.require_clean()
    if inputs is not None:
        try:
            inputs = replace(inputs, waivers=load_waivers(repository))
        except WaiverError as error:
            raise ValidationExecutionError(f"waiver authority is invalid: {error}") from error
    result = execute_diagnostic_gate(
        graph,
        gate,
        adapter,
        executed=executed,
        advisory_world=advisory_world,
        tools=tools,
        inputs=inputs,
    )
    if exact_source:
        adapter.require_clean()
    return result
