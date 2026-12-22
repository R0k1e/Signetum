"""Read workflow authorities without checks, network access or another status store.

Open workspaces are listed with the outcome each proves against the last fetched
delivery branch; cleanup proves it again against a fresh fetch before removal.
"""

import json
from pathlib import Path
from typing import Any

from signetum import runtime_identity
from signetum.change.scope import (
    APPROVAL_ORDER_REMEDY,
    ChangeError,
    approval_order,
    records_only_ancestors,
)
from signetum.change_record import parse_change_record
from signetum.commit_check import commit_check_status
from signetum.development_log import DevelopmentSnapshot
from signetum.engine_pin import engine_status
from signetum.evidence.receipts import ArtifactIdentity, EvidenceReceipt, ReceiptError
from signetum.gate_records import failed_tip, pending_admissions
from signetum.git import GitError, git_output, repository_path
from signetum.manifest import ManifestError, load_manifest
from signetum.operations import AdmissionError
from signetum.policy import delivery_policy, required_delivery_level
from signetum.provenance import members_and_plans
from signetum.publication_binding import final_engine
from signetum.serialization import contract_mapping
from signetum.source_authority import authority_roots, source_path
from signetum.stacking import admission_order, parent_moved
from signetum.stalled_workspaces import (
    DEFAULT_IDLE_MINUTES,
    DEFAULT_UNCOMMITTED_MINUTES,
    stalled_workspaces,
)
from signetum.workspace_operations import workspace_endings
from signetum.workspaces import current_branch, read_change_owner, read_record, record_path


def _manifest_cause(repository: Path) -> str | None:
    """Why this engine cannot load the manifest; status reads only its locations."""
    path = repository / "signetum.toml"
    if not path.exists():
        return None
    try:
        load_manifest(path)
    except ManifestError as error:
        return str(error)
    return None


def _batch_status(repository: Path, base: str, source: str, ready_current: bool) -> dict[str, Any]:
    """Admitted members, which lack their own ready, batch ready currency and target level."""
    members: list[dict[str, object]] = []
    if git_output(repository, "rev-list", "--first-parent", "--merges", f"{base}..{source}"):
        try:
            admitted, _ = members_and_plans(repository, base, source)
        except (AdmissionError, ManifestError, GitError):
            admitted = []
        members = [
            {
                "branch": item["branch"],
                "original": item["original"],
                "own_ready": bool(item["ready_evidence"]),
            }
            for item in admitted
        ]
    try:
        target = delivery_policy(repository).branch
        requires = required_delivery_level(repository, base, source, target)
    except (ManifestError, GitError):
        target, requires = None, "final"
    return {
        "members": members,
        "admitted_without_ready": [item["branch"] for item in members if not item["own_ready"]],
        "ready": {"current": ready_current, "source": source},
        "delivery": {"target": target, "requires": requires},
    }


