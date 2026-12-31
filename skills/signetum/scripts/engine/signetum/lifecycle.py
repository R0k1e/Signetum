"""Lifecycle authority for explicit Signetum batch admission."""

from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess  # nosec B404 -- fixed tuple commands, never a shell
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from shutil import which
from time import perf_counter

from signetum import runtime_identity
from signetum import worktrunk as wt
from signetum.change.member import qualify_member
from signetum.change.paths import changes_root
from signetum.change.scope import (
    delivered_plans,
    records_only,
    records_only_ancestors,
)
from signetum.commit_check import LISTED_COMMITS, require_checked_commits
from signetum.decision_claims import clause_claims, owning_workspace, require_distinct_claims
from signetum.decision_proposals import proposal_paths
from signetum.delivery import publish_batch
from signetum.engine_pin import opening_engine, require_batch_engine
from signetum.evidence.receipts import ValidationSelection
from signetum.gate_records import (
    clear_pending_admissions,
    forget_failures,
    pending_admissions,
    record_pending_admissions,
    record_verified_batch,
    remember_failure,
    verified_batch_tip,
)
from signetum.git import (
    GitError,
    GitInfrastructureError,
    git_output,
    immutable_git_reads,
    repository_path,
    run_git,
)
from signetum.lifecycle_validation import validate_workspace
from signetum.manifest import RepositoryManifest, load_bindings, load_manifest
from signetum.operation_cli import OperationParser, run_operation
from signetum.operation_records import (
    OperationIntent,
    batch_sync_record,
    commit_message,
    commit_operation,
    continuation_messages,
    create_commit,
    evidence_sha256,
    freeze_message,
    intent_from_document,
    legacy_commit,
    load_index,
    merge_operation,
    preflight_merge_message,
    read_message_file,
    read_message_files,
    record_withdrawal,
    remember_continuation,
    remove_pending_operation,
    replace_pending_message,
    require_project_commit_message,
    require_project_commit_messages,
    write_message_copy,
)
from signetum.operation_records import complete_operation as _complete_operation
from signetum.operations import (
    AdmissionError,
    InfrastructureError,
    MergeConflict,
    OperationError,
    OperationFailed,
)
from signetum.policy import delivery_policy, required_delivery_level
from signetum.preparation import PreparationResult
from signetum.provenance import attested_base as _attested_base
from signetum.provenance import members_and_plans as _delivery_provenance
from signetum.publication_binding import final_engine, require_publication_binding
from signetum.repository_selection import select_repository
from signetum.source_admission import require_source_admission, stable_patch_id
from signetum.stacking import require_parent_admitted
from signetum.synchronization import incorporated_syncs, member_contribution_paths
from signetum.validation import (
    ValidationGraph,
)
from signetum.validation.admission import MissingMemberEvidence, find_member_evidence
from signetum.validation.configuration import member_shards as _member_shards
from signetum.validation.configuration import with_deferred_world
from signetum.validation.execution import (
    ValidationExecutionError,
    build_evidence_identity,
    execute_gate,
)
from signetum.validation.ratchet import member_values
from signetum.validation.repository import (
    RepositoryValidationAdapter,
    run_diagnostic_gate,
)
from signetum.validation.repository import configured_validation as _runtime_validation
from signetum.workspace_operations import (
    cleanup_after_delivery,
    fresh_delivery,
    open_workspace,
    workspace_open,
    worktree_prepare,
)
from signetum.workspaces import (
    BatchAuthorization,
    WorkspaceError,
    advance_batch_base,
    read_record,
)
from signetum.workspaces import (
    branch_name as _branch,
)
from signetum.workspaces import (
    exclusive_batch as _exclusive_batch,
)
from signetum.workspaces import (
    recorded_base as _recorded_base,
)
from signetum.workspaces import (
    require_clean as _require_clean,
)
from signetum.workspaces import (
    require_no_merge as _require_no_merge,
)
from signetum.workspaces import (
    state_root as _state_root,
)


def _receipt_directory(repository: Path) -> Path:
    return _state_root(repository) / "validation"


def _receipt_root(repository: Path) -> Path:
    root = _receipt_directory(repository)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _selection(repository: Path, base: str, manifest: RepositoryManifest) -> ValidationSelection:
    files = member_contribution_paths(repository, base, _git(repository, "rev-parse", "HEAD"))
    return select_repository(
        repository, manifest, files, base=base, source=_git(repository, "rev-parse", "HEAD")
    ).selection


def explain_ready(repository: Path) -> dict[str, object]:
    """Show what ready would select for the committed contribution, without checks."""
    _require_clean(repository)
    base = _recorded_base(repository)
    source = _git(repository, "rev-parse", "HEAD")
    manifest = load_manifest(repository / "signetum.toml")
    files = member_contribution_paths(repository, base, source)
    resolved = select_repository(repository, manifest, files, base=base, source=source)
    manifest, selected = resolved.manifest, resolved.selection
    if not files:
        raise AdmissionError("workspace has no committed contribution to validate")
    member_shards, deferred = _member_shards(manifest, selected, member_closure=False)
    if manifest.impact.provider is not None:
        selected = with_deferred_world(selected, deferred)
    _runtime_validation(manifest, member_shards=member_shards)
    if _git(repository, "rev-parse", "HEAD") != source:
        raise ValidationExecutionError("diagnostic changed the committed source")
    try:
        _require_clean(repository)
    except AdmissionError as error:
        raise ValidationExecutionError("diagnostic changed working files") from error
    return {
        "schema_version": 1,
        "status": "selection-only",
        "base": base,
        "source": source,
        "files": files,
        "selection": json.loads(json.dumps(selected.__dict__)),
        "rules": selected.rules,
        "profiles": selected.profiles,
        "gates": selected.gates,
        "shards": selected.shards,
        "unexplained": selected.unexplained,
        "requires_final": selected.requires_final,
        "explain": True,
        "executed": [],
        "checks_started": False,
        "deferred_world_shards": deferred,
    }


def _drop_qualification(parent: Path, repository: Path) -> OSError | None:
    error: OSError | None = None
    try:
        shutil.rmtree(parent)
    except OSError as caught:
        error = caught
    run_git(repository, "worktree", "prune")
    return error


