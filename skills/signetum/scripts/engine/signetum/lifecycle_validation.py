"""Shared readiness, exact validation and final review receipt publication."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, Protocol

from signetum.change.member import qualify_member
from signetum.change.paths import changes_root
from signetum.change.scope import changed_commitments, delivery_scope
from signetum.commit_check import require_checked_commits
from signetum.decision_identity import numbered_targets
from signetum.development_store import DevelopmentReviewError
from signetum.development_store import reconciliation_summary as source_reconciliation_summary
from signetum.deviations import DeviationError, approval_view, reconciliation_summary
from signetum.engine_pin import require_batch_engine
from signetum.evidence.receipts import EvidenceReceipt
from signetum.execution_review import execution_review_inputs
from signetum.gate_records import (
    forget_failures,
    remember_failure,
)
from signetum.git import git_output, immutable_git_reads
from signetum.manifest import RepositoryManifest, load_manifest
from signetum.operations import AdmissionError
from signetum.preparation import PreparationResult
from signetum.provenance import members_and_plans
from signetum.publication_binding import bind_publication, review_local_inputs
from signetum.repository_selection import select_repository
from signetum.source_admission import require_source_admission
from signetum.synchronization import member_contribution_paths
from signetum.validation import ValidationGraph
from signetum.validation.configuration import member_shards as select_member_shards
from signetum.validation.configuration import with_deferred_world
from signetum.validation.execution import (
    InheritedEvidence,
    ValidationAdapter,
    ValidationExecutionError,
    ValidationInfrastructureError,
    ValidationInputs,
    execute_gate,
)
from signetum.validation.inheritance import find_test_inheritance
from signetum.validation.receipt_store import ReceiptStore
from signetum.validation.review import member_recovery_review, recovery_projection
from signetum.waivers import WaiverError, load_waivers
from signetum.workspaces import branch_name, recorded_base, require_clean

BATCH_KINDS = frozenset({"final", "batch-ready"})
"""Kinds that validate a batch tip and bind it for publication."""

LIFECYCLE_PREFIX = {"batch-ready": "batch-ready"}
"""Lifecycle receipt prefixes that differ from the executed gate name."""


def combined_paths(repository: Path, base: str, source: str) -> tuple[str, ...]:
    """Every path the batch changes since its recorded base: the combined impact."""
    changed = git_output(
        repository, "diff", "--name-only", "-z", "--no-renames", base, source, strip=False
    )
    return tuple(sorted(path for path in changed.split("\0") if path))


class ValidationConfiguration(Protocol):
    def __call__(
        self, manifest: RepositoryManifest, *, member_shards: tuple[str, ...] | None = None
    ) -> tuple[ValidationGraph, ValidationInputs]:
        """Resolve the adapter's maintained profile resources into declared inputs."""


class AdapterFactory(Protocol):
    def __call__(self, repository: Path, *, member_base: str | None = None) -> ValidationAdapter:
        """Construct repository effects for the common execution owner."""


def _carried_approval(view: dict[str, object]) -> dict[str, object]:
    """Expose the recorded owner authorization; evidence binds exact source."""

    approval = view.get("approval")
    change_id = view.get("change_id")
    if not isinstance(approval, dict) or not isinstance(change_id, str):
        raise AdmissionError(f"carried change has no approval record: {change_id}")
    return {
        "change_id": change_id,
        "actor": approval["actor"],
        "recorded_at": approval["recorded_at"],
        "statement": approval.get("statement") or approval.get("source"),
        "contract_digest": view["contract_digest"],
    }


