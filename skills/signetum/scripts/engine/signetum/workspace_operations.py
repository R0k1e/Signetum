"""Supported workspace preparation, synchronization and residue removal."""

from __future__ import annotations

import fcntl
import json
import shlex
import shutil
import sys
import uuid
from collections import Counter
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from re import fullmatch
from time import perf_counter
from typing import Literal
from urllib.parse import unquote

from signetum import worktrunk as wt
from signetum.commit_check import activate_commit_check, install_commit_check
from signetum.git import git_output, immutable_git_reads, repository_path, run_git
from signetum.manifest import UnsupportedManifestError, load_manifest, parse_manifest
from signetum.operation_cli import error_category
from signetum.operation_records import (
    MergeOutcome,
    OperationIntent,
    delivered_workspaces,
    freeze_message,
    merge_operation,
    require_project_commit_message,
    retire_pending_operations,
)
from signetum.operations import AdmissionError, CleanupError, InfrastructureError, MergeConflict
from signetum.policy import delivery_policy
from signetum.preparation import PreparationResult, prepare_workspace
from signetum.provenance import attested_base, members_and_plans
from signetum.stacking import branch_tip, held_parent_tip, is_ancestor, stacked_parent
from signetum.synchronization import recognize_sync
from signetum.validation.prepared import PreparedEnvironments
from signetum.validation.process_observation import working_directories
from signetum.validation.repository import RepositoryValidationAdapter, configured_validation
from signetum.workspace_data import (
    dirty,
    local_data,
    move_local_data,
    reproducible_paths,
    saved_data,
)
from signetum.workspaces import (
    BatchAuthorization,
    BatchEngine,
    Checkout,
    DetachedCheckout,
    WorkspaceError,
    WorkspaceRecord,
    batch_held,
    branch_checkouts,
    branch_name,
    checkout_inventory,
    detached_checkouts,
    exclude_workspaces,
    exclusive_batch,
    read_record,
    record_path,
    require_clean,
    require_no_merge,
    retire_record,
    state_root,
    workspace_destination,
    write_local_json,
    write_record,
)


def worktree_prepare(
    repository: Path, *, allow_merge: bool = False, temporary: str | None = None
) -> PreparationResult:
    """Prepare a worktree; ``temporary`` names the operation that removes it afterwards."""
    result = prepare_workspace(
        repository,
        lambda: configured_validation(load_manifest(repository / "signetum.toml"))[0],
        wt.run_tool,
        allow_merge=allow_merge,
        temporary=temporary,
        resolve_prepared=lambda: PreparedEnvironments.declared(
            repository,
            load_manifest(repository / "signetum.toml"),
            RepositoryValidationAdapter(repository).identify_tool,
        ),
    )
    install_commit_check(repository)
    return result


@immutable_git_reads()
def open_workspace(
    repository: Path,
    branch: str,
    base: str,
    *,
    kind: Literal["member", "batch"] = "member",
    members: tuple[str, ...] = (),
    authorization: BatchAuthorization | None = None,
    engine: BatchEngine | None = None,
) -> dict[str, object]:
    root = Path(git_output(repository, "rev-parse", "--show-toplevel"))
    source = git_output(root, "rev-parse", "--verify", f"{base}^{{commit}}")
    unsupported: str | None = None
    destination = workspace_destination(root, branch)
    if branch == delivery_policy(root).branch:
        raise AdmissionError("workspace-open cannot adopt the delivery worktree")
    activate_commit_check(root)
    # A member opened on another member's branch is stacked on that member's tip.
    parent = stacked_parent(root, base, delivery_policy(root).branch) if kind == "member" else None
    registered = tuple(item for item in wt.worktrees(root) if item.branch == branch)
    resumed = bool(registered)
    if registered:
        if len(registered) != 1:
            raise AdmissionError(f"workspace branch is registered more than once: {branch}")
        workspace = registered[0]
        if workspace.path.resolve() != destination:
            raise AdmissionError("registered workspace is outside its managed destination")
        if kind == "member" and branch == delivery_policy(workspace.path).branch:
            raise AdmissionError("workspace-open cannot adopt a delivery worktree")
        record_location = record_path(state_root(root), branch)
        if not record_location.exists() and workspace.head == source:
            write_record(
                state_root(root),
                WorkspaceRecord(
                    schema_version=2 if authorization is not None or engine is not None else 1,
                    branch=branch,
                    base=source,
                    kind=kind,
                    members=members,
                    parent=parent,
                    authorization=authorization,
                    engine=engine,
                ),
            )
        record = read_record(state_root(root), branch)
        if parent is not None and record.parent == parent:
            # The parent may have advanced since; the recorded base stays.
            source = record.base
        if authorization is not None and (
            record.authorization is None
            or record.authorization.actor != authorization.actor
            or record.authorization.source != authorization.source
            or record.authorization.members != authorization.members
        ):
            raise AdmissionError("existing batch has different recorded authorization")
        if (
            engine is not None
            and record.engine is not None
            and record.engine.source != engine.source
        ):
            raise AdmissionError(
                f"existing batch requires engine source {record.engine.source}",
            )
        if record.base != source or record.kind != kind or record.parent != parent:
            raise AdmissionError(
                "existing workspace has a different recorded base or role",
                expected=(
                    f"run maintenance workspace-sync in {workspace.path} to take the delivery tip"
                    if kind == "batch" == record.kind
                    else "correct the precondition and retry"
                ),
            )
    else:
        if destination.exists():
            raise AdmissionError("workspace destination already exists")
        exclude_workspaces(root)
        if kind == "member":
            try:
                manifest = parse_manifest(git_output(root, "show", f"{source}:signetum.toml"))
            except UnsupportedManifestError as error:
                # The member that migrates an older delivered manifest must be openable.
                unsupported = str(error)
            else:
                graph, _ = configured_validation(manifest)
                graph.gate("prepare")
        wt.worktrunk(
            root,
            (
                "--config-set",
                "worktree-path=" + json.dumps(str(destination)),
                "switch",
                "--create",
                branch,
                "--base",
                source,
                "--no-hooks",
                "--no-cd",
                "--format=json",
            ),
            json_output=True,
        )
        workspace = wt.registered_workspace(root, branch)
        if workspace.path.resolve() != destination:
            raise AdmissionError("Worktrunk created a workspace outside its managed destination")
        if workspace.head != source:
            raise AdmissionError("Worktrunk workspace does not match the exact approved base")
        write_record(
            state_root(root),
            WorkspaceRecord(
                schema_version=2 if authorization is not None or engine is not None else 1,
                branch=branch,
                base=source,
                kind=kind,
                members=members,
                parent=parent,
                authorization=authorization,
                engine=engine,
            ),
        )
    if state_root(workspace.path) != state_root(root):
        raise AdmissionError("workspace belongs to a different Git common directory")
    if kind == "batch":
        # Admission prepares the actual merged source once, including protocol upgrades.
        preparation = PreparationResult(
            status="pending_admission", worktree=str(workspace.path), executed=[]
        )
    else:
        if unsupported is None:
            try:
                load_manifest(workspace.path / "signetum.toml")
            except UnsupportedManifestError as error:
                unsupported = str(error)
    unloadable: dict[str, object] = {}
    if unsupported is not None:
        preparation = PreparationResult(
            status="unavailable", worktree=str(workspace.path), executed=[]
        )
        unloadable = {
            "manifest": {"loadable": False, "cause": unsupported},
            "next": (
                "This engine cannot load the base's signetum.toml. Migrate it in this member and "
                "commit, then run maintenance worktree-prepare and ready; ready, admission and "
                "final need the format this engine reads."
            ),
        }
    elif kind != "batch":
        try:
            preparation = worktree_prepare(workspace.path)
        except InfrastructureError as error:
            retry = ["workspace-open", branch, parent or source]
            raise InfrastructureError(str(error), expected=shlex.join(retry)) from error
    return {
        "status": "opened",
        "base": source,
        **({"parent": parent} if parent is not None else {}),
        "branch": branch,
        "worktree": str(workspace.path),
        "source": git_output(workspace.path, "rev-parse", "HEAD"),
        "resumed": resumed,
        "preparation": preparation,
        "commit_check": install_commit_check(workspace.path),
        **unloadable,
    }