def _ready_member(repository: Path) -> dict[str, object]:
    """Prepare and check a detached checkout of the committed tip.

    The editing worktree stays. Ignored files that are not in the commit are
    absent from this checkout. Cleanup removes the directory and prunes the
    registration; it does not use ``git worktree remove``.
    """

    _require_clean(repository)
    source = _git(repository, "rev-parse", "HEAD")
    manifest = load_manifest(repository / "signetum.toml")
    base = _recorded_base(repository)
    approvals = qualify_member(repository, manifest, base, source)
    delivery_sources = tuple(
        synced
        for synced, kind in incorporated_syncs(repository, base, source)
        if kind == "delivery"
    )
    listed = require_checked_commits(
        repository, manifest, base, source, delivery_sources=delivery_sources
    )
    if records_only_ancestors(repository, changes_root(manifest), base, source):
        try:
            receipt = _admission_evidence(repository, source, manifest)
        except AdmissionError:
            receipt = None
        if receipt is not None:
            # Only change records changed since that evidence; source admission,
            # which judges them, has just passed. No check reads anything else new.
            return {
                "schema_version": 2,
                "kind": "member",
                "source": source,
                "base": base,
                "status": "ready",
                "valid": True,
                "checks_started": False,
                "changes": list(approvals),
                "receipt": str(_receipt_root(repository) / receipt),
                **listed,
            }
    parent = Path(tempfile.mkdtemp(prefix="signetum-ready-"))
    execution = parent / "tree"
    try:
        _git(repository, "worktree", "add", "--detach", str(execution), source)
        graph, _inputs = _runtime_validation(load_manifest(execution / "signetum.toml"))
        declares_preparation = any(gate.name == "prepare" for gate in graph.gates)

        def prepare() -> PreparationResult | None:
            # Called only once the plan shows a shard will execute.
            if not declares_preparation:
                return None
            prepared = worktree_prepare(execution, temporary="ready")
            if _git(execution, "rev-parse", "HEAD") != source:
                raise AdmissionError("qualification worktree is not the member commit")
            return prepared

        result = _validate_held(repository, "member", execution_root=execution, prepare=prepare)
    finally:
        removal_error = _drop_qualification(parent, repository)
    if removal_error is not None:
        raise InfrastructureError(
            f"qualification worktree could not be removed: {parent}"
        ) from removal_error
    return {**result, **listed}


@immutable_git_reads()
def validate(
    repository: Path, kind: str, *, delivery_authorization: dict[str, str] | None = None
) -> dict[str, object]:
    if kind == "member":
        if not _is_batch(repository):
            return _ready_member(repository)
        # ready in a batch validates the batch's exact tip for its combined change.
        kind = "batch-ready"
    elif kind != "final":
        return _validate_held(repository, kind, delivery_authorization=delivery_authorization)
    with _exclusive_batch(repository):
        record = read_record(_state_root(repository), _branch(repository))
        if record.kind != "batch":
            raise AdmissionError("final requires a registered batch workspace")
        require_batch_engine(repository)
        _require_no_merge(repository)
        _require_clean(repository)
        proposals = _proposal_paths(repository)
        if proposals:
            operation = "final" if kind == "final" else "batch ready"
            raise AdmissionError(f"{operation} refuses proposal decisions: {', '.join(proposals)}")
        return _validate_held(repository, kind, delivery_authorization=delivery_authorization)


def _is_batch(repository: Path) -> bool:
    try:
        return read_record(_state_root(repository), _branch(repository)).kind == "batch"
    except (WorkspaceError, AdmissionError):
        return False


def _validate_held(
    repository: Path,
    kind: str,
    *,
    execution_root: Path | None = None,
    delivery_authorization: dict[str, str] | None = None,
    prepare: Callable[[], PreparationResult | None] | None = None,
) -> dict[str, object]:
    return validate_workspace(
        repository,
        kind,
        configure=_runtime_validation,
        adapter_factory=RepositoryValidationAdapter,
        receipt_root=_receipt_root,
        receipt_directory=_receipt_directory,
        proposal_paths=_proposal_paths,
        check_numbering_base=_require_numbering_base,
        execute=execute_gate,
        execution_root=execution_root,
        delivery_authorization=delivery_authorization,
        prepare=prepare,
    )


def _git(repository: Path, *arguments: str, check: bool = True) -> str:
    try:
        return git_output(repository, *arguments, check=check)
    except GitError as error:
        raise AdmissionError(str(error)) from error


