"""Admission without member ready, batch ready and per-target delivery levels."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from change_fixtures import approve_change, commit_approval
from operation_messages import operation_message, operation_messages
from signetum import lifecycle
from signetum import workspace_operations as ops
from signetum.development_store import snapshot as development_snapshot
from signetum.git import git_output
from signetum.operation_records import load_index
from signetum.operations import AdmissionError, MergeConflict
from signetum.workflow_status import workflow_status

READY_TARGET = '\n[[delivery.targets]]\nbranch = "main"\nrequires = "ready"\n'


def opened(root: Path, branch: str) -> Path:
    result = ops.workspace_open(root, branch, git_output(root, "rev-parse", "HEAD"))
    return Path(str(result["worktree"]))


def commit_file(repository: Path, name: str, value: str = "work") -> None:
    (repository / name).write_text(value)
    git_output(repository, "add", name)
    git_output(repository, "commit", "-m", f"implement {name}")


def approved_member(root: Path, change_id: str, name: str, value: str = "work") -> Path:
    """An approved, committed member that never ran ready."""
    member = opened(root, f"change/{change_id}")
    commit_approval(member, change_id)
    commit_file(member, name, value)
    return member


def open_batch(root: Path, *members: Path) -> Path:
    return Path(
        str(
            lifecycle.batch_open(
                root,
                members,
                actor="Owner",
                source="Owner authorized the fixture batch",
                messages=operation_messages(len(members)),
            )["worktree"]
        )
    )


def declare_ready_target(root: Path) -> None:
    manifest = root / "signetum.toml"
    manifest.write_text(manifest.read_text() + READY_TARGET)
    git_output(root, "commit", "-am", "accept batch ready for main")
    git_output(root, "push", "origin", "main")


def batch_status(batch: Path) -> dict[str, Any]:
    source = git_output(batch, "rev-parse", "HEAD")
    status = workflow_status(batch, development_snapshot(batch), source=source)["batch"]
    assert isinstance(status, dict)
    return status


def test_batch_admit_refuses_an_unapproved_member(repository):
    root, _ = repository
    batch = open_batch(root, approved_member(root, "first", "first.txt"))
    draft = opened(root, "change/draft")
    approve_change(draft, "draft")
    record = draft / "changes/draft/change.toml"
    record.write_text(record.read_text().split("[change.approval]")[0])
    git_output(draft, "add", ".")
    git_output(draft, "commit", "-m", "draft a change")
    commit_file(draft, "draft.txt")
    before = git_output(batch, "rev-parse", "HEAD")

    with pytest.raises(AdmissionError, match="implementation-authorized"):
        lifecycle.admit(batch, (draft,), messages=operation_messages(1))

    assert git_output(batch, "rev-parse", "HEAD") == before


def test_a_member_without_ready_is_admitted_and_marked(repository):
    root, _ = repository
    member = approved_member(root, "first", "first.txt")

    result = lifecycle.batch_open(
        root,
        (member,),
        actor="Owner",
        source="Owner authorized the fixture batch",
        messages=operation_messages(1),
    )

    admitted = result["admitted"]
    assert isinstance(admitted, list)
    assert admitted[0]["branch"] == "change/first"
    assert admitted[0]["ready_evidence"] == ""
    batch = Path(str(result["worktree"]))
    recorded = load_index(batch).for_commit(git_output(batch, "rev-parse", "HEAD"))
    assert recorded is not None and recorded["ready_evidence_sha256"] == ""
    assert (batch / "first.txt").read_text() == "work"
    members = batch_status(batch)["members"]
    assert members == [
        {
            "branch": "change/first",
            "original": git_output(member, "rev-parse", "HEAD"),
            "own_ready": False,
        }
    ]


def test_a_conflicting_admission_without_ready_recovers_through_batch_continue(repository):
    root, _ = repository
    first = approved_member(root, "first", "shared.txt", "first")
    second = approved_member(root, "second", "shared.txt", "second")
    batch = open_batch(root, first)

    with pytest.raises(MergeConflict):
        lifecycle.admit(batch, (second,), messages=operation_messages(1))
    (batch / "shared.txt").write_text("first and second")
    git_output(batch, "add", "shared.txt")
    continued = lifecycle.continue_batch(batch)

    assert continued["status"] == "continued"
    tip = git_output(batch, "rev-parse", "HEAD")
    parents = git_output(batch, "show", "-s", "--format=%P", tip).split()
    assert parents[1] == git_output(second, "rev-parse", "HEAD")
    assert [item["own_ready"] for item in batch_status(batch)["members"]] == [False, False]


def test_batch_ready_is_stale_after_a_later_admission(repository):
    root, _ = repository
    declare_ready_target(root)
    base = git_output(root, "rev-parse", "HEAD")
    batch = open_batch(root, approved_member(root, "first", "first.txt"))

    ready = lifecycle.validate(batch, "member")

    assert ready["status"] == "ready"
    assert ready["kind"] == "batch-ready"
    assert ready["source"] == git_output(batch, "rev-parse", "HEAD")
    assert batch_status(batch)["ready"]["current"] is True
    lifecycle.admit(
        batch, (approved_member(root, "second", "second.txt"),), messages=operation_messages(1)
    )
    tip = git_output(batch, "rev-parse", "HEAD")
    assert tip != ready["source"]
    assert batch_status(batch)["ready"]["current"] is False
    with pytest.raises(AdmissionError, match="credential"):
        lifecycle.batch_deliver(batch, root, base, tip, message=operation_message())
    assert git_output(root, "rev-parse", "HEAD") == base


def test_a_ready_target_delivers_a_batch_ready_credential(repository):
    root, _ = repository
    declare_ready_target(root)
    base = git_output(root, "rev-parse", "HEAD")
    batch = open_batch(
        root,
        approved_member(root, "first", "first.txt"),
        approved_member(root, "second", "second.txt"),
    )

    ready = lifecycle.validate(batch, "member")
    tip = ready["source"]
    assert isinstance(tip, str)
    assert not list(lifecycle._receipt_root(batch).glob("final-*.json"))
    delivered: Any = lifecycle.batch_deliver(batch, root, base, tip, message=operation_message())

    assert delivered["status"] == "delivered"
    assert delivered["validation"]["level"] == "batch-ready"
    assert delivered["validation"]["required"] == "ready"
    assert [item["branch"] for item in delivered["members"]] == ["change/first", "change/second"]
    assert git_output(root, "show", "-s", "--format=%P", "HEAD").split() == [base, tip]


def test_a_default_target_refuses_delivery_without_a_final_credential(repository):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    member = opened(root, "change/first")
    commit_approval(member, "first")
    # Lowering the level inside the delivered batch does not lower it for this delivery.
    manifest = member / "signetum.toml"
    manifest.write_text(manifest.read_text() + READY_TARGET)
    git_output(member, "add", "signetum.toml")
    commit_file(member, "first.txt")
    batch = open_batch(root, member)

    tip = lifecycle.validate(batch, "member")["source"]
    assert isinstance(tip, str)
    assert batch_status(batch)["delivery"] == {"target": "main", "requires": "final"}
    with pytest.raises(AdmissionError, match="requires a final credential"):
        lifecycle.batch_deliver(batch, root, base, tip, message=operation_message())
    assert git_output(root, "rev-parse", "HEAD") == base

    assert lifecycle.validate(batch, "final")["source"] == tip
    delivered: Any = lifecycle.batch_deliver(batch, root, base, tip, message=operation_message())
    assert delivered["validation"]["level"] == "final"


def test_batch_ready_hands_gate_commands_the_batch_contribution(repository, tmp_path):
    root, _ = repository
    seen = tmp_path / "contributions.jsonl"
    # Like an adopter's phase runner: refuse an empty contribution and record what it got.
    probe = [
        sys.executable,
        "-c",
        "import json, sys\n"
        "argument, record = sys.argv[1], sys.argv[2]\n"
        "paths = json.load(open(argument))['paths'] if argument else []\n"
        "open(record, 'a').write(json.dumps(paths) + '\\n')\n"
        "sys.exit(0 if paths else 2)\n",
        "{signetum.contribution_paths_file}",
        str(seen),
    ]
    manifest = root / "signetum.toml"
    manifest.write_text(
        manifest.read_text().replace(
            'name = "test:check"\ncommand = ["true"]',
            'name = "test:check"\ncommand = ' + json.dumps(probe),
        )
    )
    git_output(root, "commit", "-am", "require contribution paths")
    git_output(root, "push", "origin", "main")
    batch = open_batch(
        root,
        approved_member(root, "first", "first.txt"),
        approved_member(root, "second", "second.txt"),
    )

    ready = lifecycle.validate(batch, "member")

    assert ready["kind"] == "batch-ready"
    contributed = json.loads(seen.read_text().splitlines()[-1])
    assert {"first.txt", "second.txt"} <= set(contributed)
    assert not {"seed.txt", "signetum.toml"} & set(contributed)
