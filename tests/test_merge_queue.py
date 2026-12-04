"""The merge queue delivers ready members round by round through the existing operations."""

import json
import os
import string
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from change_fixtures import commit_approval
from operation_messages import operation_messages
from signetum import lifecycle, merge_queue
from signetum import workspace_operations as ops
from signetum.git import git_output, run_git
from signetum.operation_records import load_index
from signetum.operations import AdmissionError, MergeConflict
from signetum.workspaces import exclusive_batch
from test_batch_synchronization import commit_file, opened, ready_member

HARNESS = Path(__file__).with_name("queue_operation.py")
TEMPLATE = string.Template("Queue ${operation} ${members}.\n")
Hook = Callable[[Path, str, Sequence[str]], merge_queue.Step | None]


class Killed(BaseException):
    """Ends the queue process abruptly, as a kill would."""


def operations(root: Path, hook: Hook | None = None) -> merge_queue.Runner:
    """Run each operation as its own process, as the queue does, with the fixture's tools."""

    def run(cwd: Path, module: str, arguments: Sequence[str]) -> merge_queue.Step:
        if hook is not None:
            replaced = hook(cwd, module, arguments)
            if replaced is not None:
                return replaced
        return operation(root, cwd, module, arguments)

    return run


def operation(root: Path, cwd: Path, module: str, arguments: Sequence[str]) -> merge_queue.Step:
    completed = subprocess.run(  # noqa: S603 -- the fixture operation entry, fixed argv
        [sys.executable, "-B", str(HARNESS), str(root), module, *arguments],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(HARNESS.parent)},
    )
    lines = [line for line in completed.stdout.splitlines() if line.startswith("{")]
    assert lines, completed.stdout + completed.stderr
    return merge_queue.Step(completed.returncode, json.loads(lines[-1]))


def queue_pass(root: Path, runner: merge_queue.Runner, **options) -> dict:
    options.setdefault("interval", 0.1)
    reports: list[dict] = []
    settings = merge_queue.Settings(
        repository=root,
        target=root,
        actor="Owner",
        source="Owner authorized the fixture queue",
        template=TEMPLATE,
        once=True,
        retry_delay=0,
        **options,
    )
    merge_queue.run(settings, runner, sleep=lambda _: None, emit=reports.append)
    assert len(reports) == 1
    return reports[0]


def unready_member(root: Path, change_id: str, name: str, value: str = "work") -> Path:
    member = opened(root, f"change/{change_id}")
    commit_approval(member, change_id)
    commit_file(member, name, value)
    return member


def branches(entries) -> list[str]:
    return [entry["branch"] for entry in entries]