def workspace_open(repository: Path, branch: str, base: str) -> dict[str, object]:
    return open_workspace(repository, branch, base)


def fresh_delivery(repository: Path) -> tuple[str, str]:
    branch = delivery_policy(repository).branch
    git_output(repository, "fetch", "--no-tags", "origin", f"refs/heads/{branch}")
    return branch, git_output(repository, "rev-parse", "FETCH_HEAD")


CONFLICT_RECOVERY = (
    "resolve the paths and commit the recorded message with git commit --no-edit; "
    "the commit check refuses a different message"
)


def _sync_source(
    repository: Path,
    base: str,
    source: str,
    kind: str,
    message: str,
    *,
    contained_status: str,
) -> dict[str, object]:
    branch = branch_name(repository)
    before = git_output(repository, "rev-parse", "HEAD")
    outcome = merge_operation(
        repository,
        OperationIntent(
            kind="member-sync",
            branch=branch,
            before=before,
            source=source,
            base=base,
            message=message,
            attested_base=base,
            parents=(before, source),
            sync_kind=kind,
        ),
        recovery=CONFLICT_RECOVERY,
    )
    return _sync_outcome(repository, base, source, before, outcome, contained_status)


def _sync_outcome(
    repository: Path,
    base: str,
    source: str,
    before: str,
    outcome: MergeOutcome,
    contained_status: str,
) -> dict[str, object]:
    if outcome.status == "contained" or (
        contained_status == "unchanged" and outcome.status == "completed"
    ):
        if merge := recognize_sync(repository, base, source):
            return {"status": "recognized", "source": source, "merge": merge, "tip": outcome.commit}
        return {
            "status": contained_status,
            "source": source,
            "before": before,
            "tip": outcome.commit,
        }
    return {
        "status": "synchronized",
        "source": source,
        "before": before,
        "tip": outcome.commit,
    }


@immutable_git_reads()
def workspace_sync(
    repository: Path, batch: Path | None = None, *, message: str
) -> dict[str, object]:
    message = freeze_message(message)
    require_project_commit_message(repository, message)
    resuming = run_git(repository, "rev-parse", "--verify", "MERGE_HEAD").returncode == 0
    if resuming and git_output(repository, "diff", "--name-only", "--diff-filter=U"):
        raise MergeConflict(
            "member has an open merge",
            expected=CONFLICT_RECOVERY,
        )
    if not resuming:
        # A clean open merge is one the project's commit-msg hook refused; the recorded
        # operation takes a corrected message and commits it.
        if _has_git_operation(repository):
            raise AdmissionError("cannot synchronize during another Git operation")
        require_clean(repository)
    record = read_record(state_root(repository), branch_name(repository))
    policy = delivery_policy(repository)
    if record.kind != "member" or record.branch == policy.branch:
        raise AdmissionError("workspace-sync requires an implementation member")
    if batch is None:
        _branch, source = fresh_delivery(repository)
        # A stacked member's upstream is its parent until the parent is delivered.
        parent = branch_tip(repository, record.parent) if record.parent else None
        if parent is not None and not is_ancestor(repository, parent, source):
            return _sync_parent(repository, record, parent, message)
        return _sync_source(
            repository, record.base, source, "delivery", message, contained_status="synchronized"
        )
    if state_root(repository) != state_root(batch):
        raise AdmissionError("batch synchronization requires the same repository")
    with exclusive_batch(batch):
        require_no_merge(batch)
        require_clean(batch)
        batch_record = read_record(state_root(batch), branch_name(batch))
        source = git_output(batch, "rev-parse", "HEAD")
        if batch_record.kind != "batch" or attested_base(batch, source) != batch_record.base:
            raise AdmissionError("synchronization source has no verified batch provenance")
        members_and_plans(batch, batch_record.base, source)
        return _sync_source(
            repository, record.base, source, "batch", message, contained_status="synchronized"
        )