def _is_ancestor(repository: Path, ancestor: str, descendant: str) -> bool:
    git = _git_executable()
    completed = subprocess.run(  # nosec B603
        (git, "-C", str(repository), "merge-base", "--is-ancestor", ancestor, descendant),
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode not in (0, 1):
        raise AdmissionError(completed.stderr.strip() or "merge-base failed")
    return completed.returncode == 0


def _admission_evidence(member: Path, tip: str, manifest: RepositoryManifest) -> str:
    """Require successful tree evidence for this exact member and its inputs.

    Evidence of an ancestor stands for ``tip`` when only change records changed since.
    """

    base = _recorded_base(member)
    if not _is_ancestor(member, base, tip):
        raise AdmissionError("member does not descend from its recorded base")
    try:
        return _evidence_at(member, base, tip, manifest)
    except AdmissionError as missing:
        for ancestor in records_only_ancestors(member, changes_root(manifest), base, tip):
            try:
                return _evidence_at(member, base, ancestor, manifest)
            except AdmissionError:
                continue
        raise missing


def _optional_ready_evidence(
    member: Path, base: str, tip: str, manifest: RepositoryManifest
) -> str:
    """The member's ready evidence for ``tip``, or "" for a member admitted without it.

    Ready judged every own commit; without it admission runs the same commit check,
    so a member is never admitted on commits nothing judged.
    """

    try:
        return _admission_evidence(member, tip, manifest)
    except MissingMemberEvidence:
        pass
    delivery_sources = tuple(
        synced for synced, kind in incorporated_syncs(member, base, tip) if kind == "delivery"
    )
    require_checked_commits(member, manifest, base, tip, delivery_sources=delivery_sources)
    return ""


def ready_evidence(member: Path) -> str | None:
    """The passing ready receipt admission would bind for the member's current tip, if any."""

    try:
        tip = _git(member, "rev-parse", "HEAD")
        return _admission_evidence(member, tip, load_manifest(member / "signetum.toml"))
    except (OperationError, ValueError, GitError, OSError):
        return None


def _evidence_at(member: Path, base: str, commit: str, manifest: RepositoryManifest) -> str:
    declared_manifest = manifest
    resolved = select_repository(
        member,
        manifest,
        member_contribution_paths(member, base, commit),
        base=base,
        source=commit,
    )
    manifest, selection = resolved.manifest, resolved.selection
    required_names, deferred = _member_shards(manifest, selection)
    selection = with_deferred_world(selection, deferred)
    graph, inputs = _runtime_validation(manifest, member_shards=required_names)
    closure = set(graph.execution_order("member"))
    required = frozenset(shard.digest for shard in graph.shards if shard.name in closure)
    adapter = RepositoryValidationAdapter(member)
    member_identity = replace(
        build_evidence_identity(graph, replace(inputs, base=base), adapter),
        commit=commit,
        tree=_git(member, "rev-parse", f"{commit}^{{tree}}"),
    )
    final_graph, _ = _runtime_validation(declared_manifest)
    final_required = frozenset(
        shard.digest for shard in final_graph.shards if shard.name in closure
    )
    return find_member_evidence(
        _receipt_root(member),
        tip=commit,
        schema_digest=manifest.signetum.evidence_schema_digest,
        member_identity=member_identity,
        final_graph_digest=final_graph.digest,
        required_digests=required,
        member_values=member_values(member, base, commit),
        inputs=inputs,
        expected_selection=selection if manifest.impact.provider is not None else None,
        final_required_digests=final_required,
    )


def _stable_patch_id(repository: Path, base: str, source: str) -> str:
    return stable_patch_id(repository, base, source)


def _delivered_base(batch: Path, batch_base: str, member_tip: str, member: str) -> str:
    """The newest delivered history ``member_tip`` holds: its merge base with the batch base.

    It is the batch base for a member that holds it, and an earlier delivery tip for a
    member whose ready passed before the delivery branch advanced; both are admissible.
    """

    found = run_git(batch, "merge-base", batch_base, member_tip)
    if found.returncode not in (0, 1):
        raise AdmissionError(found.stderr.strip() or "merge-base failed")
    if found.returncode == 1 or not found.stdout.strip():
        raise AdmissionError(
            f"member {member} shares no history with the batch base {batch_base}",
            expected="open the member from the delivery branch",
        )
    return found.stdout.strip()


def _proposal_paths(repository: Path) -> tuple[str, ...]:
    """Find affected proposals in the same committed snapshots as the hook."""
    return proposal_paths(
        repository,
        load_manifest(repository / "signetum.toml"),
        _recorded_base(repository),
        _git(repository, "rev-parse", "HEAD"),
    )


def _require_numbering_base(repository: Path, base: str | None, tip: str) -> None:
    if base is None:
        return
    index = load_index(repository)
    commits = _git(
        repository, "log", "--first-parent", "--format=%H", f"{base}..{tip}"
    ).splitlines()
    for commit in commits:
        document = index.for_commit(commit)
        if document is not None and document.get("kind") == "decision-mapping":
            if document.get("attested_base") != base:
                raise AdmissionError("decision numbering is bound to a different delivery base")
            continue
        if not legacy_commit(repository, commit):
            continue
        numbering_bases = re.findall(
            r"^Signetum-Decision-Base:\s*(\S+)$", commit_message(repository, commit), re.MULTILINE
        )
        if numbering_bases and set(numbering_bases) != {base}:
            raise AdmissionError("decision numbering is bound to a different delivery base")


@immutable_git_reads()
def admit(
    batch: Path, members: tuple[Path, ...], *, messages: tuple[str, ...] | list[str]
) -> dict[str, object]:
    """Admit named members into one batch, exclusively."""

    frozen = tuple(freeze_message(message) for message in messages)
    if len(frozen) != len(members):
        raise AdmissionError("admission requires one message for each member")
    require_project_commit_messages(batch, frozen)
    with _exclusive_batch(batch):
        return _admit_held(batch, members, frozen)


def _resume_refused_merge(batch: Path, messages: tuple[str, ...]) -> None:
    """Commit a clean open merge a project hook refused, with the corrected first message."""

    if not repository_path(batch, "rev-parse", "--git-path", "MERGE_HEAD").is_file():
        return
    if not messages or _git(batch, "diff", "--name-only", "--diff-filter=U"):
        return
    pending = _pending_merge_record(
        batch, _git(batch, "rev-parse", "HEAD"), _git(batch, "rev-parse", "MERGE_HEAD")
    )
    if pending is not None:
        _continue_batch_held(batch, None, messages[:1])


def _admit_held(
    batch: Path, members: tuple[Path, ...], messages: tuple[str, ...]
) -> dict[str, object]:
    require_batch_engine(batch)
    _resume_refused_merge(batch, messages)
    _require_no_merge(batch)
    _require_clean(batch)
    batch_branch = _branch(batch)
    record = read_record(_state_root(batch), batch_branch)
    if record.kind != "batch":
        raise AdmissionError(f"refusing batch admission outside a batch workspace: {batch_branch}")
    head = _git(batch, "rev-parse", "HEAD")
    synchronized = load_index(batch).for_commit(head)
    merged = batch_sync_record(synchronized) if synchronized is not None else None
    if merged is not None and merged[1] != record.base:
        raise AdmissionError(
            f"batch synchronization {head} merged {merged[1]}, "
            f"but the recorded base is still {record.base}",
            expected=f"batch-continue --batch {batch}",
        )
    admitted: list[dict[str, object]] = []
    unchanged: list[dict[str, str]] = []
    for position, raw_member in enumerate(members):
        member = raw_member.resolve()
        if member == batch:
            raise AdmissionError("batch cannot admit itself")
        _require_clean(member)
        member_branch = _branch(member)
        member_tip = _git(member, "rev-parse", "HEAD")
        batch_tip = _git(batch, "rev-parse", "HEAD")
        member_manifest = load_manifest(member / "signetum.toml")
        member_graph, _ = _runtime_validation(member_manifest)
        member_graph.gate("prepare")
        member_graph.gate("batch")
        member_base = _recorded_base(member)
        carried = qualify_member(
            member, member_manifest, member_base, member_tip, operation="admission"
        )
        plans = delivered_plans(member, member_manifest, carried, member_tip)
        record = {"branch": member_branch, "original": member_tip, "worktree": str(member)}
        if _is_ancestor(batch, member_tip, batch_tip) and not _pending_source(
            batch, batch_branch, member_tip
        ):
            unchanged.append(record)
            continue
        require_parent_admitted(
            batch, member, read_record(_state_root(member), member_branch), member_tip
        )
        batch_base = _recorded_base(batch)
        delivered_base = _delivered_base(batch, batch_base, member_tip, member_branch)
        require_distinct_claims(
            clause_claims(
                member,
                changes_root(member_manifest),
                member_base,
                member_tip,
                own_paths=member_contribution_paths(member, member_base, member_tip),
            ),
            # The pre-merge batch manifest only locates records; the gate reads the merged one.
            # Changes delivered since the member's own delivered base are compared too.
            clause_claims(
                batch,
                load_bindings(batch / "signetum.toml").repository.changes,
                delivered_base,
                batch_tip,
            ),
            incoming_workspace=lambda _, name=member_branch: f"workspace {name}",
            existing_workspace=owning_workspace(batch, f"batch {batch_branch}"),
        )
        ready_evidence = _optional_ready_evidence(member, member_base, member_tip, member_manifest)
        patch_id = _stable_patch_id(member, delivered_base, member_tip)
        message = messages[position]
        evidence_digest = (
            evidence_sha256(batch, _receipt_root(member), ready_evidence) if ready_evidence else ""
        )
        intent = OperationIntent(
            kind="admission",
            branch=batch_branch,
            before=batch_tip,
            source=member_tip,
            base=delivered_base,
            message=message,
            attested_base=batch_base,
            parents=(batch_tip, member_tip),
            member=member_branch,
            plans=tuple(plans),
            ready_evidence=ready_evidence,
            ready_evidence_sha256=evidence_digest,
            patch_id=patch_id,
        )
        recovery = _admission_recovery(batch, members[position + 1 :])
        try:
            outcome = merge_operation(batch, intent, recovery=recovery)
        except MergeConflict:
            remember_continuation(batch, intent, messages[position + 1 :])
            pending = tuple(item.resolve() for item in members[position + 1 :])
            record_pending_admissions(batch, batch_branch, pending)
            raise
        if outcome.status in {"contained", "completed"}:
            unchanged.append(record)
            continue
        admission_commit = outcome.commit
        admitted.append(
            {
                **record,
                "patch_id": patch_id,
                "ready_evidence": ready_evidence,
                "own_ready": bool(ready_evidence),
                "plan": list(plans),
                "admission_commit": admission_commit,
            }
        )

    if batch_branch == delivery_policy(batch).branch:
        raise AdmissionError("batch source declares its own branch as the delivery target")
    try:
        preparation = worktree_prepare(batch)
    except InfrastructureError as error:
        retry = ["batch-admit", "--batch", str(batch)]
        for member in members:
            retry.extend(("--member", str(member)))
        raise InfrastructureError(str(error), expected=shlex.join(retry)) from error
    source = _git(batch, "rev-parse", "HEAD")
    static = _run_batch_gate(batch, batch_branch, source, preparation["executed"], selector=batch)
    settled = {Path(str(item["worktree"])) for item in (*admitted, *unchanged)}
    record_pending_admissions(
        batch,
        batch_branch,
        tuple(item for item in pending_admissions(batch, batch_branch) if item not in settled),
    )
    return {
        "schema_version": 1,
        "status": "admitted",
        "admission_base": static.pop("admission_base"),
        "preparation": preparation,
        "static": static,
        "batch": str(batch),
        "batch_branch": batch_branch,
        "batch_commit": _git(batch, "rev-parse", "HEAD"),
        "admitted": admitted,
        "unchanged": unchanged,
    }


def _pending_source(repository: Path, branch: str, source: str) -> bool:
    return any(
        document.get("status") == "pending"
        and document.get("branch") == branch
        and document.get("source") == source
        for document in load_index(repository).by_id.values()
    )


def _admission_recovery(batch: Path, pending: tuple[Path, ...]) -> str:
    remaining = (
        "; it then admits the pending members "
        + ", ".join(shlex.quote(str(item)) for item in pending)
        if pending
        else ""
    )
    return (
        "resolve and stage paths, commit the recorded message with git commit --no-edit, "
        f"then batch-continue --batch {batch}{remaining}"
    )


def _pending_merge_record(batch: Path, before: str, source: str) -> dict[str, object] | None:
    matches = [
        document
        for document in load_index(batch).by_id.values()
        if document.get("status") == "pending"
        and document.get("branch") == _branch(batch)
        and document.get("before") == before
        and document.get("source") == source
    ]
    if not matches:
        return None
    if len(matches) != 1:
        raise AdmissionError("conflicting pending operations claim one merge")
    return matches[0]


@immutable_git_reads()
def continue_batch(
    batch: Path,
    *,
    message: str | None = None,
    messages: tuple[str, ...] | list[str] = (),
) -> dict[str, object]:
    """Complete one batch's pending merge, exclusively."""

    frozen = freeze_message(message) if message is not None else None
    supplied = tuple(freeze_message(item) for item in messages)
    with _exclusive_batch(batch):
        return _continue_batch_held(batch, frozen, supplied)


def _continue_batch_held(
    batch: Path, message: str | None, messages: tuple[str, ...] = ()
) -> dict[str, object]:
    require_batch_engine(batch)
    merge_head = repository_path(batch, "rev-parse", "--git-path", "MERGE_HEAD")
    if not merge_head.is_file():
        return _continue_committed_batch_merge(batch, message, messages)
    unmerged = _git(batch, "diff", "--name-only", "--diff-filter=U")
    if unmerged:
        raise AdmissionError(
            f"unresolved merge paths: {unmerged}",
            expected=f"git -C {batch} add <resolved-paths>; "
            f"git -C {batch} commit --no-edit; batch-continue --batch {batch}",
        )
    staged = _git(batch, "diff", "--cached", "--name-only")
    if not staged:
        raise AdmissionError("batch continuation has no staged resolution")
    before = _git(batch, "rev-parse", "HEAD")
    staged_tree = _git(batch, "write-tree")
    other = _git(batch, "rev-parse", "MERGE_HEAD")
    pending = _pending_merge_record(batch, before, other)
    against_first = set(_git(batch, "diff", "--name-only", before, staged_tree).splitlines())
    against_second = set(_git(batch, "diff", "--name-only", other, staged_tree).splitlines())
    repaired = tuple(sorted(against_first & against_second))
    if pending is None:
        raise AdmissionError(
            "batch has no recorded merge to continue",
            expected="finish a merge an older engine started with the engine that opened the batch",
        )
    frozen = pending.get("message")
    if not isinstance(frozen, str):
        raise AdmissionError("pending operation message is invalid")
    corrected = message if message is not None else (messages[0] if messages else None)
    if corrected is not None and corrected != frozen:
        # Nothing was committed, so the operator may supply a corrected message.
        pending = replace_pending_message(batch, pending, corrected)
        frozen = corrected
    _require_modern_continuation(message, messages, frozen, pending)
    resolution = create_commit(
        batch,
        tree=staged_tree,
        parents=(before, other),
        message=frozen,
        identity=other,
    )
    with _selection_checkout(batch, resolution, prepare=False) as selector:
        require_source_admission(
            selector, load_manifest(selector / "signetum.toml"), _recorded_base(batch), resolution
        )
    preparation = worktree_prepare(batch, allow_merge=True)
    with _selection_checkout(batch, resolution) as selector:
        static = _run_batch_gate(
            batch,
            _branch(batch),
            resolution,
            preparation["executed"],
            selector=selector,
            recorded_tip=False,
        )
    if _git(batch, "rev-parse", "HEAD") != before or _git(batch, "write-tree") != staged_tree:
        raise ValidationExecutionError("validation changed staged merge identity")
    if run_git(batch, "diff", "--quiet").returncode:
        raise ValidationExecutionError("validation changed merge working files")
    _commit_frozen_message(batch, frozen)
    committed = _git(batch, "rev-parse", "HEAD")
    _complete_operation(batch, intent_from_document(pending), committed)
    return _finish_batch_merge(batch, committed, other, preparation, static, repaired)


def withdraw_admission(batch: Path, tip: str) -> dict[str, object]:
    """Withdraw the pending admission of ``tip`` that produced no commit, exclusively."""

    with _exclusive_batch(batch):
        return _withdraw_held(batch, tip)


def _withdraw_held(batch: Path, tip: str) -> dict[str, object]:
    if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", tip) is None:
        raise AdmissionError("admission withdrawal requires the member tip as a full commit")
    require_batch_engine(batch)
    branch = _branch(batch)
    if read_record(_state_root(batch), branch).kind != "batch":
        raise AdmissionError(f"admission withdrawal requires a batch workspace: {branch}")
    head = _git(batch, "rev-parse", "HEAD")
    open_merge = run_git(batch, "rev-parse", "--verify", "--quiet", "MERGE_HEAD")
    merging = open_merge.stdout.strip() if open_merge.returncode == 0 else None
    pending = [
        document
        for document in load_index(batch).by_id.values()
        if document.get("status") == "pending"
        and document.get("branch") == branch
        and document.get("kind") == "admission"
    ]
    matching = [document for document in pending if document.get("source") == tip]
    if not matching:
        if merging is not None:
            raise AdmissionError(
                f"the open merge in {batch} is not a pending admission of {tip}",
                expected=f"inspect status in {batch}; finish other merges with batch-continue",
            )
        if any(
            document.get("status") == "completed"
            and document.get("branch") == branch
            and document.get("kind") == "admission"
            and document.get("source") == tip
            for document in load_index(batch).by_id.values()
        ):
            raise AdmissionError(
                f"the admission of {tip} is already committed; a committed admission stays",
                expected="leave it admitted, or follow the delivery and recovery reference",
            )
        return {
            "schema_version": 1,
            "status": "absent",
            "batch": str(batch),
            "batch_branch": branch,
            "batch_commit": head,
            "source": tip,
        }
    if len(matching) != 1:
        raise AdmissionError("conflicting pending operations claim one admission")
    document = matching[0]
    if document.get("before") != head:
        raise AdmissionError(
            "the pending admission does not start at the batch tip",
            expected=f"inspect status in {batch}; finish the merge with batch-continue",
        )
    if merging is not None and merging != tip:
        raise AdmissionError(f"the open merge in {batch} merges {merging}, not {tip}")
    released = [str(item) for item in pending_admissions(batch, branch)]
    record = record_withdrawal(
        batch,
        document,
        {
            "status": "withdrawn",
            "withdrawn_at": datetime.now(UTC).isoformat(),
            "released_pending": released,
        },
    )
    if merging is not None:
        aborted = run_git(batch, "merge", "--abort")
        if aborted.returncode:
            raise AdmissionError(aborted.stderr.strip() or "cannot abort the open admission merge")
    if _git(batch, "rev-parse", "HEAD") != head:
        raise AdmissionError("withdrawal moved the batch tip")
    _require_clean(batch)
    remove_pending_operation(batch, str(document["id"]))
    clear_pending_admissions(batch, branch)
    return {
        "schema_version": 1,
        "status": "withdrawn",
        "batch": str(batch),
        "batch_branch": branch,
        "batch_commit": head,
        "source": tip,
        "member": document.get("member"),
        "aborted_merge": merging is not None,
        "released_pending": released,
        "record": str(record),
    }


def _require_modern_continuation(
    message: str | None,
    messages: tuple[str, ...],
    frozen: str,
    pending: Mapping[str, object],
) -> None:
    if message is not None and message != frozen:
        raise AdmissionError(
            "recorded operation conflicts with this request",
            expected="retry the same operation and message, or leave the recorded proof",
        )
    supplied = ((message,) if message is not None else ()) + messages
    if not supplied:
        return
    if supplied[0] != frozen:
        raise AdmissionError(
            "recorded operation conflicts with this request",
            expected="retry the same operation and message, or leave the recorded proof",
        )
    stored = pending.get("continuation_messages")
    if not stored:
        stored_messages: tuple[str, ...] = ()
    elif isinstance(stored, list) and all(isinstance(item, str) for item in stored):
        stored_messages = tuple(item for item in stored if isinstance(item, str))
    else:
        raise AdmissionError("stored continuation messages are invalid")
    if supplied[1:] and tuple(supplied[1:]) != stored_messages:
        raise AdmissionError(
            "recorded operation conflicts with this request",
            expected="retry the same continuation messages",
        )


def _commit_frozen_message(repository: Path, message: str) -> None:
    path = write_message_copy(repository, message)
    try:
        completed = run_git(repository, "commit", "--cleanup=verbatim", "-F", str(path))
    finally:
        path.unlink(missing_ok=True)
    if completed.returncode != 0:
        raise AdmissionError(completed.stderr.strip() or completed.stdout.strip())


def _continue_committed_batch_merge(
    batch: Path, message: str | None, messages: tuple[str, ...] = ()
) -> dict[str, object]:
    """Continue a merge the operator already committed with the recorded message."""
    _require_clean(batch)
    committed = _git(batch, "rev-parse", "HEAD")
    parents = _git(batch, "show", "-s", "--format=%P", committed).split()
    if len(parents) != 2:
        raise AdmissionError("batch has no merge to continue")
    before, other = parents
    if verified_batch_tip(batch, _branch(batch), _recorded_base(batch)) == committed:
        raise AdmissionError("batch has no recorded merge to continue")
    pending = _pending_merge_record(batch, before, other)
    recorded = None if pending is not None else load_index(batch).for_commit(committed)
    synced = batch_sync_record(recorded) if recorded is not None else None
    if pending is not None:
        frozen = pending.get("message")
        if not isinstance(frozen, str):
            raise AdmissionError("pending operation message is invalid")
        _require_modern_continuation(message, messages, frozen, pending)
        if commit_message(batch, committed) != frozen:
            raise AdmissionError("batch has no recorded merge to continue")
    elif synced is not None and synced == (_recorded_base(batch), other):
        # A reader already bound this synchronization, but its gate never passed
        # and the batch base was not advanced; the gate and the advance remain.
        pass
    else:
        raise AdmissionError(
            "batch has no recorded merge to continue",
            expected="finish a merge an older engine started with the engine that opened the batch",
        )
    against_first = set(_git(batch, "diff", "--name-only", before, committed).splitlines())
    against_second = set(_git(batch, "diff", "--name-only", other, committed).splitlines())
    preparation = worktree_prepare(batch)
    static = _run_batch_gate(
        batch,
        _branch(batch),
        committed,
        preparation["executed"],
        selector=batch,
        recorded_tip=False,
    )
    # Completing only after the gate keeps a failed gate retryable by batch-continue.
    if pending is not None:
        _complete_operation(batch, intent_from_document(pending), committed)
    return _finish_batch_merge(
        batch, committed, other, preparation, static, tuple(sorted(against_first & against_second))
    )


def _finish_batch_merge(
    batch: Path,
    committed: str,
    other: str,
    preparation: PreparationResult,
    static: dict[str, object],
    repaired: tuple[str, ...],
) -> dict[str, object]:
    batch_base = _recorded_base(batch)
    if batch_base is None:
        raise AdmissionError("continued admission has no approved batch base")
    record_verified_batch(batch, _branch(batch), committed)
    recorded = load_index(batch).for_commit(committed)
    if recorded is not None and batch_sync_record(recorded) is not None:
        _advance_base(batch, batch_base, other, committed)
    else:
        body = commit_message(batch, committed)
        if re.findall(r"^Signetum-Batch-Sync:\s*(\S+)$", body, re.MULTILINE) == [other]:
            _advance_base(batch, batch_base, other, committed)
    resumed: dict[str, object] | None = None
    if pending := pending_admissions(batch, _branch(batch)):
        stored = continuation_messages(batch, committed)
        if stored is None or len(stored) != len(pending):
            raise AdmissionError(
                "batch continuation is missing frozen messages for the remaining members",
                expected=f"retry batch-continue --batch {batch} after the recorded admission",
            )
        try:
            resumed = _admit_held(batch, pending, stored)
        except OperationError as error:
            raise type(error)(
                f"batch-continue committed {committed}; admitting pending members stopped: {error}",
                expected=error.expected,
            ) from error
    return {
        **({"resumed_admission": resumed} if resumed is not None else {}),
        "schema_version": 1,
        "status": "continued",
        "admission_base": static.pop("admission_base"),
        "preparation": preparation,
        "repaired_paths": list(repaired),
        "static": static,
        "batch": str(batch),
        "batch_commit": _git(batch, "rev-parse", "HEAD"),
        "admission_commit": committed,
    }


def _advance_base(batch: Path, previous: str, delivered: str, tip: str) -> None:
    """Rebind the batch record once committed history attests the merged delivery."""

    if _attested_base(batch, tip) != delivered:
        raise AdmissionError("batch synchronization does not attest the merged delivery tip")
    _delivery_provenance(batch, delivered, tip)
    try:
        advance_batch_base(_state_root(batch), _branch(batch), previous, delivered)
    except WorkspaceError as error:
        raise AdmissionError(str(error)) from error


def sync_batch(batch: Path, source: Path | None = None, *, message: str) -> dict[str, object]:
    """Merge the fresh delivery tip into one open batch, exclusively."""

    frozen = freeze_message(message)
    require_project_commit_message(batch, frozen)
    if source is not None:
        raise AdmissionError(
            "a batch synchronizes only from the delivery branch",
            expected=f"run maintenance workspace-sync without --batch in {batch}",
        )
    with _exclusive_batch(batch):
        return _sync_batch_held(batch, frozen)


def _sync_batch_held(batch: Path, message: str) -> dict[str, object]:
    require_batch_engine(batch)
    _require_no_merge(batch)
    _require_clean(batch)
    branch = _branch(batch)
    record = read_record(_state_root(batch), branch)
    delivery_branch, delivered = fresh_delivery(batch)
    if record.kind != "batch" or branch == delivery_branch:
        raise AdmissionError("batch synchronization requires an integration batch")
    base = record.base
    tip = _git(batch, "rev-parse", "HEAD")
    attested = _attested_base(batch, tip)
    if attested is not None and attested != base and _is_ancestor(batch, base, attested):
        # A committed synchronization whose record update was interrupted.
        _advance_base(batch, base, attested, tip)
        base = attested
    if attested != base:
        raise AdmissionError("batch provenance does not attest to the recorded base")
    _delivery_provenance(batch, base, tip)
    if not _is_ancestor(batch, base, delivered):
        raise AdmissionError(
            f"delivery tip {delivered} does not descend from the batch base {base}",
            expected="inspect the delivery branch history; a batch never takes rewritten history",
        )
    result: dict[str, object] = {
        "schema_version": 1,
        "batch": str(batch),
        "batch_branch": branch,
        "previous_base": base,
        "base": delivered,
    }
    if delivered == base:
        if verified_batch_tip(batch, branch, base) == tip:
            return {**result, "status": "unchanged", "batch_commit": tip}
    else:
        changes = load_bindings(batch / "signetum.toml").repository.changes
        require_distinct_claims(
            clause_claims(batch, changes, base, tip),
            clause_claims(batch, changes, base, delivered),
            incoming_workspace=owning_workspace(batch, f"batch {branch}"),
            existing_workspace=owning_workspace(batch, f"{delivery_branch} at {delivered}"),
        )
        intent = OperationIntent(
            kind="batch-sync",
            branch=branch,
            before=tip,
            source=delivered,
            base=base,
            message=message,
            attested_base=delivered,
            parents=(tip, delivered),
            previous_base=base,
            tree=(
                _git(batch, "rev-parse", f"{tip}^{{tree}}")
                if _is_ancestor(batch, delivered, tip)
                else None
            ),
        )
        recovery = (
            "resolve and stage paths, commit the recorded message with git commit --no-edit, "
            f"then batch-continue --batch {batch}"
        )
        if intent.tree is not None:
            merged = commit_operation(batch, intent)
            if _git(batch, "rev-parse", "HEAD") != merged:
                completed = subprocess.run(  # nosec B603
                    (_git_executable(), "-C", str(batch), "merge", "--ff-only", merged),
                    check=False,
                    capture_output=True,
                    text=True,
                )
                if completed.returncode != 0:
                    detail = completed.stderr.strip() or completed.stdout.strip()
                    raise OperationFailed(detail or "batch synchronization merge failed")
        else:
            outcome = merge_operation(batch, intent, recovery=recovery)
            merged = outcome.commit
        tip = _git(batch, "rev-parse", "HEAD")
        if tip != merged:
            raise AdmissionError("batch synchronization commit is not the branch tip")
        _advance_base(batch, base, delivered, tip)
    try:
        preparation = worktree_prepare(batch)
    except InfrastructureError as error:
        retry = ["maintenance", "workspace-sync"]
        raise InfrastructureError(
            str(error), expected=f"run {shlex.join(retry)} in {batch} again"
        ) from error
    static = _run_batch_gate(batch, branch, tip, preparation["executed"], selector=batch)
    return {
        **result,
        "status": "synchronized",
        "admission_base": static.pop("admission_base"),
        "preparation": preparation,
        "static": static,
        "batch_commit": _git(batch, "rev-parse", "HEAD"),
    }


def _admission_paths(batch: Path, before: str, source: str) -> tuple[str, ...]:
    changed = _git(batch, "diff", "--name-only", "-z", "--no-renames", before, source)
    return tuple(sorted(path for path in changed.split("\0") if path))


@contextmanager
def _selection_checkout(batch: Path, resolution: str, *, prepare: bool = True) -> Iterator[Path]:
    """Give admission and selection the resolved merge as a clean detached checkout.

    A conflict resolution is staged, not committed, so only a temporary checkout
    of its synthetic merge can be the committed source a provider requires.
    Current-source journal admission also requires this exact committed source.
    """

    if _git(batch, "rev-parse", "HEAD") == resolution:
        yield batch
        return
    parent = Path(tempfile.mkdtemp(prefix="signetum-selection-"))
    execution = parent / "tree"
    try:
        _git(batch, "worktree", "add", "--detach", str(execution), resolution)
        manifest = load_manifest(execution / "signetum.toml")
        graph, _ = _runtime_validation(manifest)
        # Only a selection provider executes in this checkout; path rules need nothing.
        if (
            prepare
            and manifest.impact.provider is not None
            and any(gate.name == "prepare" for gate in graph.gates)
        ):
            worktree_prepare(execution, temporary="batch-continue")
        yield execution
    finally:
        removal_error = _drop_qualification(parent, batch)
    if removal_error is not None:
        raise InfrastructureError(
            f"selection worktree could not be removed: {parent}"
        ) from removal_error


def _batch_graph(batch: Path, selector: Path, before: str, source: str) -> ValidationGraph:
    """Resolve the declared batch gate for the admitted increment.

    The increment runs from the last batch tip whose gate passed to the new tip.
    Admission runs only what the repository declares for the batch gate, which
    may be no integration check at all; final stays complete, so cross-member
    failures surface there.
    """

    manifest = load_manifest(selector / "signetum.toml")
    files = _admission_paths(batch, before, source)
    if files:
        manifest = select_repository(selector, manifest, files, base=before, source=source).manifest
    return _runtime_validation(manifest)[0]


def _run_batch_gate(
    batch: Path,
    branch: str,
    source: str,
    prepared_names: list[str],
    *,
    selector: Path,
    recorded_tip: bool = True,
) -> dict[str, object]:
    base = _recorded_base(batch)
    if base is None:
        raise AdmissionError("batch has no recorded base")
    require_source_admission(selector, load_manifest(selector / "signetum.toml"), base, source)
    declared, _ = _runtime_validation(load_manifest(batch / "signetum.toml"))
    prepared = frozenset(shard.digest for shard in declared.shards if shard.name in prepared_names)
    before = verified_batch_tip(batch, branch, base)
    if records_only(
        selector, changes_root(load_manifest(selector / "signetum.toml")), before, source
    ):
        # Source admission above judged the only changes; no check reads them.
        if recorded_tip:
            record_verified_batch(batch, branch, source)
        return {"status": "records-only", "executed": [], "admission_base": before}
    graph = _batch_graph(batch, selector, before, source)
    try:
        static = run_diagnostic_gate(
            batch,
            graph,
            "batch",
            executed=set(prepared),
            advisory_world=True,
            admission_base=before,
            member_base=before,
        )
    except ValidationExecutionError as error:
        remember_failure(
            batch,
            branch,
            gate="batch",
            base=base,
            tip=_git(batch, "rev-parse", "HEAD"),
            error=error,
        )
        raise
    forget_failures(batch, branch)
    if recorded_tip:
        record_verified_batch(batch, branch, source)
    return {**static, "admission_base": before}


def _open_admission(
    batch: Path, members: tuple[Path, ...], messages: tuple[str, ...]
) -> dict[str, object]:
    """Enter the new batch's repository engine before initial admission."""
    engine = batch / "skills/signetum/scripts/engine"
    if not (engine / "signetum/lifecycle.py").is_file():
        raise AdmissionError("repository engine is absent from the batch")
    worktree_prepare(batch)
    program = (
        "import sys; sys.path.insert(0,sys.argv.pop(1)); "
        "from signetum.lifecycle import main; raise SystemExit(main())"
    )
    python = batch / ".venv/bin/python"
    if not python.is_file():
        raise AdmissionError("repository preparation did not provide the batch interpreter")
    command = [
        str(python),
        "-I",
        "-B",
        "-c",
        program,
        str(engine),
        "batch-admit",
        "--batch",
        str(batch),
    ]
    for member in members:
        command.extend(("--member", str(member)))
    with tempfile.TemporaryDirectory(prefix="signetum-messages-") as directory:
        message_dir = Path(directory)
        for index, message in enumerate(messages):
            path = message_dir / f"message-{index}.txt"
            path.write_bytes(message.encode())
            command.extend(("--message-file", str(path)))
        completed = wt.run_tool(batch, tuple(command), required=False, timeout_seconds=1800)
    try:
        result = json.loads(completed.stdout.splitlines()[-1])
        if not isinstance(result, dict):
            raise ValueError("batch engine returned no operation result")
    except (ValueError, IndexError) as error:
        raise InfrastructureError(
            "batch engine returned no valid operation result: " + completed.stderr.strip()
        ) from error
    if completed.returncode:
        category = {
            "conflict": MergeConflict,
            "failed": OperationFailed,
            "infrastructure_error": InfrastructureError,
        }.get(result.get("status"), AdmissionError)
        raise category(
            str(result.get("cause", completed.stderr.strip())),
            expected=str(
                result.get("expected", f"run batch-admit --batch {batch} with its engine")
            ),
        )
    return {
        key: value
        for key, value in result.items()
        if key not in {"operation", "outcome", "exit_code", "schema_version"}
    }


@immutable_git_reads()
def batch_open(
    repository: Path,
    members: tuple[Path, ...],
    name: str | None = None,
    *,
    actor: str,
    source: str,
    messages: tuple[str, ...] | list[str],
) -> dict[str, object]:
    frozen = tuple(freeze_message(message) for message in messages)
    if not members:
        raise AdmissionError("batch-open requires explicitly named members")
    if len(frozen) != len(members):
        raise AdmissionError("batch-open requires one message for each member")
    if not actor.strip() or not source.strip():
        raise AdmissionError("batch-open requires non-empty actor and source")
    # Before the batch workspace or branch exists, so a refusal leaves nothing behind.
    require_project_commit_messages(repository, frozen)
    first_tip = _git(members[0].resolve(), "rev-parse", "HEAD")
    preflight_merge_message(repository, fresh_delivery(repository)[1], first_tip, frozen[0])
    engine = opening_engine(repository)
    member_names = tuple(_branch(member.resolve()) for member in members)
    task = (
        name
        if name is not None
        else "-and-".join(branch.split("/", 1)[-1].replace("/", "-") for branch in member_names)
    )
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,95}", task) is None:
        raise AdmissionError(
            "batch name requires a lowercase task slug of at most 96 characters; use --name"
        )
    _, approved_base = fresh_delivery(repository)
    branch = f"batch/{task}"
    opened = open_workspace(
        repository,
        branch,
        approved_base,
        kind="batch",
        members=member_names,
        engine=engine,
        authorization=BatchAuthorization(
            actor, source, datetime.now(UTC).isoformat(), member_names
        ),
    )
    batch = Path(str(opened["worktree"]))
    pin = read_record(_state_root(batch), branch).engine
    result = (
        _open_admission(batch, members, frozen)
        if pin is not None and pin.source == "repository"
        else admit(batch, members, messages=frozen)
    )
    return {
        **result,
        "status": "opened",
        "worktree": str(batch),
        "commit_check": opened["commit_check"],
    }