def test_queue_delivers_ready_members_round_by_round(repository):
    root, _ = repository
    alpha = ready_member(root, "alpha", "shared.txt", "alpha")
    bravo = ready_member(root, "bravo", "shared.txt", "bravo")
    charlie = ready_member(root, "charlie", "charlie.txt")
    delta = unready_member(root, "delta", "delta.txt")
    echo = unready_member(root, "echo", "echo.txt")
    finals: list[Path] = []

    def ready_during_final(cwd, module, arguments):
        if arguments[:1] == ["final"] and not finals:
            finals.append(cwd)
            assert operation(root, delta, "lifecycle", ["ready"]).passed
            # Final keeps running until the queue has admitted delta into the next batch.
            deadline = time.monotonic() + 120
            while not ops.workspace_destination(root, "batch/delta").is_dir():
                assert time.monotonic() < deadline
                time.sleep(0.1)
        return None

    first = queue_pass(root, operations(root, ready_during_final))

    assert first["status"] == "passed", json.dumps(first)
    assert first["outcome"] == "delivered"
    assert branches(first["admitted"]) == ["change/alpha", "change/charlie"]
    assert [(item["branch"], item["reason"]) for item in first["skipped"]] == [
        ("change/bravo", "conflict")
    ]
    assert first["skipped"][0]["withdrawn"] == "withdrawn"
    assert first["delivery"]["members"] == ["change/alpha", "change/charlie"]
    assert str(bravo) in first["skipped"][0]["expected"]
    assert "batch-continue" in first["skipped"][0]["expected"]
    assert first["next_batch"]["batch_branch"] == "batch/delta"
    assert branches(first["next_batch"]["admitted"]) == ["change/delta"]
    # Remaining members stay on their tip; nothing is synchronized after delivery.
    assert "synchronized" not in first and "sync_conflicts" not in first
    assert {"batch/alpha", "change/alpha", "change/charlie"} <= set(first["cleanup"]["removed"])
    assert (root / "shared.txt").read_text() == "alpha"
    assert (root / "charlie.txt").is_file()
    assert not alpha.exists() and not charlie.exists()
    assert not (echo / "charlie.txt").exists()
    bravo_tip = git_output(bravo, "rev-parse", "HEAD")
    assert git_output(root, "log", "-1", "--format=%s") == (
        "Queue deliver change/alpha change/charlie."
    )

    second = queue_pass(root, operations(root))

    assert second["outcome"] == "delivered", json.dumps(second)
    assert second["batch_branch"] == "batch/delta"
    assert [item["outcome"] for item in second["batch_synchronizations"]] == ["synchronized"]
    assert second["delivery"]["members"] == ["change/delta"]
    assert [(item["branch"], item["reason"]) for item in second["skipped"]] == [
        ("change/bravo", "conflict")
    ]
    assert (root / "delta.txt").is_file() and (root / "charlie.txt").is_file()
    assert git_output(bravo, "rev-parse", "HEAD") == bravo_tip
    assert run_git(bravo, "rev-parse", "--verify", "MERGE_HEAD").returncode != 0
    assert lifecycle.ready_evidence(bravo) is not None
    assert not delta.exists()

    third = queue_pass(root, operations(root))

    assert third["outcome"] == "waiting", json.dumps(third)
    assert third["admitted"] == []
    assert [(item["branch"], item["reason"]) for item in third["skipped"]] == [
        ("change/bravo", "conflict")
    ]


def test_queue_admits_a_member_ready_on_an_earlier_delivery_tip(repository):
    root, _ = repository
    original = git_output(root, "rev-parse", "HEAD")
    ready_member(root, "alpha", "alpha.txt")
    bravo = unready_member(root, "bravo", "bravo.txt")

    first = queue_pass(root, operations(root))

    assert first["outcome"] == "delivered", json.dumps(first)
    delivered = git_output(root, "rev-parse", "HEAD")
    assert git_output(bravo, "merge-base", "HEAD", delivered) == original
    assert operation(root, bravo, "lifecycle", ["ready"]).passed
    tip = git_output(bravo, "rev-parse", "HEAD")

    second = queue_pass(root, operations(root))

    assert second["outcome"] == "delivered", json.dumps(second)
    assert second["admitted"] == [
        {
            "branch": "change/bravo",
            "tip": tip,
            "admission_commit": second["admitted"][0]["admission_commit"],
        }
    ]
    assert "batch_synchronizations" not in second
    document = load_index(root).for_commit(str(second["admitted"][0]["admission_commit"]))
    assert document is not None
    assert document["base"] == original and document["attested_base"] == delivered
    assert (root / "alpha.txt").is_file() and (root / "bravo.txt").is_file()


def test_queue_waits_without_ready_members_or_while_a_batch_is_held(repository):
    root, _ = repository
    unready_member(root, "alpha", "alpha.txt")

    idle = queue_pass(root, operations(root))

    assert idle["outcome"] == "waiting"
    assert "batch_branch" not in idle

    ready = ready_member(root, "bravo", "bravo.txt")
    batch = Path(
        str(
            lifecycle.batch_open(
                root,
                (ready,),
                actor="Owner",
                source="Owner authorized the fixture batch",
                messages=operation_messages(1),
            )["worktree"]
        )
    )
    with exclusive_batch(batch):
        busy = queue_pass(root, operations(root))

    assert busy["outcome"] == "waiting"
    assert busy["busy_batches"] == ["batch/bravo"]