def _sync_parent(
    repository: Path, record: WorkspaceRecord, source: str, message: str
) -> dict[str, object]:
    """Merge the parent member's current tip; never rebase or rewrite the member."""

    tip = git_output(repository, "rev-parse", "HEAD")
    held = held_parent_tip(repository, record, tip)
    if not is_ancestor(repository, source, tip) and not is_ancestor(repository, held, source):
        raise AdmissionError(
            f"parent {record.parent} tip {source} does not descend from the parent tip {held} "
            "this member holds; a member never takes rewritten history"
        )
    return _sync_source(
        repository, record.base, source, "parent", message, contained_status="unchanged"
    )


def _has_git_operation(repository: Path) -> bool:
    for name in (
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "rebase-merge",
        "rebase-apply",
        "sequencer",
    ):
        if repository_path(repository, "rev-parse", "--git-path", name).exists():
            return True
    return False


def _paths(repository: Path, *arguments: str) -> set[str]:
    output = git_output(repository, "diff", "--name-only", "--no-renames", "-z", *arguments)
    return {path for path in output.split("\0") if path}


def _merge_adds_content(repository: Path, merge: str) -> bool:
    # A dense combined diff omits every hunk that takes one parent's version,
    # so only a resolution or edit of the merge's own remains.
    return bool(git_output(repository, "diff-tree", "--no-commit-id", "--cc", merge))


def content_proof(repository: Path, head: str, delivered: str) -> dict[str, object] | None:
    """Prove with Git alone that a tip's content is already in the delivery branch."""

    ancestor = run_git(repository, "merge-base", "--is-ancestor", head, delivered)
    if ancestor.returncode == 0:
        return {"outcome": "delivered", "delivery": delivered}
    if ancestor.returncode != 1:
        raise AdmissionError(ancestor.stderr.strip() or "cannot establish cleanup ancestry")
    marks = git_output(
        repository,
        "rev-list",
        "--cherry-mark",
        "--right-only",
        "--no-merges",
        f"{delivered}...{head}",
    ).splitlines()
    merges = git_output(repository, "rev-list", "--merges", f"{delivered}..{head}").splitlines()
    # Each line is a mark followed by the commit: "=" names a patch-equivalent commit.
    if all(mark.startswith("=") for mark in marks) and not any(
        _merge_adds_content(repository, merge) for merge in merges
    ):
        commits = sorted(mark[1:].strip() for mark in marks)
        return {"outcome": "contained", "delivery": delivered, "proof": "patch", "commits": commits}
    base = run_git(repository, "merge-base", head, delivered)
    if base.returncode == 0:
        changed = _paths(repository, base.stdout.strip(), head)
        if not changed & _paths(repository, head, delivered):
            paths = sorted(changed)
            return {"outcome": "contained", "delivery": delivered, "proof": "tree", "paths": paths}
    return None


def _runtime_reason(workspace: wt.WorkspaceIdentity) -> str | None:
    return _runtime_path_reason(workspace.path)


def _runtime_path_reason(checkout: Path) -> str | None:
    path = checkout.resolve()
    runtime_paths = (Path.cwd(), Path(__file__), Path(sys.executable), Path(sys.prefix))
    if any(location.absolute().is_relative_to(path) for location in runtime_paths):
        return "active_runtime"
    return None


def _state_reason(workspace: wt.WorkspaceIdentity, expected_tip: str | None) -> str | None:
    if _has_git_operation(workspace.path):
        return "git_operation"
    head = git_output(workspace.path, "rev-parse", "HEAD")
    if head != workspace.head or (expected_tip is not None and head != expected_tip):
        return "advanced"
    return None


def _only_open_merge(path: Path) -> bool:
    """A merge is open and no other Git operation is."""

    if run_git(path, "rev-parse", "--verify", "--quiet", "MERGE_HEAD").returncode:
        return False
    others = ("CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")
    return not any(
        repository_path(path, "rev-parse", "--git-path", name).exists() for name in others
    )


def _clean_reason(workspace: wt.WorkspaceIdentity, discard: bool) -> str | None:
    if discard:
        staged = run_git(workspace.path, "diff", "--cached", "--quiet")
        if staged.returncode == 1:
            return "staged"
        if staged.returncode:
            raise AdmissionError(staged.stderr.strip() or "cannot establish index identity")
    elif dirty(workspace.path):
        return "dirty"
    return None


def _record(repository: Path, branch: str) -> WorkspaceRecord | None:
    try:
        return read_record(state_root(repository), branch)
    except WorkspaceError:
        return None


def workspace_ending(
    repository: Path,
    workspace: wt.WorkspaceIdentity,
    delivered_tip: str,
    *,
    expected_tip: str | None = None,
    discard: bool = False,
    require_record: bool = False,
) -> dict[str, object]:
    """The outcome a workspace proves now, or the reason it must stay."""

    reason = _state_reason(workspace, expected_tip)
    if reason:
        return {"reason": reason}
    record = _record(repository, workspace.branch)
    if record is None and require_record:
        return {"reason": "unregistered"}
    if record is not None and workspace.head == record.base:
        return {"reason": "fresh_workspace"}
    proof = content_proof(repository, workspace.head, delivered_tip)
    if proof is None:
        return {"reason": "not_contained"}
    reason = _clean_reason(workspace, discard)
    return {"reason": reason} if reason else proof