def _unfinished_work(
    deviations: dict[str, Any], observations: dict[str, Any]
) -> list[dict[str, object]]:
    """Every deferred item the delivery leaves owed, from both journals, in one list."""
    return [
        *(
            {
                "id": f"{change['change_id']}/{row['id']}",
                "change_id": change["change_id"],
                "summary": row["summary"],
                "reason": row["reason"],
                "followup": None,
            }
            for change in deviations["changes"]
            for row in change["deviations"]
            if row["resolution"] == "deferred"
        ),
        *(
            {
                "id": row["id"],
                "change_id": change["change_id"],
                "summary": row["summary"],
                "reason": row["reason"],
                "followup": row["followup"],
            }
            for change in observations["changes"]
            for row in change["observations"]
            if row["status"] in {"pending", "deferred"}
        ),
    ]


@immutable_git_reads()
def validate_workspace(
    repository: Path,
    kind: str,
    *,
    configure: ValidationConfiguration,
    adapter_factory: AdapterFactory,
    receipt_root: Callable[[Path], Path],
    receipt_directory: Callable[[Path], Path],
    proposal_paths: Callable[[Path], tuple[str, ...]],
    check_numbering_base: Callable[[Path, str | None, str], None],
    execute: Callable[..., EvidenceReceipt] = execute_gate,
    execution_root: Path | None = None,
    delivery_authorization: dict[str, str] | None = None,
    prepare: Callable[[], PreparationResult | None] | None = None,
) -> dict[str, object]:
    """Validate one workspace; ``prepare`` runs only when a selected shard will execute.

    ``batch-ready`` is ready in a batch: final's review, source checks and publication
    binding for the exact batch tip, with the member gate selected by the impact of
    the batch's change since its recorded base instead of the complete final gate.
    """
    batch_kind = kind in BATCH_KINDS
    if batch_kind:
        require_batch_engine(repository)
    elif delivery_authorization is not None:
        raise AdmissionError("delivery authorization belongs to final only")
    execution = repository.resolve() if execution_root is None else execution_root.resolve()
    require_clean(repository)
    source = git_output(repository, "rev-parse", "HEAD")
    if execution_root is not None and git_output(execution, "rev-parse", "HEAD") != source:
        raise AdmissionError("qualification worktree is not the member commit")
    manifest = load_manifest(execution / "signetum.toml")
    base = None if batch_kind else recorded_base(repository)
    if base is not None and source == git_output(repository, "rev-parse", base):
        raise AdmissionError("source has no commits beyond the approved base")
    carried: tuple[str, ...] = ()
    listed: dict[str, list[str]] = {}
    if base is not None:
        carried = qualify_member(repository, manifest, base, source)
    evidence_base = recorded_base(repository) if batch_kind else None
    scope = None
    member_recoveries = []
    review_started = perf_counter()
    if batch_kind:
        if evidence_base is None:
            raise AdmissionError("final has no recorded batch base")
        require_source_admission(repository, manifest, evidence_base, source)
        proposals = proposal_paths(repository)
        if proposals:
            raise AdmissionError(f"final refuses proposal decisions: {', '.join(proposals)}")
        check_numbering_base(repository, evidence_base, source)
        scope = delivery_scope(repository, manifest, evidence_base, source)
        rewritten = changed_commitments(repository, manifest, evidence_base, source, scope)
        if rewritten:
            raise AdmissionError(f"batch rewrites delivered commitments: {', '.join(rewritten)}")
        change_ids = scope.first_delivered
        target_moves = numbered_targets(
            repository, evidence_base, source, manifest.repository.decisions
        )

        member_recoveries = member_recovery_review(
            repository, evidence_base, source, receipt_root(repository)
        )
        try:
            review_inputs = execution_review_inputs(
                repository, manifest, evidence_base, source, receipt_root(repository)
            )
            reconciliation = reconciliation_summary(
                repository,
                tuple(review_inputs["changes"]),
                target_moves=target_moves,
                member_tips=review_inputs["member_tips"],
            )
            source_reconciliation = source_reconciliation_summary(
                repository, tuple(review_inputs["source_journals"]["changes"]), commit=source
            )
            approvals = [
                approval_view(repository, change_id, root=changes_root(manifest))
                for change_id in change_ids
            ]
            publication_inputs = review_local_inputs(
                repository,
                review_inputs,
                receipt_root(repository),
                base=evidence_base,
                tip=source,
            )
        except (DeviationError, DevelopmentReviewError) as error:
            raise AdmissionError(f"execution reconciliation failed: {error}") from error
        listed = require_checked_commits(repository, manifest, evidence_base, source)
    else:
        reconciliation = None
        try:
            approvals = [
                _carried_approval(approval_view(repository, change_id, root=changes_root(manifest)))
                for change_id in carried
            ]
        except DeviationError as error:
            raise AdmissionError(f"carried approval is unavailable: {error}") from error
    manifest = load_manifest(execution / "signetum.toml")
    gate = "final" if kind == "final" else "member"
    declared_manifest = manifest
    selected = None
    member_shards: tuple[str, ...] | None = None
    if base is not None:
        resolved = select_repository(
            repository,
            manifest,
            member_contribution_paths(repository, base, source),
            base=base,
            source=source,
        )
        manifest, selected = resolved.manifest, resolved.selection
        member_shards, deferred = select_member_shards(manifest, selected)
        selected = with_deferred_world(selected, deferred)
    elif kind == "batch-ready":
        if evidence_base is None:
            raise AdmissionError("batch ready has no recorded batch base")
        resolved = select_repository(
            repository,
            manifest,
            combined_paths(repository, evidence_base, source),
            base=evidence_base,
            source=source,
        )
        manifest, selected = resolved.manifest, resolved.selection
        member_shards, deferred = select_member_shards(manifest, selected)
        selected = with_deferred_world(selected, deferred)
    graph, initial_inputs = configure(manifest, member_shards=member_shards)
    try:
        waivers = load_waivers(execution)
    except WaiverError as error:
        raise AdmissionError(f"waiver authority is invalid: {error}") from error
    inputs = ValidationInputs(
        initial_inputs.configuration_path,
        initial_inputs.profiles,
        initial_inputs.lockfiles,
        initial_inputs.tools,
        base=git_output(repository, "rev-parse", base) if base else evidence_base,
        selection=selected,
        schema_digest=manifest.signetum.evidence_schema_digest,
        waivers=waivers,
    )
    # Batch ready runs the member gate over the batch's change since its recorded base,
    # so its commands receive the same range values a member gate does.
    range_base = evidence_base if kind == "batch-ready" else base
    adapter = adapter_factory(execution, member_base=range_base)

    def inheritance() -> InheritedEvidence | None:
        if kind != "member" or not any(shard.inherit for shard in graph.shards):
            return None
        return find_test_inheritance(
            repository,
            manifest.impact.rules,
            graph,
            inputs,
            adapter,
            receipt_directory(repository),
            selector=(
                lambda paths, ancestor, tip: (
                    select_repository(
                        repository, declared_manifest, paths, base=ancestor, source=tip
                    ).selection
                )
            )
            if declared_manifest.impact.provider is not None
            else None,
            records_root=changes_root(manifest),
        )

    preparation: dict[str, object] = {"status": "not-needed", "executed": []}
    if prepare is None:
        inherited = inheritance()
    else:
        idle, inherited = _idle_without_preparation(graph, gate, inheritance)
        if not idle:
            prepared = prepare()
            preparation = (
                {
                    "status": "prepared",
                    "executed": list(prepared["executed"]),
                    **(
                        {"prepared_environment": prepared["prepared_environment"]}
                        if "prepared_environment" in prepared
                        else {}
                    ),
                }
                if prepared is not None
                else {"status": "undeclared", "executed": []}
            )
            inherited = inheritance()
    branch = branch_name(repository)
    gate_base = git_output(repository, "rev-parse", base) if base else evidence_base
    if gate_base is None:
        raise AdmissionError("validation has no recorded workspace base")
    validation_started = perf_counter()
    try:
        receipt = execute(
            graph,
            gate,
            inputs,
            adapter,
            inherited=inherited,
        )
    except ValidationExecutionError as error:
        remember_failure(repository, branch, gate=gate, base=gate_base, tip=source, error=error)
        raise
    validated_at = perf_counter()
    try:
        require_clean(execution)
    except AdmissionError as error:
        raise ValidationExecutionError(str(error)) from error
    if batch_kind:
        if evidence_base is None:
            raise AdmissionError("final has no recorded batch base")
        if (
            git_output(repository, "rev-parse", "HEAD") != source
            or review_local_inputs(
                repository,
                review_inputs,
                receipt_root(repository),
                base=evidence_base,
                tip=source,
            )
            != publication_inputs
        ):
            raise AdmissionError("delivery review inputs changed during validation; rerun final")
    receipt_path = ReceiptStore(receipt_root(repository)).write(gate, receipt)
    payload = {
        "schema_version": 2,
        "kind": kind,
        "source": source,
        "base": git_output(repository, "rev-parse", base) if base else evidence_base,
        "validated_at": datetime.now(UTC).isoformat(),
        "valid": True,
        "evidence": json.loads(receipt.to_json()),
    }
    if kind == "member":
        payload["approvals"] = approvals
    if reconciliation is not None and approvals is not None and scope is not None:
        if delivery_authorization is not None:
            payload["delivery_authorization"] = delivery_authorization
        payload["delivery_review"] = {
            "unfinished_work": _unfinished_work(reconciliation, source_reconciliation),
            "inputs": review_inputs,
            "recovered_flake_defects": member_recoveries
            + recovery_projection(receipt, receipt_path, member=None),
            "approvals": [
                {**item, **review_inputs["authorization_history"].get(str(item["change_id"]), {})}
                for item in approvals
            ],
            "reconciliation": reconciliation,
            "source_reconciliation": source_reconciliation,
            "previously_delivered": [
                {"change_id": item.change_id, "paths": list(item.paths)}
                for item in scope.previously_delivered
            ],
        }
        if evidence_base is None:
            raise AdmissionError("final has no recorded publication base")
        if review_inputs["member_chain"]:
            members, plans = members_and_plans(repository, evidence_base, source)
            payload["publication_binding"] = bind_publication(
                repository,
                source=source,
                base=evidence_base,
                review=payload["delivery_review"],
                evidence=payload["evidence"],
                local_inputs=publication_inputs,
                members=members,
                plans=plans,
                authorization=delivery_authorization,
            ).document()
        else:
            payload["publication_unavailable"] = "batch contains no admitted member provenance"
        payload["phase_seconds"] = {
            "review_and_preconditions": validation_started - review_started,
            "validation": validated_at - validation_started,
            "binding": perf_counter() - validated_at,
        }
    lifecycle_receipt = receipt_path.with_name(
        receipt_path.name.replace(f"{gate}-", f"{LIFECYCLE_PREFIX.get(kind, gate)}-lifecycle-")
    )
    lifecycle_receipt.write_text(
        json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    forget_failures(repository, branch)
    return {
        **payload,
        **({"preparation": preparation} if prepare is not None else {}),
        "status": "final" if kind == "final" else "ready",
        "receipt": str(lifecycle_receipt),
        **listed,
    }


def _idle_without_preparation(
    graph: ValidationGraph,
    gate: str,
    inheritance: Callable[[], InheritedEvidence | None],
) -> tuple[bool, InheritedEvidence | None]:
    """Whether the gate executes no shard, proven before any preparation.

    Only a gate whose every shard may inherit is tried: any other shard executes
    regardless. A tool identity unobservable before preparation is not a verdict;
    the caller then prepares and resolves inheritance again in the prepared checkout.
    """
    order = graph.execution_order(gate)
    declared = {shard.name: shard for shard in graph.shards}
    if not all(declared[name].inherit for name in order):
        return False, None
    try:
        inherited = inheritance()
    except ValidationInfrastructureError:
        return False, None
    covered = inherited.shards if inherited is not None else frozenset()
    return set(order) <= covered, inherited