def test_a_failed_publication_is_retried_without_another_final(repository):
    root, _ = repository
    ready_member(root, "alpha", "alpha.txt")
    calls: list[str] = []

    def push_fails_once(cwd, module, arguments):
        calls.append(arguments[0])
        if arguments[:1] == ["final"]:
            # Final passes; the publication that follows it does not.
            assert operation(root, cwd, "lifecycle", ["final"]).passed
            return merge_queue.Step(3, {"status": "failed", "cause": "simulated push failure"})
        return None

    report = queue_pass(root, operations(root, push_fails_once))

    assert report["outcome"] == "delivered", report
    assert report["publication_attempts"] == 1
    assert calls.count("final") == 1
    assert calls.count("batch-deliver") == 1
    assert (root / "alpha.txt").is_file()


def test_a_killed_queue_resumes_its_batch(repository):
    root, _ = repository
    ready_member(root, "alpha", "shared.txt", "alpha")
    ready_member(root, "bravo", "shared.txt", "bravo")
    ready_member(root, "charlie", "charlie.txt")

    def killed_after_conflict(cwd, module, arguments):
        if arguments[:1] == ["admission-withdraw"]:
            raise Killed
        return None

    with pytest.raises(Killed):
        queue_pass(root, operations(root, killed_after_conflict))
    batch = ops.workspace_destination(root, "batch/alpha")
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode == 0

    resumed = queue_pass(root, operations(root))

    assert resumed["resumed"] is True
    assert resumed["outcome"] == "delivered", resumed
    assert [(item["branch"], item["reason"]) for item in resumed["skipped"]] == [
        ("change/bravo", "interrupted"),
        ("change/bravo", "conflict"),
    ]
    assert branches(resumed["admitted"]) == ["change/charlie"]
    assert resumed["delivery"]["members"] == ["change/alpha", "change/charlie"]
    assert (root / "shared.txt").read_text() == "alpha"


def test_one_queue_runs_per_repository(repository):
    root, _ = repository
    with merge_queue.queue_lock(root):
        with pytest.raises(AdmissionError, match="already runs"):
            queue_pass(root, operations(root))


def test_withdrawal_leaves_the_batch_clean_for_the_next_admission(repository):
    root, _ = repository
    first = ready_member(root, "first", "shared.txt", "first")
    second = ready_member(root, "second", "shared.txt", "second")
    third = ready_member(root, "third", "third.txt")
    batch = Path(
        str(
            lifecycle.batch_open(
                root,
                (first,),
                actor="Owner",
                source="Owner authorized the fixture batch",
                messages=operation_messages(1),
            )["worktree"]
        )
    )
    before = git_output(batch, "rev-parse", "HEAD")
    with pytest.raises(MergeConflict):
        lifecycle.admit(batch, (second, third), messages=operation_messages(2))
    tip = git_output(second, "rev-parse", "HEAD")

    with pytest.raises(AdmissionError, match="not a pending admission"):
        lifecycle.withdraw_admission(batch, git_output(third, "rev-parse", "HEAD"))
    withdrawn = lifecycle.withdraw_admission(batch, tip)

    assert withdrawn["status"] == "withdrawn"
    assert withdrawn["aborted_merge"] is True
    assert withdrawn["released_pending"] == [str(third)]
    assert Path(str(withdrawn["record"])).is_file()
    assert git_output(batch, "rev-parse", "HEAD") == before
    assert git_output(batch, "status", "--porcelain") == ""
    assert not [
        document
        for document in load_index(batch).by_id.values()
        if document.get("status") == "pending"
    ]
    assert lifecycle.withdraw_admission(batch, tip)["status"] == "absent"
    admitted = lifecycle.admit(batch, (third,), messages=operation_messages(1))
    assert branches(admitted["admitted"]) == ["change/third"]
    with pytest.raises(AdmissionError, match="already committed"):
        lifecycle.withdraw_admission(batch, git_output(third, "rev-parse", "HEAD"))