def remove_workspace(
    repository: Path,
    workspace: wt.WorkspaceIdentity,
    ending: dict[str, object],
    *,
    discard: bool = False,
) -> dict[str, object]:
    registry = state_root(repository)
    result = wt.worktrunk(
        repository,
        (
            "remove",
            "--foreground",
            "--no-hooks",
            "--force-delete",
            *(("--force",) if discard else ()),
            str(workspace.path),
            "--format=json",
        ),
        json_output=True,
    )
    wt.require_removed_workspace(result, workspace)
    ending = _with_retired_operations(
        ending, retire_pending_operations(repository, workspace.branch)
    )
    retired = retire_record(registry, workspace.branch, workspace.head, ending)
    return {
        "branch": workspace.branch,
        "worktree": str(workspace.path),
        "tip": workspace.head,
        **ending,
        "retirement": str(retired),
    }


def _with_retired_operations(
    ending: dict[str, object], retired: list[dict[str, object]]
) -> dict[str, object]:
    """Keep pending operations the removal retired in the retirement record."""

    return {**ending, "retired_operations": retired} if retired else ending


def _branches(repository: Path) -> dict[str, str]:
    return {
        ref.removeprefix("refs/heads/"): tip
        for line in git_output(
            repository, "for-each-ref", "--format=%(refname)%09%(objectname)", "refs/heads"
        ).splitlines()
        for ref, _, tip in [line.partition("\t")]
    }


_DECLARATION_HINT = (
    "Declare rebuildable ignored paths in signetum.toml under repository.reproducible "
    "using Git ignore patterns."
)


def _pending(root: Path, branch: str) -> Path:
    return root / "cleanup" / record_path(root, branch).name