def workflow_status(
    repository: Path,
    snapshot: DevelopmentSnapshot,
    *,
    source: str,
    verbose: bool = False,
    uncommitted_after: float = DEFAULT_UNCOMMITTED_MINUTES,
    idle_after: float = DEFAULT_IDLE_MINUTES,
) -> dict[str, object]:
    repository = repository.resolve()
    if git_output(repository, "rev-parse", "HEAD") != source:
        raise ValueError("source changed while reading status")
    branch = current_branch(repository)
    common = repository_path(repository, "rev-parse", "--git-common-dir")
    root = common / "signetum"
    registered = record_path(root, branch).exists() if branch else False
    workspace = read_record(root, branch) if registered else None
    dirty = bool(git_output(repository, "status", "--porcelain"))
    merging = repository_path(repository, "rev-parse", "--git-path", "MERGE_HEAD").exists()
    change_root, _ = authority_roots(repository)
    manifest_cause = _manifest_cause(repository)
    changes = []
    for path in sorted((repository / change_root).glob("*/change.toml")):
        record = parse_change_record(
            source_path(repository, path.relative_to(repository).as_posix()).read_text()
        )
        owner = read_change_owner(root, record.id)
        member_match = (
            workspace is not None
            and workspace.kind == "member"
            and record.contract.approved_base == workspace.base
            and (owner is None or owner.member == branch)
        )
        batch_match = (
            workspace is not None
            and workspace.kind == "batch"
            and owner is not None
            and owner.member in workspace.members
        )
        if member_match or batch_match:
            changes.append(
                {"id": record.id, "approved": record.approval is not None, "status": record.status}
            )
    relevant = {c["id"] for c in changes}
    scoped = tuple(o for o in snapshot.observations if workspace is None or o.change_id in relevant)
    # Resolved history is retrieved with --verbose or change history; the default stays small.
    observations = [contract_mapping(o) for o in scoped if verbose or o.status != "resolved"]
    counts: dict[str, int] = {}
    for item in scoped:
        counts[item.status] = counts.get(item.status, 0) + 1
    pending = [o.observation.id for o in scoped if o.status == "pending"]
    waiting = (
        [str(item) for item in pending_admissions(repository, branch)]
        if workspace is not None and workspace.kind == "batch" and branch
        else []
    )
    receipts = []
    has_final = False
    has_batch_ready = False
    current_engine = None
    # Evidence of an ancestor stands while only change records changed since.
    evidenced = {source}
    if workspace is not None and workspace.kind == "member":
        evidenced.update(records_only_ancestors(repository, change_root, workspace.base, source))
    for path in sorted((root / "validation").glob("*-lifecycle-*.json")):
        try:
            payload = json.loads(path.read_text())
            receipt = EvidenceReceipt.from_json(json.dumps(payload["evidence"]))
            if not receipt.valid or receipt.identity.commit not in evidenced:
                continue
            artifacts = (receipt.identity.configuration, *receipt.identity.lockfiles)
            if any(
                ArtifactIdentity.from_bytes(a.path, source_path(repository, a.path).read_bytes())
                != a
                for a in artifacts
            ):
                continue
            batch_ready = payload.get("kind") == "batch-ready"
            if "final" in receipt.execution.gates or batch_ready:
                if current_engine is None:
                    current_engine = runtime_identity.identity()
                if final_engine(payload) != current_engine:
                    continue
                has_final = has_final or not batch_ready
                has_batch_ready = has_batch_ready or batch_ready
            receipts.append(
                {
                    "path": str(path),
                    **({"kind": "batch-ready"} if batch_ready else {}),
                    "gates": list(receipt.execution.gates),
                    "source_current": not dirty,
                    "validated_at": payload.get("validated_at"),
                }
            )
        except (OSError, ValueError, KeyError, TypeError, ReceiptError):
            continue
    batch = (
        _batch_status(repository, workspace.base, source, has_batch_ready)
        if workspace is not None and workspace.kind == "batch" and not merging
        else None
    )
    order = None
    approved = tuple(str(c["id"]) for c in changes if c["approved"] and c["status"] == "active")
    if (
        workspace is not None
        and workspace.kind == "member"
        and approved
        and len(approved) == len(changes)
        and not dirty
        and not merging
    ):
        try:
            order = approval_order(
                repository,
                load_manifest(repository / "signetum.toml"),
                workspace.base,
                source,
                approved,
            )
        except (ChangeError, ManifestError):
            order = None
    if merging and waiting:
        next_action = (
            f"Resolve and stage conflicts, then run batch-continue --batch {repository}; "
            "it then admits the pending members in order."
        )
    elif merging:
        next_action = (
            "Resolve and stage conflicts; use batch-continue --batch <batch> for a batch, "
            "or finish the declared member recovery."
        )
    elif workspace is None:
        next_action = "Open a registered member workspace from an exact approved base."
    elif dirty:
        next_action = "Review local changes and commit approved work before readiness."
    elif manifest_cause is not None and workspace.kind == "batch":
        next_action = (
            "This engine cannot load the batch's signetum.toml. Admit the member that migrates "
            "it; admission reads only its locations and the batch gate validates the merged "
            "manifest."
        )
    elif manifest_cause is not None:
        next_action = (
            "This engine cannot load signetum.toml. Migrate it in this member, commit and run "
            "ready; a member that keeps it cannot be readied or admitted."
        )
    elif workspace.kind == "batch":
        if has_final or (
            has_batch_ready and batch is not None and batch["delivery"]["requires"] == "ready"
        ):
            next_action = "Inspect the generated review and explicitly authorize delivery."
        elif failed_tip(repository, branch, "final") == source:
            next_action = (
                "Final failed. Fix a defect owned by one member in that member, run ready and "
                "admit its new tip; fix a defect that appears only in the combination here in the "
                "batch; final lists it under combination repairs. For a legacy batch, "
                "commit its batch-owned approval before the fix. Then rerun final."
            )
        elif has_batch_ready:
            next_action = (
                "Batch ready is current, but the delivery target requires final; "
                "run final on this frozen batch."
            )
        else:
            next_action = (
                "Run final on this frozen batch, or ready in this batch where the delivery "
                "target accepts batch ready."
            )
    elif receipts:
        next_action = (
            "Name this member for batch admission; admission rechecks current tools and selection."
        )
    elif not changes:
        next_action = "Create one change record and obtain its exact approval."
    elif any(not c["approved"] for c in changes):
        next_action = (
            "Show the change approval view; record actual owner confirmation before implementation."
        )
    elif order is not None and not order.satisfied:
        next_action = APPROVAL_ORDER_REMEDY
    else:
        next_action = "Run ready on the committed tip; fix, commit and rerun it until it passes."
    if workspace is not None and workspace.parent and not merging and not dirty:
        # A stacked member's chain lives in its record; status only derives the next step.
        if parent_moved(repository, workspace, source):
            next_action = (
                f"Parent {workspace.parent} advanced; run maintenance workspace-sync, then ready."
            )
        elif receipts:
            order = " -> ".join(admission_order(repository, workspace.branch))
            next_action += f" Admit the chain in order {order}."
    check = commit_check_status(repository) if workspace is not None else None
    engine = (
        engine_status(repository) if workspace is not None and workspace.kind == "batch" else None
    )
    if engine is not None and "expected" in engine:
        next_action = str(engine["expected"])
    workspaces = workspace_endings(repository)
    stalled = (
        stalled_workspaces(
            repository,
            delivery_policy(repository).branch,
            uncommitted_after=uncommitted_after,
            idle_after=idle_after,
        )
        if (repository / "signetum.toml").is_file()
        else []
    )
    if git_output(repository, "rev-parse", "HEAD") != source:
        raise ValueError("source changed while reading status")
    return {
        **({"commit_check": check} if check is not None else {}),
        **({"warnings": [check]} if check is not None and check["status"] == "inactive" else {}),
        **({"engine": engine} if engine is not None else {}),
        "source": source,
        "branch": branch,
        "dirty": dirty,
        "merge_open": merging,
        "workspace": contract_mapping(workspace) if workspace else None,
        "changes": changes,
        "observations": observations,
        "observation_counts": dict(sorted(counts.items())),
        "pending": pending,
        **({"pending_admissions": waiting} if waiting else {}),
        **({"batch": batch} if batch is not None else {}),
        "receipts": receipts,
        "workspaces": workspaces,
        **({"stalled_workspaces": stalled} if stalled else {}),
        **({"manifest": {"loadable": False, "cause": manifest_cause}} if manifest_cause else {}),
        "qualification": (
            "Recorded evidence only; tools, selection and admission are not re-executed by status."
        ),
        "next": next_action,
    }