def _require_worktree_directory(path: Path, role: str) -> None:
    if not path.is_dir():
        raise AdmissionError(
            f"{role} must be an existing worktree directory; a branch name is not a path: {path}"
        )


def batch_deliver(
    source: Path, target: Path, expected_base: str, expected_tip: str, *, message: str
) -> dict[str, object]:
    result = _publish(source, target, expected_base, expected_tip, message=message)
    result["cleanup"] = cleanup_after_delivery(target)
    return result


@immutable_git_reads()
def _publish(
    source: Path, target: Path, expected_base: str, expected_tip: str, *, message: str
) -> dict[str, object]:
    frozen = freeze_message(message)
    _require_worktree_directory(source, "source")
    _require_worktree_directory(target, "target")
    require_project_commit_message(source, frozen)
    with _exclusive_batch(source):
        return _deliver_held(source, target, expected_base, expected_tip, frozen)


def _deliver_held(
    source: Path, target: Path, expected_base: str, expected_tip: str, message: str
) -> dict[str, object]:
    started = perf_counter()
    require_batch_engine(source)
    _require_clean(source)
    _require_clean(target)
    if _git(source, "rev-parse", "HEAD") != expected_tip:
        raise AdmissionError("source tip differs from expected batch tip")
    recorded_base = _recorded_base(source)
    if recorded_base != expected_base:
        raise AdmissionError("recorded batch base differs from expected base")
    target_branch = _branch(target)
    if target_branch != delivery_policy(source).branch:
        raise AdmissionError("target branch is not the repository-declared delivery branch")
    required = required_delivery_level(source, expected_base, expected_tip, target_branch)
    matching_receipt, payload = _delivery_credential(
        source, expected_base, expected_tip, target_branch, required
    )
    binding = require_publication_binding(source, payload, source=expected_tip, base=expected_base)
    bound_at = perf_counter()
    publication = publish_batch(
        source,
        target,
        expected_base,
        expected_tip,
        target_branch,
        git=_git,
        remote_tip=_remote_branch_tip,
        is_ancestor=_is_ancestor,
        message=message,
    )
    return {
        "schema_version": 1,
        "status": "delivered",
        "base": expected_base,
        "source": expected_tip,
        "target": str(target),
        "target_branch": target_branch,
        "delivery_commit": publication.commit,
        "remote": publication.remote,
        "members": binding.members,
        "plans": binding.plans,
        "validation": {
            "level": payload.get("kind"),
            "required": required,
            "receipt": str(matching_receipt),
            **({"final_receipt": str(matching_receipt)} if payload.get("kind") == "final" else {}),
            "source": expected_tip,
        },
        "phase_seconds": {
            "binding": bound_at - started,
            "publication": perf_counter() - bound_at,
        },
    }