def _remove_delivered(
    repository: Path,
    root: Path,
    branch: str,
    tip: str,
    checkout: Checkout | None,
    published: str,
    *,
    discard: bool,
) -> dict[str, object]:
    """Release the checkout name atomically, then let Git retire its registration.

    The intent survives a stop between any two effects, including branch deletion.
    A missing checkout without this intent is never treated as a partial removal.
    """
    pending = _pending(root, branch)
    intent: dict[str, object]
    if pending.exists():
        intent = json.loads(pending.read_text())
        if not fullmatch(r"[0-9a-f]{32}", str(intent["key"])):
            raise AdmissionError("cleanup intent differs from the current branch")
        path = Path(str(intent["worktree"])) if intent["worktree"] else None
        if checkout and path != checkout.path:
            raise AdmissionError("cleanup intent differs from the current checkout")
    else:
        path = checkout.path if checkout else None
        intent = {"tip": tip, "worktree": str(path) if path else None, "key": uuid.uuid4().hex}
    key = str(intent["key"])
    staging = root / "cleanup" / key
    saved = root / "saved" / key
    if staging.is_symlink() or saved.is_symlink() or saved.parent.is_symlink():
        raise AdmissionError("cleanup storage must be a private directory")
    if path and not path.exists() and checkout and not staging.exists():
        raise AdmissionError(f"missing checkout {path}; inspect git worktree prune --dry-run")
    if intent["tip"] != tip and staging.exists():
        raise AdmissionError("checkout changed during removal of its staged directory")
    patterns = reproducible_paths(repository, tip)
    names = []
    if path and path.exists():
        if not checkout or staging.exists():
            raise AdmissionError("checkout path was reused during cleanup")
        names = local_data(path, patterns)
        if any((saved / name).exists() or (saved / name).is_symlink() for name in names):
            previous = intent.setdefault("previous_saved", [])
            if not isinstance(previous, list):
                raise AdmissionError("invalid earlier saved data locations")
            previous.append(saved_data(saved))
            key = uuid.uuid4().hex
            intent["key"] = key
            staging = root / "cleanup" / key
            saved = root / "saved" / key
    intent["tip"] = tip
    write_local_json(pending, intent)
    if path and path.exists():
        if names:
            saved.mkdir(mode=0o700, parents=True, exist_ok=True)
            move_local_data(path, saved, names)
        if _clean_reason(wt.WorkspaceIdentity(branch, path, tip, False), discard):
            raise AdmissionError("workspace changed during cleanup")
        # Git removes a missing registration without recursively deleting a live
        # directory. A kill during disposal can only leave the private staging tree.
        path.rename(staging)
    if checkout and staging.exists():
        # The original name is gone, but Git still knows the index. A writer
        # may have added ignored data even when the first inventory was empty.
        try:
            late = local_data(staging, patterns)
            if late:
                saved.mkdir(mode=0o700, parents=True, exist_ok=True)
                move_local_data(staging, saved, late)
        except (OSError, ValueError):
            if not checkout.path.exists():
                staging.rename(checkout.path)
            raise
    if checkout:
        result = run_git(repository, "worktree", "remove", "--", str(checkout.path))
        if result.returncode:
            if staging.exists() and not checkout.path.exists():
                staging.rename(checkout.path)
            raise AdmissionError(result.stderr.strip() or "cannot remove Git worktree")
    if staging.exists():
        shutil.rmtree(staging)
    ref = run_git(repository, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if ref.returncode not in (0, 1):
        raise AdmissionError(ref.stderr.strip() or "cannot establish branch identity")
    if ref.returncode == 0:
        current = ref.stdout.strip()
        if current != tip:
            raise AdmissionError("branch advanced during cleanup")
        result = run_git(repository, "branch", "-d", "--", branch)
        if result.returncode:
            return {"reason": "git_refused", "diagnostic": result.stderr.strip()}
    ending: dict[str, object] = {"outcome": "delivered", "delivery": published}
    if intent.get("previous_saved"):
        ending["previous_saved"] = intent["previous_saved"]
    if saved.exists():
        ending["saved"] = saved_data(saved)
    retired = retire_record(root, branch, tip, ending, removal_id=key)
    pending.unlink()
    return {
        "branch": branch,
        "tip": tip,
        **ending,
        "retirement": str(retired),
        **({"worktree": str(path)} if path else {}),
        **({"hint": _DECLARATION_HINT} if not patterns else {}),
    }


def _settle_checkout(
    repository: Path,
    root: Path,
    branch: str,
    tip: str,
    checkout: Checkout | None,
    published: str,
    proved: set[tuple[str, str, str]],
    protected: frozenset[Path],
    occupied: set[Path],
    *,
    discard: bool,
) -> dict[str, object]:
    pending = _pending(root, branch)
    if checkout:
        path = checkout.path
        if checkout.locked:
            return {"reason": "locked"}
        if checkout.primary or path in protected:
            return {"reason": "protected"}
        if path in occupied or _runtime_path_reason(path):
            return {"reason": "active_runtime"}
        if not path.is_dir() and not pending.exists():
            return {"reason": f"missing checkout {path}; inspect git worktree prune --dry-run"}
        if path.is_symlink():
            return {"reason": "checkout is a symbolic link"}
    if batch_held(repository, branch):
        return {"reason": "batch_held"}
    record = None
    if record_path(root, branch).exists():
        record = read_record(root, branch)
    elif checkout and not pending.exists():
        return {"reason": "unregistered"}
    if checkout and checkout.path.is_dir():
        item = wt.WorkspaceIdentity(branch, checkout.path, tip, False)
        if not (item.path / ".git").is_file() or (item.path / ".git").is_symlink():
            return {"reason": "missing or invalid worktree link"}
        if state_root(item.path) != root or branch_name(item.path) != branch:
            return {"reason": "checkout identity changed"}
        reason = _state_reason(item, tip) or _clean_reason(item, discard)
        if reason:
            return {"reason": reason}
        if record and tip == record.base:
            return {"reason": "fresh_workspace"}
    kinds = (record.kind,) if record else ("batch", "member")
    if not any((kind, branch, tip) in proved for kind in kinds):
        proof = content_proof(repository, tip, published)
        return {"reason": "not_delivered" if proof else "not_contained"}
    if record and not is_ancestor(repository, record.base, tip):
        return {"reason": "workspace base is not an ancestor of the delivered tip"}
    for lock in (root.parent / "packed-refs.lock", root.parent / "refs/heads" / f"{branch}.lock"):
        if lock.exists():
            return {"reason": f"Git lock {lock}; remove it only when no Git process is running"}
    return _remove_delivered(repository, root, branch, tip, checkout, published, discard=discard)


@immutable_git_reads()
def cleanup(
    repository: Path,
    *,
    worktree: Path | None = None,
    branch: str | None = None,
    all_delivered: bool = False,
    protected_worktrees: tuple[Path, ...] = (),
    discard: bool = False,
) -> dict[str, object]:
    started = perf_counter()
    if sum((worktree is not None, branch is not None, all_delivered)) != 1:
        raise AdmissionError("select one worktree, branch, or --all-delivered")
    if discard and all_delivered:
        raise AdmissionError("--discard requires one selected worktree or branch")
    root = state_root(repository)
    with (root / "cleanup.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        delivery_branch, published = fresh_delivery(repository)
        proved = delivered_workspaces(repository, delivery_branch, published)
        inventory = checkout_inventory(repository)
        protected = frozenset(path.resolve() for path in protected_worktrees)
        occupied = {parent for path in working_directories() for parent in (path, *path.parents)}
        refs = _branches(repository)
        counts = Counter(item.branch for item in inventory)
        pending = {unquote(path.stem) for path in (root / "cleanup").glob("*.json")}
        candidates: list[tuple[str | None, str, Checkout | None]] = [
            (item.branch, item.head, item)
            for item in inventory
            if (
                (all_delivered and item.branch != delivery_branch)
                or item.branch == branch
                or (worktree is not None and item.path == worktree.resolve())
            )
        ]
        for name in sorted((set(refs) | pending) - counts.keys() - {delivery_branch}):
            if (name.startswith(("change/", "batch/")) or name in pending) and (
                all_delivered or name == branch
            ):
                candidates.append((name, refs.get(name, ""), None))
        if not candidates and not all_delivered:
            raise AdmissionError(
                "cleanup selector names no registered workspace or Signetum branch"
            )
        removed: list[dict[str, object]] = []
        retained: list[dict[str, object]] = []
        for name, tip, item in candidates:
            row: dict[str, object] = {"branch": name}
            if item:
                row["worktree"] = str(item.path)
            try:
                if name is None:
                    if item and not item.path.is_dir():
                        retained.append(
                            {
                                **row,
                                "reason": (
                                    f"missing checkout {item.path}; "
                                    "inspect git worktree prune --dry-run"
                                ),
                            }
                        )
                    continue
                if not tip and name in pending:
                    tip = json.loads(_pending(root, name).read_text())["tip"]
                result: dict[str, object]
                if item and counts[name] > 1:
                    result = {"reason": "duplicate checkouts"}
                elif item and refs.get(name) != tip:
                    result = {"reason": "advanced"}
                else:
                    result = _settle_checkout(
                        repository,
                        root,
                        name,
                        tip,
                        item,
                        published,
                        proved,
                        protected,
                        occupied,
                        discard=discard,
                    )
                if "reason" not in result:
                    removed.append(result)
                    continue
                row.update(result)
            except (OSError, ValueError, TypeError, KeyError) as error:
                row["reason"] = str(error)
            if name and _pending(root, name).is_file():
                try:
                    intent = json.loads(_pending(root, name).read_text())
                    key = intent["key"]
                    if intent.get("previous_saved"):
                        row["previous_saved"] = intent["previous_saved"]
                    if not fullmatch(r"[0-9a-f]{32}", key):
                        raise AdmissionError("invalid cleanup storage key")
                    if intent["worktree"]:
                        original = root / "cleanup" / key
                        recreated = Path(intent["worktree"])
                        if original.is_dir() and recreated.exists():
                            row["reason"] = (
                                f"{row['reason']}. The original checkout is at {original}. "
                                f"Move the recreated folder {recreated} aside, then run "
                                "maintenance cleanup --all-delivered from the delivery checkout."
                            )
                    if (root / "saved" / key).is_dir():
                        row["saved"] = saved_data(root / "saved" / key)
                except (OSError, ValueError, TypeError, KeyError) as error:
                    row["diagnostic"] = str(error)
            retained.append(row)
        return {
            **({"hint": _DECLARATION_HINT} if any("hint" in row for row in removed) else {}),
            "status": "cleaned",
            "remote": published,
            "removed": removed,
            "retained": retained,
            "elapsed_seconds": perf_counter() - started,
        }


def cleanup_after_delivery(repository: Path) -> dict[str, object]:
    """A published commit survives even a refusal before inventory is available."""
    try:
        return cleanup(repository, all_delivered=True)
    except Exception as error:
        status, expected = error_category(error)
        progress = error.progress if isinstance(error, CleanupError) else {}
        return {
            "status": status.value,
            "cause": str(error),
            "expected": expected,
            "removed": [],
            "retained": [],
            **progress,
        }


_COMMIT = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"


def workspace_abandon(
    repository: Path,
    worktree: Path,
    expected_tip: str,
    *,
    actor: str,
    source: str,
    reason: str,
    discard: bool = False,
) -> dict[str, object]:
    """Remove undelivered work only with the owner's confirmation of its exact tip."""

    _confirmation(actor, source, reason, expected_tip, "workspace-abandon")
    detached = tuple(
        item for item in detached_checkouts(repository) if item.path == worktree.resolve()
    )
    if detached:
        return _abandon_detached(
            repository,
            detached[0],
            expected_tip,
            actor=actor,
            source=source,
            reason=reason,
            discard=discard,
        )
    delivery_branch, published = fresh_delivery(repository)
    matches = tuple(item for item in wt.worktrees(repository) if item.path == worktree.resolve())
    if len(matches) != 1:
        raise AdmissionError("workspace-abandon names no registered workspace")
    item = matches[0]
    if item.branch == delivery_branch:
        raise AdmissionError("workspace-abandon cannot remove the delivery checkout")
    record = _record(repository, item.branch)
    with exclusive_batch(item.path) if record and record.kind == "batch" else nullcontext():
        if discard and _only_open_merge(item.path):
            # The owner confirmed this exact tip, and discarding is what they asked for.
            if git_output(item.path, "rev-parse", "HEAD") != expected_tip:
                raise AdmissionError(
                    "workspace tip differs from the confirmed tip; confirm the current tip again"
                )
            aborted = run_git(item.path, "merge", "--abort")
            if aborted.returncode:
                raise AdmissionError(aborted.stderr.strip() or "cannot abort the open merge")
        refusal = _runtime_reason(item) or _state_reason(item, expected_tip)
        if refusal == "git_operation" and not discard and _only_open_merge(item.path):
            raise AdmissionError(
                "workspace-abandon refuses git_operation workspace",
                expected="rerun with --discard to abort the open merge, or finish it",
            )
        if refusal == "advanced":
            raise AdmissionError(
                "workspace tip differs from the confirmed tip; confirm the current tip again"
            )
        if refusal:
            raise AdmissionError(f"workspace-abandon refuses {refusal} workspace")
        proved = delivered_workspaces(repository, delivery_branch, published)
        if any((kind, item.branch, item.head) in proved for kind in ("batch", "member")):
            raise AdmissionError(
                "workspace proves delivered; use maintenance cleanup",
                expected=f"maintenance cleanup --worktree {shlex.quote(str(item.path))}",
            )
        refusal = _clean_reason(item, discard)
        if refusal:
            raise AdmissionError(
                f"workspace-abandon refuses {refusal} workspace",
                expected="commit or discard the changes; --discard never discards staged work",
            )
        ending: dict[str, object] = {
            "outcome": "abandoned",
            "delivery": published,
            "reason": reason,
            "authorization": {
                "actor": actor,
                "source": source,
                "recorded_at": datetime.now(UTC).date().isoformat(),
            },
        }
        removed = remove_workspace(repository, item, ending, discard=discard)
    return {"status": "abandoned", **removed}


_UNREACHABLE = (
    "no other branch, tag or remote-tracking ref reaches this commit; once the checkout is "
    "removed it stays recoverable only by the commit id in the retirement record while "
    "Git retains it"
)


def _operation_checkout(path: Path) -> bool:
    """Ready and batch selection check out a detached tree under their own temporary root."""

    return path.name == "tree" and path.parent.name.startswith(
        ("signetum-ready-", "signetum-selection-")
    )


def _reachable(repository: Path, commit: str, own_branch: str | None = None) -> bool:
    """A ref other than the checkout's own branch keeps the commit after removal."""

    refs = git_output(
        repository,
        "for-each-ref",
        "--contains",
        commit,
        "--format=%(refname)",
        "refs/heads",
        "refs/tags",
        "refs/remotes",
    ).splitlines()
    return any(ref != f"refs/heads/{own_branch}" for ref in refs)


def _submodules(checkout: Path) -> tuple[tuple[Path, str, Path], ...]:
    """Every populated submodule, recursively, as (parent, path in parent, checkout)."""

    found: list[tuple[Path, str, Path]] = []
    for entry in git_output(checkout, "ls-files", "--stage", "-z", strip=False).split("\0"):
        info, _, name = entry.partition("\t")
        submodule = checkout / name
        if info.startswith("160000 ") and (submodule / ".git").exists():
            found.append((checkout, name, submodule))
            found.extend(_submodules(submodule))
    return tuple(found)


def _submodule_commits(checkout: Path) -> bool:
    """A populated submodule holds commits that removing the checkout would lose.

    The submodule's HEAD, local branches and stash must be reachable from the
    commit its superproject records, its remote-tracking refs or its tags.
    """

    for parent, name, submodule in _submodules(checkout):
        recorded = run_git(parent, "rev-parse", "--verify", "--quiet", f"HEAD:{name}")
        stash = run_git(submodule, "rev-parse", "--verify", "--quiet", "refs/stash")
        kept = ("HEAD", "--branches", *(("refs/stash",) if stash.returncode == 0 else ()))
        known = (
            "--remotes",
            "--tags",
            *((recorded.stdout.strip(),) if not recorded.returncode else ()),
        )
        if git_output(submodule, "rev-list", "--max-count=1", *kept, "--not", *known):
            return True
    return False


def _staged(checkout: Path) -> bool:
    for path in (checkout, *(submodule for _, _, submodule in _submodules(checkout))):
        staged = run_git(path, "diff", "--cached", "--quiet")
        if staged.returncode == 1:
            return True
        if staged.returncode:
            raise AdmissionError(staged.stderr.strip() or "cannot establish index identity")
    return False


def _dirty(checkout: Path) -> bool:
    # Explicit, so a configured submodule ignore cannot hide work inside a submodule.
    return bool(git_output(checkout, "status", "--porcelain", "--ignore-submodules=none"))


def _checkout_state(checkout: Path, *, locked: bool = False, missing: bool = False) -> str:
    """What stands between a checkout and its confirmed removal, or clean."""

    if missing:
        return "missing"
    if locked:
        return "locked"
    if _has_git_operation(checkout):
        return "git_operation"
    if _dirty(checkout):
        return "dirty"
    if _submodule_commits(checkout):
        return "submodule_commits"
    return "clean"


def _abandon_detached(
    repository: Path,
    checkout: DetachedCheckout,
    expected_tip: str,
    *,
    actor: str,
    source: str,
    reason: str,
    discard: bool,
) -> dict[str, object]:
    """Remove a detached linked worktree the owner confirmed at its exact HEAD.

    A detached checkout has no branch to delete or to prove delivered; the
    confirmation covers its HEAD, which its refs keep or the record names.
    """

    path = checkout.path
    if checkout.missing:
        raise AdmissionError(
            "workspace-abandon names a detached checkout whose directory is gone",
            expected="git worktree prune",
        )
    if checkout.locked:
        raise AdmissionError(
            "workspace-abandon refuses locked workspace",
            expected=f"unlock it with git worktree unlock {shlex.quote(str(path))} "
            "once the owner confirms nothing uses it",
        )
    refusal = _runtime_path_reason(path) or ("git_operation" if _has_git_operation(path) else None)
    if refusal:
        raise AdmissionError(f"workspace-abandon refuses {refusal} workspace")
    head = git_output(path, "rev-parse", "HEAD")
    attached = run_git(path, "symbolic-ref", "--quiet", "HEAD").returncode == 0
    if head != expected_tip or head != checkout.head or attached:
        raise AdmissionError(
            "workspace tip differs from the confirmed tip; confirm the current tip again"
        )
    if _submodule_commits(path):
        raise AdmissionError(
            "workspace-abandon refuses submodule_commits workspace",
            expected="push or keep the submodule commits elsewhere, then confirm again",
        )
    if discard and _staged(path):
        refusal = "staged"
    elif not discard and _dirty(path):
        refusal = "dirty"
    if refusal:
        raise AdmissionError(
            f"workspace-abandon refuses {refusal} workspace",
            expected="commit or discard the changes; --discard never discards staged work",
        )
    reachable = _reachable(repository, head)
    ending: dict[str, object] = {
        "outcome": "abandoned",
        "kind": "detached_checkout",
        "worktree": str(path),
        "reachable": reachable,
        **({} if reachable else {"warning": _UNREACHABLE}),
        "delivery": _last_delivery(repository, delivery_policy(repository).branch),
        "reason": reason,
        "authorization": {
            "actor": actor,
            "source": source,
            "recorded_at": datetime.now(UTC).date().isoformat(),
        },
    }
    # Git refuses any worktree with submodules unless forced; the checks above
    # already proved that forcing loses nothing the owner did not confirm.
    forced = discard or bool(_submodules(path))
    removed = run_git(
        repository, "worktree", "remove", *(("--force",) if forced else ()), str(path)
    )
    if removed.returncode:
        raise AdmissionError(removed.stderr.strip() or f"cannot remove checkout {path}")
    retired = retire_record(state_root(repository), None, head, ending)
    return {"status": "abandoned", "tip": head, **ending, "retirement": str(retired)}


def workspace_endings(repository: Path) -> list[dict[str, object]]:
    """List branch checkouts with the outcome each proves against the last fetched branch."""

    if not (repository / "signetum.toml").is_file():
        # Without a delivery binding there is no branch to prove an outcome against.
        return []
    branch = delivery_policy(repository).branch
    delivered = next(
        (
            completed.stdout.strip()
            for name in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}")
            if (
                completed := run_git(repository, "rev-parse", "--verify", "--quiet", name)
            ).returncode
            == 0
        ),
        None,
    )
    rows: list[dict[str, object]] = []
    for name, path, head in branch_checkouts(repository):
        if name == branch:
            continue
        # The offline listing has no change state; the ending reads it from Git.
        item = wt.WorkspaceIdentity(name, path, head, dirty=False)
        record = _record(repository, name)
        if not path.is_dir():
            ending: dict[str, object] = {"reason": "missing_checkout"}
        elif delivered is None:
            ending = {"reason": "delivery_branch_unavailable"}
        else:
            ending = workspace_ending(repository, item, delivered, require_record=True)
        rows.append(
            {
                "branch": item.branch,
                "worktree": str(item.path),
                "kind": record.kind if record else None,
                "outcome": ending.get("outcome"),
                "reason": ending.get("reason"),
            }
        )
    return rows


def _confirmation(actor: str, source: str, reason: str, expected_tip: str, operation: str) -> None:
    for value, name in ((actor, "--actor"), (source, "--source"), (reason, "--reason")):
        if not value.strip():
            raise AdmissionError(f"{operation} requires the owner's {name}")
    if fullmatch(_COMMIT, expected_tip) is None:
        raise AdmissionError(f"{operation} requires the confirmed tip as a full commit")


def _last_delivery(repository: Path, branch: str) -> str | None:
    for name in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}"):
        completed = run_git(repository, "rev-parse", "--verify", "--quiet", name)
        if completed.returncode == 0:
            return completed.stdout.strip()
    return None


def leftovers(repository: Path) -> dict[str, object]:
    """List, read-only, checkouts Signetum does not register and uncontained loose branches.

    Each checkout row carries its tip, whether another ref keeps that tip, whether
    the tree is clean including submodules, and the confirmed removal command;
    each branch row its tip and command. Nothing is removed.
    """
    branch = delivery_policy(repository).branch
    delivered = _last_delivery(repository, branch)
    placeholders = ("--actor", "<owner>", "--source", "<confirmation>", "--reason", "<why>")
    checked_out: set[str] = set()
    rows: list[dict[str, object]] = []

    def checkout_row(
        kind: str, path: Path, head: str, name: str | None = None, **listed: bool
    ) -> dict[str, object]:
        state = _checkout_state(path, **listed)
        reachable = _reachable(repository, head, name)
        command = ("maintenance", "workspace-abandon", str(path), head, *placeholders)
        return {
            "kind": kind,
            **({"branch": name} if name is not None else {}),
            "worktree": str(path),
            "tip": head,
            "reachable": reachable,
            "clean": state == "clean",
            "state": state,
            **({} if reachable else {"warning": _UNREACHABLE}),
            "remove": "git worktree prune" if state == "missing" else shlex.join(command),
        }

    for name, path, head in branch_checkouts(repository):
        checked_out.add(name)
        if name == branch or _record(repository, name) is not None:
            continue
        rows.append(
            checkout_row("unregistered_checkout", path, head, name, missing=not path.is_dir())
        )
    for checkout in detached_checkouts(repository):
        if _operation_checkout(checkout.path):
            row = checkout_row(
                "operation_checkout",
                checkout.path,
                checkout.head,
                locked=checkout.locked,
                missing=checkout.missing,
            )
            row["note"] = (
                "a running ready or batch-continue owns this temporary checkout and removes "
                "it when it ends; remove it only when no such operation is running"
            )
        else:
            row = checkout_row(
                "detached_checkout",
                checkout.path,
                checkout.head,
                locked=checkout.locked,
                missing=checkout.missing,
            )
        rows.append(row)
    for line in git_output(
        repository, "for-each-ref", "--format=%(refname:short)%09%(objectname)", "refs/heads"
    ).splitlines():
        name, _, tip = line.partition("\t")
        if name == branch or name in checked_out:
            continue
        if delivered is not None and is_ancestor(repository, tip, delivered):
            continue
        rows.append(
            {
                "kind": "branch_without_checkout",
                "branch": name,
                "tip": tip,
                "remove": shlex.join(("maintenance", "branch-abandon", name, tip, *placeholders)),
            }
        )
    return {
        "status": "listed",
        "delivery": delivered,
        "leftovers": rows,
        "guidance": (
            "Remove a leftover only with the owner's confirmation of that exact tip; "
            "maintenance cleanup removes delivered or contained workspaces without it."
        ),
    }