CREDENTIAL_KINDS = {"final": ("final",), "ready": ("final", "batch-ready")}
"""The lifecycle receipt kinds each required delivery level accepts."""


def _delivery_credential(
    source: Path, base: str, tip: str, target_branch: str, required: str
) -> tuple[Path, dict[str, object]]:
    """The newest valid credential of an accepted kind for the exact tip, base and engine."""

    accepted = CREDENTIAL_KINDS[required]
    root = _receipt_root(source)
    receipts = sorted(
        (path for kind in accepted for path in root.glob(f"{kind}-lifecycle-*.json")),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    engine = runtime_identity.identity()
    exact = False
    for path in receipts:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if (
            payload.get("kind") in accepted
            and payload.get("source") == tip
            and payload.get("base") == base
            and payload.get("valid") is True
        ):
            exact = True
            if final_engine(payload) == engine:
                return path, payload
    rerun = "final" if required == "final" else "ready or final"
    if exact:
        raise AdmissionError(
            f"the {required} credential lacks the current engine identity; rerun {rerun}"
        )
    raise AdmissionError(
        f"target {target_branch} requires a {required} credential for the exact batch tip "
        f"and base; none binds {tip}",
        expected=f"run {rerun} in the batch for its current tip",
    )


def _remote_branch_tip(repository: Path, branch: str) -> str:
    git = _git_executable()
    completed = subprocess.run(  # nosec B603
        (git, "-C", str(repository), "ls-remote", "--heads", "origin", branch),
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise AdmissionError(completed.stderr.strip() or "remote branch lookup failed")
    lines = tuple(line for line in completed.stdout.splitlines() if line.strip())
    if len(lines) != 1:
        raise AdmissionError(f"remote branch identity is not unique: {branch}")
    return lines[0].split()[0]


def _git_executable() -> str:
    executable = which("git")
    if executable is None:
        raise GitInfrastructureError("Git executable is unavailable")
    return executable


def _parser() -> argparse.ArgumentParser:
    parser = OperationParser(prog="lifecycle")
    commands = parser.add_subparsers(dest="command", required=True)
    workspace = commands.add_parser("workspace-open")
    workspace.add_argument("branch")
    workspace.add_argument("base")
    readiness = commands.add_parser("ready")
    readiness.add_argument(
        "--explain", action="store_true", help="Show the selection without running checks."
    )
    opening = commands.add_parser("batch-open")
    opening.add_argument("--name")
    opening.add_argument("--actor", required=True, help="Owner who authorized this batch.")
    opening.add_argument("--source", required=True, help="Source of the owner authorization.")
    opening.add_argument("--member", type=Path, action="append", required=True)
    opening.add_argument(
        "--message-file",
        type=Path,
        action="append",
        required=True,
        help="Commit message file, one per --member, in the same order.",
    )
    admission = commands.add_parser("batch-admit")
    admission.add_argument("--batch", type=Path, required=True)
    admission.add_argument("--member", type=Path, action="append", required=True)
    admission.add_argument(
        "--message-file",
        type=Path,
        action="append",
        required=True,
        help="Commit message file, one per --member, in the same order.",
    )
    continuation = commands.add_parser("batch-continue")
    continuation.add_argument("--batch", type=Path, required=True)
    continuation.add_argument(
        "--message-file",
        type=Path,
        action="append",
        help=(
            "Message file. For a structured operation it must match the frozen merge message. "
            "For a legacy admission, pass one file for each remaining member."
        ),
    )
    final = commands.add_parser("final")
    final.add_argument("--deliver", action="store_true", help="Publish after successful final.")
    final.add_argument("--target", type=Path, help="Existing delivery worktree directory.")
    final.add_argument("--actor", help="Owner who explicitly authorized delivery.")
    final.add_argument("--source", help="Source of the explicit delivery authorization.")
    final.add_argument(
        "--message-file",
        type=Path,
        help="Commit message file for the publication commit. Required with --deliver.",
    )
    delivery = commands.add_parser(
        "batch-deliver",
        help="Publish a reviewed batch. Source and target are existing worktree directories.",
    )
    delivery.add_argument(
        "source",
        type=Path,
        help="Existing batch worktree directory. A branch name is not a path.",
    )
    delivery.add_argument(
        "target",
        type=Path,
        help="Existing delivery worktree directory. A branch name is not a path.",
    )
    delivery.add_argument("expected_base", help="Full commit of the expected batch base.")
    delivery.add_argument("expected_batch_tip", help="Full commit of the reviewed batch tip.")
    delivery.add_argument(
        "--message-file",
        type=Path,
        required=True,
        help="Commit message file for the publication commit.",
    )
    return parser


def _dispatch(
    repository: Path, supplied: list[str], deliver: Callable[..., dict[str, object]]
) -> dict[str, object]:
    parsed = _parser().parse_args(supplied)
    engine = (
        runtime_identity.identity()
        if parsed.command.startswith("batch-") or parsed.command == "final"
        else None
    )
    result: dict[str, object]
    if parsed.command == "workspace-open":
        result = workspace_open(repository, parsed.branch, parsed.base)
    elif parsed.command == "ready":
        result = explain_ready(repository) if parsed.explain else validate(repository, "member")
    elif parsed.command == "batch-open":
        result = batch_open(
            repository,
            tuple(parsed.member),
            parsed.name,
            actor=parsed.actor,
            source=parsed.source,
            messages=read_message_files(parsed.message_file),
        )
    elif parsed.command == "batch-admit":
        result = admit(
            parsed.batch.resolve(),
            tuple(parsed.member),
            messages=read_message_files(parsed.message_file),
        )
    elif parsed.command == "batch-continue":
        result = continue_batch(
            parsed.batch.resolve(),
            messages=read_message_files(parsed.message_file) if parsed.message_file else (),
        )
    elif parsed.command == "final":
        if parsed.deliver and (
            parsed.target is None
            or parsed.message_file is None
            or not parsed.actor
            or not parsed.actor.strip()
            or not parsed.source
            or not parsed.source.strip()
        ):
            raise AdmissionError(
                "final --deliver requires --target, --actor, --source and --message-file"
            )
        delivery_options = (parsed.target, parsed.actor, parsed.source, parsed.message_file)
        if not parsed.deliver and any(delivery_options):
            raise AdmissionError("delivery options require final --deliver")
        if parsed.deliver:
            publication_message = read_message_file(parsed.message_file)
            result = validate(
                repository,
                "final",
                delivery_authorization={"actor": parsed.actor, "source": parsed.source},
            )
            base, tip = result["base"], result["source"]
            listed = {name: result[name] for name in LISTED_COMMITS if name in result}
            if not isinstance(base, str) or not isinstance(tip, str):
                raise AdmissionError("final did not produce exact publication identities")
            result = deliver(
                repository, parsed.target.resolve(), base, tip, message=publication_message
            )
            result["delivery_authorization"] = {"actor": parsed.actor, "source": parsed.source}
            result.update(listed)
        else:
            result = validate(repository, "final")
    else:
        result = deliver(
            parsed.source.resolve(),
            parsed.target.resolve(),
            parsed.expected_base,
            parsed.expected_batch_tip,
            message=read_message_file(parsed.message_file),
        )
    return result if engine is None else {**result, "engine": engine}


def main(arguments: list[str] | None = None) -> int:
    return _run(sys.argv[1:] if arguments is None else arguments, batch_deliver)


def queue_main(arguments: list[str]) -> int:
    """The queue finishes delivery from the target after this batch process exits."""
    return _run(arguments, _publish)


def _run(supplied: list[str], deliver: Callable[..., dict[str, object]]) -> int:
    operation = supplied[0] if supplied else "lifecycle"
    repository = Path.cwd().resolve()
    return run_operation(
        repository,
        operation,
        lambda: _dispatch(repository, supplied, deliver),
        state_root=_state_root,
    )


if __name__ == "__main__":
    sys.exit(main())