def branch_abandon(
    repository: Path,
    branch: str,
    expected_tip: str,
    *,
    actor: str,
    source: str,
    reason: str,
) -> dict[str, object]:
    """Delete a local branch without a checkout only with the owner's confirmed exact tip."""

    _confirmation(actor, source, reason, expected_tip, "branch-abandon")
    delivery_branch = delivery_policy(repository).branch
    if branch == delivery_branch:
        raise AdmissionError("branch-abandon cannot remove the delivery branch")
    current = run_git(repository, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    if current.returncode:
        raise AdmissionError(f"branch-abandon names no local branch: {branch}")
    checkouts = [path for name, path, _ in branch_checkouts(repository) if name == branch]
    if checkouts:
        raise AdmissionError(
            "branch-abandon refuses a branch that is checked out",
            expected=f"maintenance workspace-abandon {shlex.quote(str(checkouts[0]))} "
            f"{expected_tip} --actor ... --source ... --reason ...",
        )
    if current.stdout.strip() != expected_tip:
        raise AdmissionError(
            "branch tip differs from the confirmed tip; confirm the current tip again"
        )
    # Compare-and-delete: a branch that moves after the check is kept.
    deleted = run_git(repository, "update-ref", "-d", f"refs/heads/{branch}", expected_tip)
    if deleted.returncode:
        raise AdmissionError(deleted.stderr.strip() or f"cannot delete branch {branch}")
    ending: dict[str, object] = {
        "outcome": "abandoned",
        "delivery": _last_delivery(repository, delivery_branch),
        "reason": reason,
        "authorization": {
            "actor": actor,
            "source": source,
            "recorded_at": datetime.now(UTC).date().isoformat(),
        },
    }
    ending = _with_retired_operations(ending, retire_pending_operations(repository, branch))
    retired = retire_record(state_root(repository), branch, expected_tip, ending)
    return {
        "status": "abandoned",
        "branch": branch,
        "tip": expected_tip,
        **ending,
        "retirement": str(retired),
    }
