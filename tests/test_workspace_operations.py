"""Real Git scenarios for supported workspace recovery and removal."""

import argparse
import json
import os
import py_compile
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from change_fixtures import approve_change, commit_approval
from operation_messages import operation_message, operation_messages
from signetum import commit_check, lifecycle, maintenance, operation_records, runtime_identity
from signetum import workspace_operations as ops
from signetum import worktrunk as wt
from signetum.change_cli import main as change_main
from signetum.commit_check import CHAIN, commit_check_status, install_commit_check
from signetum.development_store import snapshot
from signetum.git import git_output, run_git
from signetum.operation_records import (
    OperationIntent,
    begin_operation,
    commit_message,
)
from signetum.operations import AdmissionError, InfrastructureError, MergeConflict, OperationFailed
from signetum.runtime_identity import engine_source as actual_engine_source
from signetum.stalled_workspaces import stalled_workspaces
from signetum.synchronization import member_contribution_paths
from signetum.workflow_status import workflow_status
from signetum.workspaces import (
    BatchEngine,
    branch_name,
    exclude_workspaces,
    read_record,
    state_root,
    workspace_destination,
)
from signetum.worktrunk import run_tool as actual_run_tool
from signetum.worktrunk import worktrunk as actual_worktrunk


def opened(repository, branch):
    result = ops.workspace_open(repository, branch, git_output(repository, "rev-parse", "HEAD"))
    path = result["worktree"]
    assert isinstance(path, str)
    return Path(path)


def preparation_command(repository, command):
    path = repository / "signetum.toml"
    manifest = lifecycle.load_manifest(path)
    previous = next(
        shard.command for shard in manifest.validation.shards if shard.name == "test:prepare"
    )
    path.write_text(path.read_text().replace(json.dumps(list(previous)), json.dumps(command)))


def test_ready_fails_when_prepare_needs_an_ignored_file_missing_from_the_commit(repository):
    root, _state = repository
    member = opened(root, "plan/example")
    commit_approval(member)
    preparation_command(
        member,
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; "
            "sys.exit(0 if Path('local.secret').is_file() else 13)",
        ],
    )
    (member / ".gitignore").write_text("local.secret\n")
    git_output(member, "add", "signetum.toml", ".gitignore")
    git_output(member, "commit", "-m", "require an ignored preparation input")
    (member / "local.secret").write_text("only in the editing worktree\n")

    with pytest.raises(InfrastructureError, match="13"):
        lifecycle.validate(member, "member")

    assert (member / "local.secret").read_text() == "only in the editing worktree\n"
    assert "signetum-ready" not in git_output(root, "worktree", "list", "--porcelain")


def test_ready_reports_approval_statement_when_ignored_files_are_unnecessary(repository):
    root, _state = repository
    member = opened(root, "plan/example")
    commit_approval(member)
    commit_file(member, ".gitignore", ".venv/\n")
    commit_file(member, "implementation.txt")
    (member / ".venv").mkdir()
    (member / ".venv" / "pyvenv.cfg").write_text("home = fixture\n")

    result = lifecycle.validate(member, "member")

    assert result["status"] == "ready"
    approvals = result["approvals"]
    assert isinstance(approvals, list)
    assert approvals[0]["actor"] == "Owner"
    assert approvals[0]["recorded_at"] == "2026-10-29"
    assert approvals[0]["statement"] == "Owner confirmed the fixture outcome."
    assert str(approvals[0]["contract_digest"]).startswith("sha256:")
    assert (member / ".venv" / "pyvenv.cfg").is_file()
    assert "signetum-ready" not in git_output(root, "worktree", "list", "--porcelain")


def test_batch_deliver_rejects_a_missing_path_before_git(repository, tmp_path):
    root, _state = repository
    missing = tmp_path / "main"
    with pytest.raises(AdmissionError, match="branch name is not a path") as failure:
        lifecycle.batch_deliver(missing, root, "a" * 40, "b" * 40, message=operation_message())
    assert "cannot change to" not in str(failure.value)


def test_batch_deliver_lets_git_refuse_an_existing_non_repository(repository, tmp_path):
    root, _state = repository
    empty = tmp_path / "main"
    empty.mkdir()
    with pytest.raises(AdmissionError, match="not a git repository") as failure:
        lifecycle.batch_deliver(empty, root, "a" * 40, "b" * 40, message=operation_message())
    assert "branch name is not a path" not in str(failure.value)


def test_batch_deliver_help_names_directories_and_full_commits():
    parser = lifecycle._parser()
    subparsers = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    text = " ".join(subparsers.choices["batch-deliver"].format_help().split())
    assert "worktree directory" in text
    assert "branch name is not a path" in text
    assert "Full commit of the expected batch base." in text
    assert "Full commit of the reviewed batch tip." in text


def test_open_never_adopts_the_delivery_workspace(repository):
    root, state = repository
    before = git_output(root, "worktree", "list", "--porcelain")
    with pytest.raises(AdmissionError, match="delivery worktree"):
        ops.workspace_open(root, "main", "HEAD")
    assert git_output(root, "worktree", "list", "--porcelain") == before
    assert not (state / "attempts").exists()


def test_open_refuses_ambiguous_registered_branch_without_preparing(repository):
    root, state = repository
    member = opened(root, "plan/duplicate")
    duplicate = root.parent / "duplicate"
    git_output(root, "worktree", "add", "--force", str(duplicate), "plan/duplicate")
    with pytest.raises(AdmissionError, match="registered more than once"):
        ops.workspace_open(root, "plan/duplicate", "HEAD")
    assert (state / "attempts").read_text() == "1"
    assert member.exists() and duplicate.exists()


def test_open_recovers_creation_interruption_only_at_the_exact_base(repository):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    exclude_workspaces(root)
    member = workspace_destination(root, "plan/recover-create")
    assert member.parent == root / ".worktrees"
    assert "%" not in member.name
    assert member != workspace_destination(root, "plan%2Frecover-create")
    member.parent.mkdir(parents=True, exist_ok=True)
    git_output(root, "worktree", "add", "-b", "plan/recover-create", str(member), base)
    result = ops.workspace_open(root, "plan/recover-create", base)
    assert result["resumed"] is True
    assert read_record(state_root(root), "plan/recover-create").base == base
    assert git_output(member, "rev-parse", "HEAD") == base


def test_prepare_requires_a_declared_gate(repository):
    root, _ = repository
    member = opened(root, "plan/no-prepare")
    manifest = member / "signetum.toml"
    commit_file(
        member,
        "signetum.toml",
        manifest.read_text().replace(
            '[[validation.gates]]\nname = "prepare"\nshards = ["test:prepare"]\n', ""
        ),
    )
    with pytest.raises(AdmissionError, match="declare a prepare gate"):
        ops.worktree_prepare(member)


@pytest.mark.parametrize("path", ["seed.txt", "untracked.txt"])
def test_merge_preparation_refuses_unstaged_work(repository, path):
    root, state = repository
    member = opened(root, "plan/unstaged-prepare")
    (member / path).write_text("retain me")
    with pytest.raises(AdmissionError, match="all merge resolutions staged"):
        ops.worktree_prepare(member, allow_merge=True)
    assert (member / path).read_text() == "retain me"
    assert (state / "attempts").read_text() == "1"


@pytest.mark.parametrize("stage", [False, True])
def test_preparation_cannot_rewrite_a_staged_resolution(repository, stage, capsys):
    root, _ = repository
    member = opened(root, "plan/changed-resolution")
    script = (
        "from pathlib import Path; import sys, subprocess; "
        "Path('seed.txt').write_text('tool modification'); "
        "print('tool stdout'); print('tool stderr', file=sys.stderr)"
    )
    if stage:
        script += "; subprocess.run(['git', 'add', 'seed.txt'], check=True)"
    preparation_command(member, [sys.executable, "-c", script])
    (member / "seed.txt").write_text("staged resolution")
    git_output(member, "add", ".")
    before = git_output(member, "rev-parse", "HEAD")
    with pytest.raises(OperationFailed, match="changed the staged merge"):
        ops.worktree_prepare(member, allow_merge=True)
    assert git_output(member, "rev-parse", "HEAD") == before
    assert (member / "seed.txt").read_text() == "tool modification"
    output = capsys.readouterr().err
    assert "tool stdout" in output and "tool stderr" in output


def test_preparation_cannot_advance_the_committed_source(repository):
    root, _ = repository
    member = opened(root, "plan/changed-head")
    base = lifecycle._recorded_base(member)
    preparation_command(member, ["git", "commit", "--allow-empty", "-m", "tool changed HEAD"])
    git_output(member, "add", ".")
    git_output(member, "commit", "-m", "declare tool behavior")
    before = git_output(member, "rev-parse", "HEAD")
    with pytest.raises(OperationFailed, match="committed source identity"):
        ops.worktree_prepare(member)
    assert git_output(member, "rev-parse", "HEAD") != before
    assert lifecycle._recorded_base(member) == base


@pytest.mark.parametrize("selector", [{}, {"all_delivered": True, "branch": "main"}])
def test_cleanup_refuses_ambiguous_scope_before_contacting_remote(repository, selector):
    root, _ = repository
    git_output(root, "remote", "remove", "origin")
    before = git_output(root, "worktree", "list", "--porcelain")
    with pytest.raises(AdmissionError, match="select one worktree"):
        ops.cleanup(root, **selector)
    assert git_output(root, "worktree", "list", "--porcelain") == before


@pytest.mark.parametrize("foreign_repository", [False, True])
def test_sync_refuses_a_source_without_same_repository_batch_authority(
    repository, foreign_repository
):
    root, _ = repository
    member = opened(root, "plan/sync-receiver")
    if foreign_repository:
        source = root.parent / "foreign"
        source.mkdir()
        git_output(source, "init")
        expected = "same repository"
    else:
        source = opened(root, "plan/not-a-batch")
        expected = "verified batch provenance"
    before = git_output(member, "rev-parse", "HEAD")
    with pytest.raises(AdmissionError, match=expected):
        ops.workspace_sync(member, source, message=operation_message())
    assert git_output(member, "rev-parse", "HEAD") == before


def commit_file(repository, name, value="work"):
    (repository / name).write_text(value)
    git_output(repository, "add", name)
    git_output(repository, "commit", "-m", f"implement {name}")
    return git_output(repository, "rev-parse", "HEAD")


def publish_member(repository, member):
    git_output(repository, "merge", "--no-ff", branch_name(member), "-m", "deliver fixture")
    git_output(repository, "push", "origin", "main")


def land(repository, *commits):
    # Diverge first: a cherry-pick onto the unchanged parent recreates the same commit.
    commit_file(repository, "delivery.txt", "delivered independently")
    git_output(repository, "cherry-pick", *commits)
    git_output(repository, "push", "origin", "main")


def removed_outcomes(removed, repository=None):
    assert isinstance(removed, list)
    for row in removed:
        retirement = json.loads(Path(row["retirement"]).read_text())
        assert retirement["branch"] == row["branch"] and retirement["tip"] == row["tip"]
        assert retirement["outcome"] == row["outcome"]
        if "worktree" in row:
            assert not Path(row["worktree"]).exists()
        primary = repository if repository is not None else Path(row["worktree"]).parents[1]
        assert run_git(primary, "rev-parse", "--verify", f"refs/heads/{row['branch']}").returncode
    return {row["branch"]: row["outcome"] for row in removed}


@pytest.mark.parametrize("fails", [False, True])
def test_changed_explains_selected_checks_without_executing_or_granting_readiness(
    repository, fails
):
    root, state = repository
    marker = state / "diagnostic-ran"
    command = [
        sys.executable,
        "-c",
        "from pathlib import Path; import sys; Path(sys.argv[1]).touch(); "
        "sys.exit(int(sys.argv[2]))",
        str(marker),
        str(int(fails)),
    ]
    manifest = root / "signetum.toml"
    manifest.write_text(manifest.read_text().replace('["true"]', json.dumps(command)))
    git_output(root, "add", ".")
    git_output(root, "commit", "-m", "declare observable diagnostic")
    member = opened(root, "plan/diagnostic")
    tip = commit_file(member, "implementation.txt")
    result = lifecycle.explain_ready(member)
    assert result["status"] == "selection-only"
    assert result["executed"] == []
    assert not marker.exists()
    assert git_output(member, "rev-parse", "HEAD") == tip
    assert not (state_root(member) / "validation").exists()


@pytest.mark.parametrize("path", ["seed.txt", "untracked.txt"])
def test_changed_refuses_dirty_files_before_running_checks(repository, path):
    root, _ = repository
    member = opened(root, "plan/dirty-diagnostic")
    commit_file(member, "implementation.txt")
    (member / path).write_text("not selected by committed diff")
    with pytest.raises(AdmissionError, match="not clean"):
        lifecycle.explain_ready(member)


def test_changed_refuses_workspace_without_committed_contribution(repository):
    root, _ = repository
    member = opened(root, "plan/no-contribution")
    with pytest.raises(AdmissionError, match="no committed contribution"):
        lifecycle.explain_ready(member)


def test_changed_without_provider_plans_full_checks_for_unexplained_paths(repository):
    root, _ = repository
    manifest = root / "signetum.toml"
    commit_file(
        root, "signetum.toml", manifest.read_text().replace('paths = ["**"]', 'paths = ["src/**"]')
    )
    member = opened(root, "plan/no-selection")
    commit_file(member, "unexplained.md")
    result = lifecycle.explain_ready(member)
    assert result["status"] == "selection-only"
    assert result["executed"] == []
    assert result["requires_final"] is True


def test_changed_selection_only_does_not_execute_the_selected_command(
    repository, monkeypatch, capsys
):
    root, _ = repository
    manifest = root / "signetum.toml"
    commit_file(root, "signetum.toml", manifest.read_text().replace('["true"]', '["false"]'))
    member = opened(root, "plan/selection-only")
    commit_file(member, "implementation.txt")
    result = lifecycle.explain_ready(member)
    assert result["status"] == "selection-only"
    assert result["executed"] == []
    assert result["shards"] == ("test:check",)
    monkeypatch.chdir(member)
    assert lifecycle.main(["ready", "--explain"]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["outcome"] == "selection-only"
    assert document["checks_started"] is False


def test_failed_preparation_keeps_base_and_same_workspace_can_retry(repository):
    root, state = repository
    base = git_output(root, "rev-parse", "HEAD")
    (state / "fail").touch()
    with pytest.raises(InfrastructureError, match="preparation exited"):
        ops.workspace_open(root, "plan/example", base)
    member = wt.registered_workspace(root, "plan/example").path
    assert read_record(state_root(member), "plan/example").base == base
    assert git_output(member, "rev-parse", "HEAD") == base
    (state / "fail").unlink()
    result = ops.workspace_open(root, "plan/example", base)
    assert result["resumed"] is True
    assert result["worktree"] == str(member)
    assert (state / "attempts").read_text() == "2"


def test_open_refuses_replacing_an_existing_base(repository):
    root, _ = repository
    member = opened(root, "plan/example")
    base = git_output(member, "rev-parse", "HEAD")
    other = commit_file(root, "later.txt")
    with pytest.raises(AdmissionError, match="different recorded base"):
        ops.workspace_open(root, "plan/example", other)
    assert read_record(state_root(member), "plan/example").base == base


def test_delivery_sync_preserves_member_base_and_does_not_prepare(repository):
    root, state = repository
    member = opened(root, "plan/example")
    base = read_record(state_root(member), "plan/example").base
    commit_file(member, "own.txt")
    source = commit_file(root, "sibling.txt")
    git_output(root, "push", "origin", "main")
    attempts = (state / "attempts").read_text()
    result = ops.workspace_sync(member, message=operation_message())
    assert result["source"] == source
    assert read_record(state_root(member), "plan/example").base == base
    assert (member / "sibling.txt").read_text() == "work"
    assert git_output(member, "show", "-s", "--format=%P", "HEAD").split()[1] == source
    assert (state / "attempts").read_text() == attempts


def test_unadmitted_member_can_sync_verified_batch(repository):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    sibling = opened(root, "plan/sibling")
    commit_approval(sibling, "sibling")
    commit_file(sibling, "sibling.txt")
    lifecycle.validate(sibling, "member")
    batch = Path(str(ops.open_workspace(root, "batch/test", base, kind="batch")["worktree"]))
    lifecycle.admit(batch, (sibling,), messages=operation_messages(1))
    member = opened(root, "plan/dependent")
    result = ops.workspace_sync(member, batch, message=operation_message())
    assert result["source"] == git_output(batch, "rev-parse", "HEAD")
    assert git_output(member, "show", "-s", "--format=%s", "HEAD") == (
        "Record the reviewed source change."
    )
    assert (member / "sibling.txt").is_file()
    assert read_record(state_root(member), "plan/dependent").base == base


def test_sync_conflict_keeps_git_state_and_names_member_recovery(repository):
    root, _ = repository
    member = opened(root, "plan/example")
    commit_file(member, "seed.txt", "member\n")
    commit_file(root, "seed.txt", "delivery\n")
    git_output(root, "push", "origin", "main")
    with pytest.raises(MergeConflict) as refusal:
        ops.workspace_sync(member, message=operation_message())
    assert "git commit --no-edit" in refusal.value.expected
    assert run_git(member, "rev-parse", "--verify", "MERGE_HEAD").returncode == 0


def conflicted_sync(repository, branch):
    root, _ = repository
    member = opened(root, branch)
    base = read_record(state_root(member), branch).base
    commit_file(member, "seed.txt", "member\n")
    commit_file(root, "seed.txt", "delivery\n")
    commit_file(root, "delivered.txt")
    git_output(root, "push", "origin", "main")
    with pytest.raises(MergeConflict):
        ops.workspace_sync(member, message=operation_message())
    (member / "seed.txt").write_text("resolved\n")
    git_output(member, "add", "seed.txt")
    return member, base


def test_sync_hook_refuses_lost_or_changed_authority(repository):
    member, base = conflicted_sync(repository, "plan/checked-sync")
    assert install_commit_check(member)["status"] == "active"
    before = git_output(member, "rev-parse", "HEAD")
    frozen = operation_message()
    merge_message = ops.repository_path(member, "rev-parse", "--git-path", "MERGE_MSG")
    assert merge_message.read_bytes() == frozen.encode()
    messages = {
        "own": "resolve the conflicts\n",
        "deleted": frozen.replace("reviewed ", ""),
        "altered": frozen.replace("reviewed", "changed"),
        "duplicate": frozen + frozen,
        "extra": frozen + "Signetum-Unexpected: value\n",
    }
    # Reuse the same pending real merge for the message matrix.
    for message in messages.values():
        refused = run_git(member, "commit", "-m", message)
        assert refused.returncode != 0
        assert "git commit --no-edit" in refused.stderr
        assert git_output(member, "rev-parse", "HEAD") == before
        assert run_git(member, "rev-parse", "--verify", "MERGE_HEAD").returncode == 0
    git_output(member, "commit", "--no-edit")
    committed = git_output(member, "rev-parse", "HEAD")
    assert commit_message(member, committed) == frozen
    assert "Signetum-" not in commit_message(member, committed)
    assert set(member_contribution_paths(member, base, committed)) == {"seed.txt"}

    # A stale prepared merge record must not affect subsequent ordinary commits.
    commit_approval(member)
    commit_file(member, "ordinary.txt")
    assert git_output(member, "show", "-s", "--format=%s", "HEAD") == "implement ordinary.txt"


def test_conflicted_sync_committed_without_editing_is_verified(repository):
    member, base = conflicted_sync(repository, "plan/no-edit")
    git_output(member, "commit", "--no-edit")
    owned = member_contribution_paths(member, base, git_output(member, "rev-parse", "HEAD"))
    assert set(owned) == {"seed.txt"}


def test_rerunning_sync_refuses_a_commit_that_replaced_the_recorded_message(repository):
    member, base = conflicted_sync(repository, "plan/replaced-message")
    git_output(member, "commit", "-m", "resolve the sync conflict")
    tip = git_output(member, "rev-parse", "HEAD")
    merges = git_output(member, "rev-list", "--count", "--merges", f"{base}..{tip}")
    assert "delivered.txt" in member_contribution_paths(member, base, tip)
    with pytest.raises(AdmissionError, match="pending operation does not match the branch tip"):
        ops.workspace_sync(member, message=operation_message())
    assert git_output(member, "rev-parse", "HEAD") == tip
    assert git_output(member, "rev-list", "--count", "--merges", f"{base}..{tip}") == merges


def test_rerunning_sync_does_not_recognize_a_manual_merge(repository):
    root, _ = repository
    member = opened(root, "plan/manual")
    base = read_record(state_root(member), "plan/manual").base
    commit_file(member, "own.txt")
    commit_file(root, "delivered.txt")
    git_output(root, "push", "origin", "main")
    git_output(member, "fetch", "origin", "main")
    assert install_commit_check(member)["status"] == "active"
    git_output(member, "merge", "--no-ff", "FETCH_HEAD", "-m", "manual merge")
    assert ops.workspace_sync(member, message=operation_message())["status"] != "recognized"
    tip = git_output(member, "rev-parse", "HEAD")
    assert "delivered.txt" in member_contribution_paths(member, base, tip)


def delivery_round(root, *names):
    members = []
    for name in names:
        member = opened(root, f"change/{name}")
        commit_approval(member, name)
        commit_file(member, f"{name}.txt")
        members.append(member)
    return members, delivery_for(root, members)


def delivery_for(root, members):
    batch = Path(
        str(
            lifecycle.batch_open(
                root,
                tuple(members),
                actor="Owner",
                source="Fixture approval",
                messages=operation_messages(len(members)),
            )["worktree"]
        )
    )
    tip = lifecycle.validate(batch, "final")["source"]
    assert isinstance(tip, str)
    return lambda: lifecycle.batch_deliver(
        batch, root, lifecycle._recorded_base(batch), tip, message=operation_message()
    )["cleanup"]


def declare_reproducible(root, patterns):
    manifest = root / "signetum.toml"
    manifest.write_text(
        manifest.read_text().replace(
            "[repository]\n", f"[repository]\nreproducible = {json.dumps(patterns)}\n"
        )
    )
    git_output(root, "add", ".")
    git_output(root, "commit", "-m", "declare ignored paths")
    git_output(root, "push", "origin", "main")


@pytest.mark.parametrize("folders", [1, 12])
def test_cleanup_moves_overlapping_ignored_paths_once(repository, folders):
    root, _ = repository
    (root / ".git/info/exclude").write_text("*.log\n.env\n")
    [member], deliver = delivery_round(root, "logs")
    expected = {}
    for index in range(folders):
        expected[Path(f"logs{index}/app.log")] = f"line {index}"
        expected[Path(f"logs{index}/nested/private/.env")] = f"key {index}"
    for name, text in expected.items():
        (member / name).parent.mkdir(parents=True, exist_ok=True)
        (member / name).write_text(text)

    result = deliver()

    assert result["retained"] == []
    saved = next(row["saved"] for row in result["removed"] if row["branch"] == "change/logs")
    path = Path(saved["path"])
    assert saved["bytes"] == sum(len(text) for text in expected.values())
    assert {
        file.relative_to(path): file.read_text() for file in path.rglob("*") if file.is_file()
    } == expected
    assert not member.exists()
    assert ops.cleanup(root, all_delivered=True)["removed"] == []


def test_cleanup_saves_a_file_written_after_an_empty_inventory(repository, monkeypatch):
    root, _ = repository
    (root / ".git/info/exclude").write_text(".env\n")
    [member], deliver = delivery_round(root, "late")
    rename = Path.rename

    def write_before_isolation(path, target):
        if path == member:
            (member / ".env").write_text("late secret")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", write_before_isolation)
    result = deliver()

    assert result["retained"] == []
    saved = next(row["saved"] for row in result["removed"] if row["branch"] == "change/late")
    assert (Path(saved["path"]) / ".env").read_text() == "late secret"
    assert saved["bytes"] == 11
    assert not member.exists()


def test_cleanup_keeps_undeclared_preparation_outputs(repository):
    root, _ = repository
    preparation_command(root, [sys.executable, "-c", "open('key.local', 'w').write('keep')"])
    (root / ".gitignore").write_text("*.local\n")
    git_output(root, "add", ".")
    git_output(root, "commit", "-m", "prepare a local file")
    git_output(root, "push", "origin", "main")
    [member], deliver = delivery_round(root, "private")
    result = deliver()
    saved = next(row["saved"] for row in result["removed"] if row["branch"] == "change/private")
    assert (Path(saved["path"]) / "key.local").read_text() == "keep"
    assert "repository.reproducible" in result["hint"]
    assert not member.exists()


def test_cleanup_moves_only_irreplaceable_ignored_files(repository):
    root, _ = repository
    preparation_command(
        root,
        [
            sys.executable,
            "-c",
            "from pathlib import Path; Path('data').mkdir(exist_ok=True); "
            "Path('data/generated').write_text('output')",
        ],
    )
    (root / ".gitignore").write_text("data/\n*.pyc\n__pycache__/\n*.local\ncache/\ndeps/\n")
    (root / "module.py").write_text("value = 1\n")
    git_output(root, "add", ".")
    declare_reproducible(root, ["data/generated", "deps/", "*.local", "!my key.local"])
    [member], deliver = delivery_round(root, "saved")
    git_output(root, "worktree", "lock", str(member))
    deliver()
    git_output(root, "worktree", "unlock", str(member))
    # A later policy on main must not reclassify this member's data.
    manifest = root / "signetum.toml"
    manifest.write_text(manifest.read_text().replace("data/generated", "data/"))
    git_output(root, "commit", "-am", "change the policy for future work")
    git_output(root, "push", "origin", "main")
    cache = member / "cache"
    cache.mkdir()
    (cache / "CACHEDIR.TAG").write_text("Signature: 8a477f597d28d172789f06886806bc55\n")
    (cache / "entry").write_text("cached")
    py_compile.compile(str(member / "module.py"))
    py_compile.compile(str(member / "module.py"), cfile=str(member / "module.pyc"))
    (member / "deps").mkdir()
    (member / "deps/package").hardlink_to(member / "data/generated")
    (member / "data/db").write_bytes(b"rows")
    (member / "data/changed").write_bytes(b"keep")
    ops.worktree_prepare(member)
    secret = member / "my key.local"
    secret.write_bytes(b"secret")
    inode = secret.stat().st_ino
    (member / "data/link").symlink_to("../my key.local")

    result = ops.cleanup(root, all_delivered=True)
    rows = result["removed"]
    assert isinstance(rows, list)
    saved = next(row["saved"] for row in rows if row["branch"] == "change/saved")
    path = Path(saved["path"])
    assert path.is_relative_to(state_root(root))
    assert saved["bytes"] == 14
    assert (path / "data/changed").read_bytes() == b"keep"
    assert (path / "my key.local").stat().st_ino == inode
    assert (path / "data/db").read_bytes() == b"rows"
    assert (path / "data/link").readlink() == Path("../my key.local")
    assert not (path / "data/generated").exists()
    assert not (path / "deps").exists()
    assert not (path / "cache").exists()
    assert not (path / "__pycache__").exists()
    assert not (path / "module.pyc").exists()
    assert not member.exists()
    ops.cleanup(root, all_delivered=True)
    assert (path / "my key.local").read_bytes() == b"secret"


@pytest.mark.parametrize("failure", ["fifo", "interrupted"])
def test_new_delivery_supersedes_an_incomplete_move(repository, monkeypatch, failure):
    root, _ = repository
    (root / ".git/info/exclude").write_text("data/\n")
    [member], deliver = delivery_round(root, "again")
    data = member / "data"
    data.mkdir()
    (data / "one").write_text("first")
    (data / "two").write_text("second")
    if failure == "fifo":
        os.mkfifo(data / "pipe")
        result = deliver()
        [kept] = result["retained"]
        assert "data/pipe" in kept["reason"]
        assert not list((state_root(root) / "cleanup").glob("*.json"))
        (data / "pipe").unlink()
    else:
        rename = Path.rename

        def stop(path, target):
            result = rename(path, target)
            if path.parent == data:
                raise KeyboardInterrupt
            return result

        with monkeypatch.context() as context:
            context.setattr(Path, "rename", stop)
            with pytest.raises(KeyboardInterrupt):
                deliver()
    commit_file(member, "more.txt")
    result = delivery_for(root, [member])()
    removed = next(row for row in result["removed"] if row["branch"] == "change/again")
    assert not member.exists()
    assert not list((state_root(root) / "cleanup").glob("*.json"))
    saved = Path(removed["saved"]["path"])
    assert (saved / "data/one").read_text() == "first"
    assert (saved / "data/two").read_text() == "second"


def test_special_files_and_nested_work_are_checked_before_removal(repository):
    root, _ = repository
    (root / ".gitignore").write_text("data/\ncache/\n")
    declare_reproducible(root, ["cache/"])
    (sock, pipe, nested, disposable, edited), deliver = delivery_round(
        root, "sock", "pipe", "nested", "disposable", "edited"
    )
    for member in (sock, pipe, nested, disposable, edited):
        (member / "data").mkdir()
        (member / "cache").mkdir()
    with socket.socket(socket.AF_UNIX) as listener:
        previous = Path.cwd()
        try:
            os.chdir(sock / "data")
            listener.bind("socket")
        finally:
            os.chdir(previous)
    os.mkfifo(pipe / "data/pipe")
    os.mkfifo(disposable / "cache/pipe")
    git_output(nested, "init", "cache/repo")
    private_repo = nested / "cache/repo"
    git_output(private_repo, "config", "user.name", "Workspace Test")
    git_output(private_repo, "config", "user.email", "workspace@example.invalid")
    git_output(private_repo, "commit", "--allow-empty", "-m", "private")
    git_output(disposable, "init", "cache/empty")
    git_output(edited, "init", "cache/private")
    (edited / "cache/private/work").write_text("uncommitted")
    result = deliver()
    reasons = {row["branch"]: row["reason"] for row in result["retained"]}
    assert "data/socket" in reasons["change/sock"]
    assert "data/pipe" in reasons["change/pipe"]
    assert "cache/repo" in reasons["change/nested"]
    assert "cache/private" in reasons["change/edited"]
    assert not disposable.exists()
    assert all(path.exists() for path in (sock, pipe, nested))


@pytest.mark.parametrize("lock", ["packed-refs.lock", "refs/heads/change/locked.lock"])
def test_cleanup_reports_git_lock_without_deleting_it(repository, lock):
    root, _ = repository
    [member], deliver = delivery_round(root, "locked")
    git_output(root, "worktree", "lock", str(member))
    deliver()
    git_output(root, "worktree", "unlock", str(member))
    path = root / ".git" / lock
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    result = ops.cleanup(root, all_delivered=True)
    retained = result["retained"]
    assert isinstance(retained, list)
    assert str(path) in retained[0]["reason"]
    assert "no Git" in retained[0]["reason"]
    assert path.exists()
    path.unlink()
    assert removed_outcomes(ops.cleanup(root, all_delivered=True)["removed"], root) == {
        "change/locked": "delivered"
    }


def test_failed_move_keeps_the_checkout_and_other_removals_continue(repository, monkeypatch):
    root, _ = repository
    (root / ".git/info/exclude").write_text("*.local\n")
    (member, other), deliver = delivery_round(root, "saved", "other")
    secret = member / "key.local"
    secret.write_text("keep")
    original = Path.rename

    def denied(path, target):
        if path == secret:
            raise PermissionError("cannot move local data")
        return original(path, target)

    with monkeypatch.context() as context:
        context.setattr(Path, "rename", denied)
        result = deliver()
    assert secret.read_text() == "keep"
    assert not other.exists()
    assert any("cannot move local data" in row["reason"] for row in result["retained"])
    removed_rows = ops.cleanup(root, all_delivered=True)["removed"]
    assert isinstance(removed_rows, list)
    [removed] = removed_rows
    assert (Path(removed["saved"]["path"]) / secret.name).read_text() == "keep"


def test_cleanup_keeps_both_versions_when_a_saved_name_is_reused(repository, monkeypatch):
    root, _ = repository
    (root / ".git/info/exclude").write_text("*.local\n")
    [member], deliver = delivery_round(root, "rewritten")
    private = member / "data.local"
    private.write_text("original")
    rename = Path.rename

    def rewrite(path, target):
        result = rename(path, target)
        if path == private:
            private.write_text("replacement")
            (member / "seed.txt").write_text("edited during removal")
        return result

    with monkeypatch.context() as context:
        context.setattr(Path, "rename", rewrite)
        result = deliver()
    [retained] = result["retained"]
    assert "changed during cleanup" in retained["reason"]
    assert (member / "seed.txt").read_text() == "edited during removal"
    assert private.read_text() == "replacement"
    original = Path(retained["saved"]["path"])
    assert (original / private.name).read_text() == "original"

    (member / "seed.txt").write_text(git_output(member, "show", "HEAD:seed.txt", strip=False))
    rows = ops.cleanup(root, branch="change/rewritten")["removed"]
    assert isinstance(rows, list)
    [removed] = rows
    assert removed["previous_saved"] == [retained["saved"]]
    assert (original / private.name).read_text() == "original"
    current = Path(removed["saved"]["path"])
    assert current != original
    assert (current / private.name).read_text() == "replacement"
    assert not member.exists()


@pytest.mark.parametrize("obstruction", ["late-pipe", "nested-pipe", "git-lock"])
def test_cleanup_restores_the_checkout_if_isolation_cannot_finish(
    repository, monkeypatch, obstruction
):
    root, _ = repository
    (root / ".git/info/exclude").write_text("*.local\n")
    [member], deliver = delivery_round(root, "isolated")
    lock = Path(git_output(member, "rev-parse", "--absolute-git-dir")) / "locked"
    rename = Path.rename
    pipe = Path(".agents/late.local" if obstruction == "nested-pipe" else "late.local")

    def obstruct(path, target):
        result = rename(path, target)
        if path == member:
            if obstruction == "git-lock":
                lock.write_text("another process needs this checkout")
            else:
                os.mkfifo(target / pipe)
        return result

    with monkeypatch.context() as context:
        context.setattr(Path, "rename", obstruct)
        result = deliver()
    [retained] = result["retained"]
    assert retained["branch"] == "change/isolated"
    assert (member / "isolated.txt").is_file()
    assert git_output(member, "branch", "--show-current") == "change/isolated"
    if obstruction == "git-lock":
        assert "locked" in retained["reason"]
        lock.unlink()
    else:
        assert f"FIFO {pipe}" in retained["reason"]
        (member / pipe).unlink()
    assert removed_outcomes(ops.cleanup(root, all_delivered=True)["removed"]) == {
        "change/isolated": "delivered"
    }


def test_cleanup_keeps_synchronized_and_unadmitted_work(repository):
    root, _ = repository
    waiting = opened(root, "change/waiting")
    [member], deliver = delivery_round(root, "landed")
    git_output(root, "worktree", "lock", str(member))
    alias = opened(root, "batch/alias")
    git_output(alias, "merge", "--ff-only", "batch/landed")
    deliver()
    assert alias.exists()
    git_output(root, "worktree", "unlock", str(member))
    ops.workspace_sync(waiting, message=operation_message())
    (root / ".git/info/exclude").write_text("*.local\n")
    (waiting / "notes.local").write_text("still in use")
    git_output(root, "branch", "change/unadmitted", "HEAD")

    result = ops.cleanup(root, all_delivered=True)

    assert removed_outcomes(result["removed"]) == {"change/landed": "delivered"}
    assert (waiting / "notes.local").read_text() == "still in use"
    assert git_output(root, "rev-parse", "change/unadmitted") == git_output(
        root, "rev-parse", "HEAD"
    )
    retained = result["retained"]
    assert isinstance(retained, list)
    assert {row["branch"] for row in retained} == {
        "batch/alias",
        "change/waiting",
        "change/unadmitted",
    }


def test_cleanup_isolates_locked_missing_and_damaged_workspaces(repository):
    root, _ = repository
    (locked, damaged, missing, good), deliver = delivery_round(
        root, "locked", "damaged", "missing", "good"
    )
    git_output(root, "worktree", "lock", "--reason", "keep", str(locked))
    git_output(root, "worktree", "lock", str(damaged))
    shutil.rmtree(missing)
    delivered = deliver()
    assert delivered["status"] == "cleaned" and not good.exists()
    git_output(root, "worktree", "unlock", str(damaged))
    ops.record_path(state_root(root), "change/damaged").write_text("{")
    manual = root.parent / "scratch checkout"
    git_output(root, "worktree", "add", "-b", "feature/manual", str(manual))
    shutil.rmtree(manual)

    result = ops.cleanup(root, all_delivered=True)

    assert result["status"] == "cleaned"
    assert not good.exists() and locked.exists() and damaged.exists()
    retained = result["retained"]
    assert isinstance(retained, list)
    kept = {row["branch"]: row for row in retained}
    assert "locked" in kept["change/locked"]["reason"]
    assert "unreadable" in kept["change/damaged"]["reason"]
    for branch, folder in [("feature/manual", manual), ("change/missing", missing)]:
        assert str(folder) in kept[branch]["worktree"]
        assert "git worktree prune" in kept[branch]["reason"]
    git_output(root, "worktree", "unlock", str(locked))
    assert removed_outcomes(ops.cleanup(root, all_delivered=True)["removed"]) == {
        "change/locked": "delivered"
    }


def test_cleanup_reports_a_missing_detached_checkout_without_adopting_it(repository):
    root, _ = repository
    detached = root.parent / "detached"
    git_output(root, "worktree", "add", "--detach", str(detached))
    shutil.rmtree(detached)

    result = ops.cleanup(root, all_delivered=True)

    assert result["removed"] == []
    rows = result["retained"]
    assert isinstance(rows, list)
    [retained] = rows
    assert retained["branch"] is None
    assert retained["worktree"] == str(detached)
    assert "git worktree prune --dry-run" in retained["reason"]


def test_cleanup_refuses_a_redirected_storage_root(repository):
    root, _ = repository
    (root / ".git/info/exclude").write_text("*.local\n")
    [member], deliver = delivery_round(root, "redirected")
    private = member / "file.local"
    private.write_text("private")
    outside = root.parent / "outside"
    outside.mkdir()
    storage = state_root(root) / "saved"
    storage.symlink_to(outside, target_is_directory=True)

    result = deliver()

    assert result["status"] == "cleaned"
    retained = result["retained"]
    assert len(retained) == 2
    assert any(row["branch"] == "change/redirected" for row in retained)
    assert any(row["branch"].startswith("batch/") for row in retained)
    assert all("private directory" in row["reason"] for row in retained)
    assert private.read_text() == "private"
    assert not list(outside.iterdir())
    storage.unlink()
    rows = ops.cleanup(root, branch="change/redirected")["removed"]
    assert isinstance(rows, list)
    [removed] = rows
    assert (Path(removed["saved"]["path"]) / private.name).read_text() == "private"


def test_cleanup_refuses_a_damaged_recovery_key_without_following_it(repository, monkeypatch):
    root, _ = repository
    (root / ".git/info/exclude").write_text("*.local\n")
    [member], deliver = delivery_round(root, "damaged-key")
    private = member / "data.local"
    private.write_text("keep")
    rename = Path.rename

    def stop_before_move(path, target):
        if path == private:
            raise KeyboardInterrupt
        return rename(path, target)

    with monkeypatch.context() as context:
        context.setattr(Path, "rename", stop_before_move)
        with pytest.raises(KeyboardInterrupt):
            deliver()
    [intent] = (state_root(root) / "cleanup").glob("*.json")
    original = intent.read_text()
    intent.write_text(json.dumps({**json.loads(original), "key": "../elsewhere"}))

    result = ops.cleanup(root, branch="change/damaged-key")
    assert result["removed"] == []
    rows = result["retained"]
    assert isinstance(rows, list)
    [retained] = rows
    assert "cleanup intent" in retained["reason"]
    assert "storage key" in retained["diagnostic"]
    assert private.read_text() == "keep"

    intent.write_text(original)
    rows = ops.cleanup(root, branch="change/damaged-key")["removed"]
    assert isinstance(rows, list)
    [removed] = rows
    assert (Path(removed["saved"]["path"]) / private.name).read_text() == "keep"


def test_cleanup_detects_hidden_edits(repository):
    root, _ = repository
    (cfg, assumed, skipped, clean), deliver = delivery_round(
        root, "cfg", "assumed", "skipped", "clean"
    )
    git_output(root, "config", "status.showUntrackedFiles", "no")
    (cfg / "notes").write_text("untracked")
    for member, option in [(assumed, "--assume-unchanged"), (skipped, "--skip-worktree")]:
        git_output(member, "update-index", option, "seed.txt")
        (member / "seed.txt").write_text(option)
    for member in (cfg, assumed, skipped):
        assert not git_output(member, "status", "--porcelain")

    result = deliver()

    assert not clean.exists()
    retained = result["retained"]
    assert isinstance(retained, list)
    assert {row["branch"]: row["reason"] for row in retained} == {
        "change/cfg": "dirty",
        "change/assumed": "dirty",
        "change/skipped": "dirty",
    }
    assert (cfg / "notes").read_text() == "untracked"
    for member in (assumed, skipped):
        assert (member / "seed.txt").read_text().startswith("--")
        assert git_output(member, "ls-files", "-v", "seed.txt")[0] in ("h", "S")


def test_cleanup_preserves_protected_fresh_dirty_and_unmerged_workspaces(repository):
    root, _ = repository
    (delivered, dirty), deliver = delivery_round(root, "delivered", "dirty")
    for member in (delivered, dirty):
        git_output(root, "worktree", "lock", str(member))
    deliver()
    for member in (delivered, dirty):
        git_output(root, "worktree", "unlock", str(member))
    (dirty / "untracked.txt").write_text("keep")
    advanced = opened(root, "plan/advanced")
    commit_file(advanced, "advanced.txt")
    fresh = opened(root, "plan/fresh")
    result = ops.cleanup(root, all_delivered=True)
    assert removed_outcomes(result["removed"]) == {"change/delivered": "delivered"}
    retained = result["retained"]
    assert isinstance(retained, list)
    reasons = {row["branch"]: row["reason"] for row in retained}
    assert reasons == {
        "change/dirty": "dirty",
        "plan/advanced": "not_contained",
        "plan/fresh": "fresh_workspace",
    }
    assert all(path.exists() for path in (root, dirty, advanced, fresh))


@pytest.mark.parametrize("staged", [False, True])
def test_explicit_discard_never_discards_staged_work(repository, staged):
    root, _ = repository
    [member], deliver = delivery_round(root, "discard")
    git_output(root, "worktree", "lock", str(member))
    deliver()
    git_output(root, "worktree", "unlock", str(member))
    (member / "discard.txt").write_text("uncommitted")
    (root / ".git/info/exclude").write_text("*.local\n")
    (member / "keep.local").write_text("ignored")
    if staged:
        git_output(member, "add", "discard.txt")
    result = ops.cleanup(root, worktree=member, discard=True)
    if staged:
        retained = result["retained"]
        assert isinstance(retained, list)
        assert retained[0]["reason"] == "staged"
        assert member.exists()
    else:
        assert removed_outcomes(result["removed"]) == {"change/discard": "delivered"}
        removed = result["removed"]
        assert isinstance(removed, list)
        assert (Path(removed[0]["saved"]["path"]) / "keep.local").read_text() == "ignored"
        assert not member.exists()


def test_explicit_protection_retains_even_delivered_residue(repository):
    root, _ = repository
    member = opened(root, "plan/protected")
    commit_file(member, "own.txt")
    publish_member(root, member)
    result = ops.cleanup(root, worktree=member, protected_worktrees=(member,))
    retained = result["retained"]
    assert isinstance(retained, list)
    assert retained[0]["reason"] == "protected"
    assert member.exists()


def test_sync_does_not_claim_siblings_package_or_charge_its_unchanged_paths(repository):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    sibling = opened(root, "plan/sibling")
    approve_change(sibling, "sibling")
    git_output(sibling, "add", ".")
    git_output(sibling, "commit", "-m", "approve sibling")
    commit_file(sibling, "sibling.txt")
    lifecycle.validate(sibling, "member")
    batch = Path(str(ops.open_workspace(root, "batch/test", base, kind="batch")["worktree"]))
    lifecycle.admit(batch, (sibling,), messages=operation_messages(1))
    member = opened(root, "plan/dependent")
    approve_change(member, "dependent")
    git_output(member, "add", ".")
    git_output(member, "commit", "-m", "approve dependent")
    commit_file(member, "own.txt")
    ops.workspace_sync(member, batch, message=operation_message())
    result = lifecycle.validate(member, "member")
    assert result["status"] == "ready"
    changed = lifecycle.explain_ready(member)["files"]
    assert isinstance(changed, tuple)
    assert set(changed) == {
        "own.txt",
        "changes/dependent/change.toml",
    }


def test_batch_continuation_validates_staged_repair_before_committing(repository):
    root, _ = repository
    manifest = root / "signetum.toml"
    check = [
        sys.executable,
        "-c",
        "from pathlib import Path; import sys; "
        "sys.exit(1 if Path('seed.txt').read_text() == 'bad' else 0)",
    ]
    manifest.write_text(
        manifest.read_text().replace('command = ["true"]', "command = " + json.dumps(check))
    )
    git_output(root, "commit", "-am", "declare observable resolution contract")
    base = git_output(root, "rev-parse", "HEAD")
    left, right = opened(root, "plan/left"), opened(root, "plan/right")
    commit_approval(left, "left")
    commit_approval(right, "right")
    commit_file(left, "seed.txt", "left")
    commit_file(right, "seed.txt", "right")
    lifecycle.validate(left, "member")
    lifecycle.validate(right, "member")
    batch = Path(str(ops.open_workspace(root, "batch/test", base, kind="batch")["worktree"]))
    lifecycle.admit(batch, (left,), messages=operation_messages(1))
    with pytest.raises(MergeConflict):
        lifecycle.admit(batch, (right,), messages=operation_messages(1))
    before = git_output(batch, "rev-parse", "HEAD")
    (batch / "seed.txt").write_text("bad")
    git_output(batch, "add", "seed.txt")
    with pytest.raises(lifecycle.ValidationExecutionError):
        lifecycle.continue_batch(batch)
    assert git_output(batch, "rev-parse", "HEAD") == before
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode == 0
    (batch / "seed.txt").write_text("good")
    git_output(batch, "add", "seed.txt")
    result = lifecycle.continue_batch(batch)
    assert result["batch_commit"] == git_output(batch, "rev-parse", "HEAD")
    assert (batch / "seed.txt").read_text() == "good"
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode != 0


def test_failed_admission_preparation_keeps_merge_for_supported_retry(repository):
    root, state = repository
    base = git_output(root, "rev-parse", "HEAD")
    member = opened(root, "plan/example")
    commit_approval(member, "example")
    commit_file(member, "own.txt")
    lifecycle.validate(member, "member")
    batch = Path(str(ops.open_workspace(root, "batch/test", base, kind="batch")["worktree"]))
    (state / "fail").touch()
    with pytest.raises(InfrastructureError) as refusal:
        lifecycle.admit(batch, (member,), messages=operation_messages(1))
    assert "batch-admit" in refusal.value.expected
    assert "--batch" in refusal.value.expected
    assert str(batch) in refusal.value.expected
    merged = git_output(batch, "rev-parse", "HEAD")
    assert (batch / "own.txt").is_file()
    (state / "fail").unlink()
    retried = lifecycle.admit(batch, (member,), messages=operation_messages(1))
    assert git_output(batch, "rev-parse", "HEAD") == merged
    assert retried["admitted"] == []
    unchanged = retried["unchanged"]
    assert isinstance(unchanged, list)
    assert unchanged[0]["original"] == git_output(member, "rev-parse", "HEAD")


def test_failed_ready_preparation_names_its_commit_and_command_not_the_removed_checkout(
    repository, monkeypatch
):
    root, state = repository
    member = opened(root, "plan/example")
    commit_approval(member, "example")
    tip = commit_file(member, "own.txt")
    checkouts: list[str] = []
    create = lifecycle.tempfile.mkdtemp

    def observed(*args, **kwargs):
        checkouts.append(create(*args, **kwargs))
        return checkouts[-1]

    monkeypatch.setattr(lifecycle.tempfile, "mkdtemp", observed)
    (state / "fail").touch()
    with pytest.raises(InfrastructureError) as refusal:
        lifecycle.validate(member, "member")
    reported = f"{refusal.value}\n{refusal.value.expected}"
    assert tip in str(refusal.value)
    assert tip in refusal.value.expected
    assert str(state) in refusal.value.expected
    assert checkouts
    assert all(not Path(path).exists() and path not in reported for path in checkouts)
    (state / "fail").unlink()
    assert lifecycle.validate(member, "member")["status"] == "ready"


def test_validated_delivery_keeps_active_runtime_until_cleanup_from_another_checkout(
    repository, monkeypatch
):
    root, _ = repository
    monkeypatch.setattr(ops, "install_commit_check", install_commit_check)
    base = git_output(root, "rev-parse", "HEAD")
    member = opened(root, "plan/example")
    commit_approval(member, "example")
    commit_file(member, "own.txt")
    lifecycle.validate(member, "member")
    opened_batch = lifecycle.batch_open(
        root,
        (member,),
        actor="Owner",
        source="Owner authorized the fixture batch",
        messages=operation_messages(1),
    )
    batch = Path(str(opened_batch["worktree"]))
    assert git_output(batch, "symbolic-ref", "--short", "HEAD") == "batch/example"
    assert not (batch / "changes/batch-example").exists()
    authorization = read_record(state_root(batch), "batch/example").authorization
    assert git_output(batch, "status", "--porcelain") == ""
    assert opened_batch["commit_check"] == {
        "status": "active",
        "hook": str(root / ".git/hooks/reference-transaction"),
        "shim": {"path": str(_shim(root)), "status": "intact", "version": commit_check.__version__},
    }
    retried = lifecycle.batch_open(
        root,
        (member,),
        actor="Owner",
        source="Owner authorized the fixture batch",
        messages=operation_messages(1),
    )
    assert retried["worktree"] == str(batch)
    assert read_record(state_root(batch), "batch/example").authorization == authorization
    commit_file(batch, "combination.txt")
    final = lifecycle.validate(batch, "final")
    tip = final["source"]
    assert isinstance(tip, str)
    with monkeypatch.context() as context:
        context.setattr(ops, "__file__", str(member / "active-runtime.py"))
        result = lifecycle.batch_deliver(batch, root, base, tip, message=operation_message())
        cleaned = result["cleanup"]
        assert isinstance(cleaned, dict)
    delivered = git_output(root, "rev-parse", "HEAD")
    assert result["remote"] == delivered
    assert git_output(root, "show", "-s", "--format=%P", delivered).split() == [base, tip]
    assert (root / "own.txt").is_file()
    assert not (root / "changes/batch-example").exists()
    assert member.exists()
    assert not batch.exists()
    assert root.exists()
    assert cleaned["retained"] == [
        {"branch": "plan/example", "worktree": str(member), "reason": "active_runtime"}
    ]
    cleaned = ops.cleanup(root, worktree=member)
    assert removed_outcomes(cleaned["removed"]) == {"plan/example": "delivered"}
    assert not member.exists()


def test_batch_open_prepares_admitted_source_when_delivery_has_no_prepare_gate(repository):
    root, state = repository
    manifest = root / "signetum.toml"
    current = manifest.read_text()
    old = current[: current.index("[[validation.gates]]")]
    old += '[[validation.gates]]\nname="member"\nshards=["test:check"]\n'
    old += '[[validation.gates]]\nname="final"\nshards=["test:check"]\n'
    manifest.write_text(old)
    policy = root / ".agents/signetum/repo.yaml"
    policy.write_text("delivery:\n  branch: main\n  state: .signetum/delivery\n")
    git_output(root, "commit", "-am", "retain an older delivery configuration")
    git_output(root, "push", "origin", "main")
    base = git_output(root, "rev-parse", "HEAD")
    member = root.parent / "protocol-member"
    git_output(root, "worktree", "add", "-b", "plan/protocol-upgrade", str(member), base)
    ops.write_record(
        ops.state_root(root), ops.WorkspaceRecord(1, "plan/protocol-upgrade", base, "member")
    )
    commit_approval(member)
    (member / "signetum.toml").write_text(current)
    (member / ".agents/signetum/repo.yaml").write_text("delivery:\n  branch: main\n")
    git_output(member, "commit", "-am", "migrate approved protocol configuration")
    commit_file(member, "implementation.txt")
    lifecycle.validate(member, "member")
    pending = ops.open_workspace(
        member,
        "batch/protocol-upgrade",
        base,
        kind="batch",
        members=("plan/protocol-upgrade",),
        authorization=ops.BatchAuthorization(
            "Owner",
            "Owner authorized the fixture batch",
            "2026-11-09T00:00:00+00:00",
            ("plan/protocol-upgrade",),
        ),
    )
    preparation = pending["preparation"]
    assert isinstance(preparation, dict) and preparation["status"] == "pending_admission"
    opened_batch = lifecycle.batch_open(
        member,
        (member,),
        actor="Owner",
        source="Owner authorized the fixture batch",
        messages=operation_messages(1),
    )
    assert (
        read_record(
            state_root(Path(str(opened_batch["worktree"]))), "batch/protocol-upgrade"
        ).engine
        is None
    )
    preparation = opened_batch["preparation"]
    static = opened_batch["static"]
    assert isinstance(preparation, dict) and preparation["status"] == "prepared"
    assert isinstance(static, dict) and static["executed"] == ["test:check"]
    assert (state / "attempts").read_text() == "2"
    assert git_output(root, "rev-parse", "HEAD") == base


@pytest.mark.parametrize("obstruction", ["root-link", "target-link", "occupied"])
def test_open_refuses_unsafe_managed_destinations_before_creation(repository, obstruction):
    root, state = repository
    target = workspace_destination(root, "plan/unsafe")
    outside = root.parent / "outside-managed"
    outside.mkdir()
    if obstruction == "root-link":
        target.parent.symlink_to(outside, target_is_directory=True)
    else:
        target.parent.mkdir(exist_ok=True)
        if obstruction == "target-link":
            target.symlink_to(outside, target_is_directory=True)
        else:
            target.mkdir()
            (target / "user-file").write_text("retain")
    before = git_output(root, "worktree", "list", "--porcelain")
    with pytest.raises((AdmissionError, ops.WorkspaceError), match=r"escape|inside|exists"):
        ops.workspace_open(root, "plan/unsafe", "HEAD")
    assert git_output(root, "worktree", "list", "--porcelain") == before
    assert not (state / "attempts").exists()
    if obstruction == "occupied":
        assert (target / "user-file").read_text() == "retain"


@pytest.mark.parametrize("landing", ["cherry-pick", "squash"])
def test_cleanup_keeps_a_workspace_whose_content_reached_delivery(repository, landing):
    root, _ = repository
    member = opened(root, "plan/landed")
    first = commit_file(member, "first.txt", "one\n")
    second = commit_file(member, "second.txt", "two\n")
    pending = opened(root, "plan/pending")
    commit_file(pending, "pending.txt")
    if landing == "cherry-pick":
        land(root, first, second)
        # A later delivery edit defeats the tree comparison; patch identity remains.
        commit_file(root, "first.txt", "edited after landing\n")
    else:
        (root / "first.txt").write_text("one\n")
        git_output(root, "add", "first.txt")
        commit_file(root, "second.txt", "two\n")
    git_output(root, "push", "origin", "main")

    result = ops.cleanup(root, all_delivered=True)

    assert result["removed"] == []
    proof = ops.content_proof(root, second, git_output(root, "rev-parse", "HEAD"))
    assert proof is not None and proof["outcome"] == "contained"
    if landing == "cherry-pick":
        assert proof["proof"] == "patch"
        assert proof["commits"] == sorted((first, second))
    else:
        assert proof["proof"] == "tree"
        assert proof["paths"] == ["first.txt", "second.txt"]
    retained = result["retained"]
    assert isinstance(retained, list)
    assert {row["branch"]: row["reason"] for row in retained} == {
        "plan/landed": "not_delivered",
        "plan/pending": "not_contained",
    }
    assert member.exists() and pending.exists()
    assert not list((state_root(root) / "retired").rglob("*.json"))


@pytest.mark.parametrize("own_content", [False, True])
def test_cleanup_keeps_a_batch_whose_member_landed_through_another_batch(repository, own_content):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    member = opened(root, "plan/shared")
    commit_file(member, "shared.txt")
    batch = Path(str(ops.open_workspace(root, "batch/superseded", base, kind="batch")["worktree"]))
    git_output(batch, "merge", "--no-ff", "--no-commit", "plan/shared")
    if own_content:
        # A resolution of the merge's own is content outside every commit.
        (batch / "resolution.txt").write_text("only in this merge")
        git_output(batch, "add", "resolution.txt")
    git_output(batch, "commit", "-m", "admit plan/shared")
    publish_member(root, member)

    result = ops.cleanup(root, all_delivered=True)

    assert result["removed"] == []
    retained = result["retained"]
    assert isinstance(retained, list)
    assert {row["branch"]: row["reason"] for row in retained} == {
        "plan/shared": "not_delivered",
        "batch/superseded": "not_contained" if own_content else "not_delivered",
    }
    assert member.exists() and batch.exists()


@pytest.mark.parametrize("change", ["untracked", "modified"])
def test_cleanup_never_removes_a_contained_workspace_with_uncommitted_work(repository, change):
    root, _ = repository
    member = opened(root, "plan/unfinished")
    land(root, commit_file(member, "own.txt"))
    if change == "untracked":
        (member / "notes.txt").write_text("keep")
    else:
        (member / "own.txt").write_text("keep")

    result = ops.cleanup(root, all_delivered=True)

    assert result["removed"] == []
    assert result["retained"] == [
        {"branch": "plan/unfinished", "worktree": str(member), "reason": "dirty"}
    ]
    assert member.exists()
    with pytest.raises(AdmissionError, match="--discard requires one selected"):
        ops.cleanup(root, all_delivered=True, discard=True)


def test_abandonment_requires_the_owners_confirmation_of_the_exact_tip(
    repository, monkeypatch, capsys
):
    root, _ = repository
    member = opened(root, "plan/abandoned")
    tip = commit_file(member, "own.txt")
    owner = {"actor": "Owner", "source": "Owner chat 2026-11-04", "reason": "Superseded idea."}

    def abandon(worktree, expected, **override):
        fields = {**owner, **override}
        return ops.workspace_abandon(
            root,
            worktree,
            expected,
            actor=fields["actor"],
            source=fields["source"],
            reason=fields["reason"],
        )

    for missing in owner:
        with pytest.raises(AdmissionError, match=f"--{missing}"):
            abandon(member, tip, **{missing: " "})
    with pytest.raises(AdmissionError, match="full commit"):
        abandon(member, tip[:12])
    with pytest.raises(AdmissionError, match="confirmed tip"):
        abandon(member, git_output(root, "rev-parse", "HEAD"))
    (member / "notes.txt").write_text("uncommitted")
    with pytest.raises(AdmissionError, match="dirty"):
        abandon(member, tip)
    (member / "notes.txt").unlink()
    contained = opened(root, "plan/contained")
    landed = commit_file(contained, "landed.txt")
    land(root, landed)
    assert abandon(contained, landed)["status"] == "abandoned"
    assert member.exists() and not contained.exists()

    unrelated = root.parent / "unrelated"
    unrelated.mkdir()
    git_output(unrelated, "init", "-b", "main")
    monkeypatch.chdir(unrelated)
    capsys.readouterr()
    arguments = ["workspace-abandon", str(member), tip]
    for name, value in owner.items():
        arguments += [f"--{name}", value]

    assert maintenance.main(arguments) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["outcome"] == "abandoned"
    assert not member.exists()
    assert run_git(root, "rev-parse", "--verify", "refs/heads/plan/abandoned").returncode
    retirement = json.loads(Path(str(result["retirement"])).read_text())
    assert retirement["outcome"] == "abandoned"
    assert retirement["tip"] == tip
    assert retirement["reason"] == "Superseded idea."
    assert retirement["authorization"]["actor"] == "Owner"
    assert retirement["authorization"]["source"] == "Owner chat 2026-11-04"
    assert retirement["record"]["kind"] == "member"


def _owner_abandon(root, member, tip, **extra):
    return ops.workspace_abandon(
        root,
        member,
        tip,
        actor="Owner",
        source="Owner chat 2026-11-19",
        reason="Superseded merge.",
        **extra,
    )


def test_abandon_with_discard_aborts_an_open_merge_and_retires_its_pending_record(
    repository, monkeypatch
):
    root, _ = repository
    member = opened(root, "plan/merging")
    tip = commit_file(member, "own.txt")
    commit_file(root, "sibling.txt")
    git_output(root, "push", "origin", "main")
    project_message_hook(root)
    # An earlier engine started the merge before checking the message: open merge, pending record.
    with monkeypatch.context() as earlier:
        earlier_engine(earlier)
        with pytest.raises(OperationFailed):
            ops.workspace_sync(member, message=operation_message())
    assert len(pending_records(member)) == 1

    with pytest.raises(AdmissionError, match="git_operation"):
        _owner_abandon(root, member, tip)
    assert member.exists()

    result = _owner_abandon(root, member, tip, discard=True)

    assert not member.exists()
    assert pending_records(root) == []
    retirement = json.loads(Path(str(result["retirement"])).read_text())
    assert [item["kind"] for item in retirement["retired_operations"]] == ["member-sync"]
    assert retirement["outcome"] == "abandoned"


def _pending_intent(root, branch, *, sync_kind="delivery"):
    tip = git_output(root, "rev-parse", branch)
    source = git_output(root, "rev-parse", "HEAD")
    base = git_output(root, "merge-base", branch, "HEAD")
    return OperationIntent(
        kind="member-sync",
        branch=branch,
        before=tip,
        source=source,
        base=base,
        message=VALID,
        attested_base=base,
        parents=(tip, source),
        sync_kind=sync_kind,
    )


def test_branch_abandon_retires_pending_records_and_a_new_operation_proceeds(repository):
    root, _ = repository
    member = opened(root, "plan/loose")
    tip = commit_file(member, "loose.txt")
    git_output(member, "switch", "--detach")
    commit_file(root, "sibling.txt")
    intent = _pending_intent(root, "plan/loose")
    begin_operation(root, intent)
    assert len(pending_records(root)) == 1

    result = ops.branch_abandon(
        root,
        "plan/loose",
        tip,
        actor="Owner",
        source="Owner chat 2026-11-19",
        reason="Dropped.",
    )

    assert pending_records(root) == []
    retirement = json.loads(Path(str(result["retirement"])).read_text())
    assert len(retirement["retired_operations"]) == 1


def test_pending_intent_of_a_vanished_branch_never_blocks_a_new_operation(repository):
    root, _ = repository
    member = opened(root, "plan/vanished")
    commit_file(member, "own.txt")
    commit_file(root, "sibling.txt")
    begin_operation(root, _pending_intent(root, "plan/vanished"))
    shutil.rmtree(member)
    git_output(root, "worktree", "prune")
    other = _pending_intent(root, "plan/vanished", sync_kind="parent")

    assert begin_operation(root, other)["sync_kind"] == "parent"
    assert len(pending_records(root)) == 1


def test_leftovers_lists_and_removes_only_confirmed_outside_work(repository, monkeypatch, capsys):
    root, _ = repository
    owner: Any = {"actor": "Owner", "source": "Owner chat 2026-11-08", "reason": "Dropped spike."}
    outside = root.parent / "outside-checkout"
    git_output(root, "worktree", "add", "-b", "spike/outside", str(outside))
    outside_tip = commit_file(outside, "spike.txt")
    loose = opened(root, "change/loose")
    loose_tip = commit_file(loose, "loose.txt")
    git_output(loose, "switch", "--detach")
    git_output(root, "branch", "merged/already")  # contained by main: not a leftover
    registered = opened(root, "plan/registered")
    commit_file(registered, "registered.txt")
    monkeypatch.chdir(root)
    capsys.readouterr()

    assert maintenance.main(["leftovers"]) == 0

    listed = json.loads(capsys.readouterr().out)["leftovers"]
    assert {(item["kind"], item.get("branch", item.get("worktree"))) for item in listed} == {
        ("unregistered_checkout", "spike/outside"),
        ("branch_without_checkout", "change/loose"),
        # Its branch is no longer checked out there, so Signetum no longer manages it.
        ("detached_checkout", str(loose)),
    }
    assert all(item["tip"] in item["remove"] for item in listed)
    with pytest.raises(AdmissionError, match="confirmed tip"):
        ops.branch_abandon(root, "change/loose", outside_tip, **owner)
    with pytest.raises(AdmissionError, match="checked out"):
        ops.branch_abandon(root, "spike/outside", outside_tip, **owner)
    assert run_git(root, "rev-parse", "--verify", "refs/heads/change/loose").returncode == 0

    removed = ops.branch_abandon(root, "change/loose", loose_tip, **owner)
    abandoned = ops.workspace_abandon(root, outside, outside_tip, **owner)

    assert run_git(root, "rev-parse", "--verify", "refs/heads/change/loose").returncode
    retirement = json.loads(Path(str(removed["retirement"])).read_text())
    assert retirement["tip"] == loose_tip and retirement["outcome"] == "abandoned"
    assert retirement["authorization"]["source"] == "Owner chat 2026-11-08"
    assert not outside.exists() and abandoned["tip"] == outside_tip
    detached = ops.workspace_abandon(root, loose, loose_tip, **owner)
    assert not loose.exists() and detached["reachable"] is False
    capsys.readouterr()
    assert maintenance.main(["leftovers"]) == 0
    assert json.loads(capsys.readouterr().out)["leftovers"] == []


def _detached(root, name, commit):
    path = root.parent / name
    git_output(root, "worktree", "add", "--detach", str(path), commit)
    return path.resolve()


def _leftovers(root, monkeypatch, capsys):
    monkeypatch.chdir(root)
    capsys.readouterr()
    assert maintenance.main(["leftovers"]) == 0
    listed = json.loads(capsys.readouterr().out)["leftovers"]
    return {Path(item["worktree"]): item for item in listed if "worktree" in item}


def _abandon_detached(root, checkout, tip, **extra):
    return ops.workspace_abandon(
        root,
        checkout,
        tip,
        actor="Owner",
        source="Owner chat 2026-12-03",
        reason="Source snapshot no longer needed.",
        **extra,
    )


def _with_submodule(root, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    git_output(library, "init", "-b", "main")
    git_output(library, "config", "user.name", "Library")
    git_output(library, "config", "user.email", "library@example.invalid")
    commit_file(library, "library.txt")
    allow = ("-c", "protocol.file.allow=always")
    git_output(root, *allow, "submodule", "add", str(library), "library")
    git_output(root, "commit", "-m", "add library")
    return git_output(root, "rev-parse", "HEAD")


def _populate(checkout):
    git_output(checkout, "-c", "protocol.file.allow=always", "submodule", "update", "--init")
    library = checkout / "library"
    git_output(library, "config", "user.name", "Library")
    git_output(library, "config", "user.email", "library@example.invalid")
    return library


def test_leftovers_lists_detached_checkouts_with_reachability_and_cleanliness(
    repository, monkeypatch, capsys
):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    clean = _detached(root, "snapshot-clean", base)
    dirty = _detached(root, "snapshot-dirty", base)
    (dirty / "notes.txt").write_text("uncommitted")
    moved = _detached(root, "snapshot-moved", base)
    experiment = commit_file(moved, "experiment.txt")
    temporary = _detached(root, "signetum-ready-fixture/tree", base)
    opened(root, "plan/registered")

    rows = _leftovers(root, monkeypatch, capsys)

    assert set(rows) == {clean, dirty, moved, temporary}
    snapshot = rows[clean]
    assert (snapshot["kind"], snapshot["tip"]) == ("detached_checkout", base)
    assert snapshot["reachable"] is True and snapshot["clean"] is True
    assert "warning" not in snapshot
    assert snapshot["remove"].startswith(f"maintenance workspace-abandon {clean} {base} ")
    assert rows[dirty]["clean"] is False and rows[dirty]["state"] == "dirty"
    assert rows[moved]["tip"] == experiment
    assert rows[moved]["reachable"] is False and rows[moved]["warning"]
    assert rows[moved]["clean"] is True
    assert rows[temporary]["kind"] == "operation_checkout" and rows[temporary]["note"]


def test_detached_checkout_abandonment_requires_the_confirmed_head(repository, monkeypatch, capsys):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    snapshot = _detached(root, "snapshot", base)
    experiment = commit_file(snapshot, "experiment.txt")

    with pytest.raises(AdmissionError, match="confirmed tip"):
        _abandon_detached(root, snapshot, base)
    (snapshot / "notes.txt").write_text("uncommitted")
    with pytest.raises(AdmissionError, match="dirty"):
        _abandon_detached(root, snapshot, experiment)
    git_output(snapshot, "add", "notes.txt")
    with pytest.raises(AdmissionError, match="staged"):
        _abandon_detached(root, snapshot, experiment, discard=True)
    git_output(snapshot, "rm", "--cached", "--quiet", "notes.txt")
    assert snapshot.exists()

    unrelated = root.parent / "unrelated"
    unrelated.mkdir()
    git_output(unrelated, "init", "-b", "main")
    monkeypatch.chdir(unrelated)
    capsys.readouterr()
    arguments = ["workspace-abandon", str(snapshot), experiment, "--discard"]
    arguments += ["--actor", "Owner", "--source", "Owner chat 2026-12-03"]
    arguments += ["--reason", "Source snapshot no longer needed."]
    assert maintenance.main(arguments) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["outcome"] == "abandoned" and result["tip"] == experiment
    assert result["reachable"] is False and result["warning"]
    assert not snapshot.exists()
    assert str(snapshot) not in git_output(root, "worktree", "list", "--porcelain")
    retirement = json.loads(Path(str(result["retirement"])).read_text())
    assert retirement["kind"] == "detached_checkout" and retirement["branch"] is None
    assert retirement["tip"] == experiment and retirement["worktree"] == str(snapshot)
    assert retirement["reachable"] is False and retirement["warning"]
    assert retirement["reason"] == "Source snapshot no longer needed."
    assert retirement["authorization"]["actor"] == "Owner"
    assert retirement["authorization"]["source"] == "Owner chat 2026-12-03"
    # The commit stays recoverable by the id the record keeps while Git retains it.
    assert git_output(root, "cat-file", "-t", experiment) == "commit"


def test_detached_checkout_with_submodules_is_removed_only_without_unkept_work(
    repository, tmp_path, monkeypatch, capsys
):
    root, _ = repository
    head = _with_submodule(root, tmp_path)
    snapshot = _detached(root, "snapshot-library", head)
    library = _populate(snapshot)

    assert _leftovers(root, monkeypatch, capsys)[snapshot]["clean"] is True
    (library / "scratch.txt").write_text("untracked inside the submodule")
    assert _leftovers(root, monkeypatch, capsys)[snapshot]["state"] == "dirty"
    with pytest.raises(AdmissionError, match="dirty"):
        _abandon_detached(root, snapshot, head)
    (library / "scratch.txt").unlink()
    commit_file(library, "local.txt")
    git_output(library, "branch", "local-work")
    git_output(library, "checkout", "--quiet", "--detach", "HEAD~1")
    assert _leftovers(root, monkeypatch, capsys)[snapshot]["state"] == "submodule_commits"
    with pytest.raises(AdmissionError, match="submodule_commits"):
        _abandon_detached(root, snapshot, head, discard=True)
    assert snapshot.exists()
    git_output(library, "branch", "-D", "local-work")

    result = _abandon_detached(root, snapshot, head)

    assert result["reachable"] is True and "warning" not in result
    assert not snapshot.exists()
    assert str(snapshot) not in git_output(root, "worktree", "list", "--porcelain")
    assert json.loads(Path(str(result["retirement"])).read_text())["tip"] == head
    assert snapshot not in _leftovers(root, monkeypatch, capsys)


def test_delivery_sweeps_every_workspace_that_proves_its_outcome(repository):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    sibling = opened(root, "plan/sibling")
    landed = commit_file(sibling, "sibling.txt")
    pending = opened(root, "plan/pending")
    commit_file(pending, "pending.txt")
    fresh = opened(root, "plan/fresh")
    member = opened(root, "plan/example")
    commit_approval(member, "example")
    git_output(member, "cherry-pick", landed)
    commit_file(member, "own.txt")
    lifecycle.validate(member, "member")
    batch = Path(
        str(
            lifecycle.batch_open(
                root,
                (member,),
                actor="Owner",
                source="Owner authorized the fixture batch",
                messages=operation_messages(1),
            )["worktree"]
        )
    )
    final = lifecycle.validate(batch, "final")
    tip = final["source"]
    assert isinstance(tip, str)

    busy = opened(root, "plan/busy")
    git_output(busy, "cherry-pick", landed)
    dirty = opened(root, "plan/dirty")
    git_output(dirty, "cherry-pick", landed)
    (dirty / "unsaved").write_text("work")
    git_output(root, "branch", "batch/already-gone", base)
    # Hold the fixture checkout until stdin closes.
    with subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        cwd=busy,
        stdin=subprocess.PIPE,
    ):
        result = lifecycle.batch_deliver(batch, root, base, tip, message=operation_message())
    cleaned = result["cleanup"]
    assert isinstance(cleaned, dict) and cleaned["status"] == "cleaned"
    assert not batch.exists() and not member.exists() and sibling.exists()

    assert removed_outcomes(cleaned["removed"], root) == {
        "plan/example": "delivered",
        "batch/example": "delivered",
    }
    retained = cleaned["retained"]
    assert isinstance(retained, list)
    assert {row["branch"]: row["reason"] for row in retained} == {
        "plan/pending": "not_contained",
        "batch/already-gone": "not_delivered",
        "plan/sibling": "not_delivered",
        "plan/fresh": "fresh_workspace",
        "plan/dirty": "dirty",
        "plan/busy": "active_runtime",
    }
    assert pending.exists() and fresh.exists() and busy.exists()
    assert (dirty / "unsaved").read_text() == "work"


def test_status_lists_each_workspace_with_the_outcome_it_proves(repository):
    root, _ = repository
    landed = opened(root, "plan/landed")
    tip = commit_file(landed, "landed.txt")
    pending = opened(root, "plan/pending")
    commit_file(pending, "pending.txt")
    land(root, tip)
    git_output(root, "worktree", "add", "--detach", str(root.parent / "detached"), "HEAD")

    view = workflow_status(root, snapshot(root), source=git_output(root, "rev-parse", "HEAD"))

    assert view["workspaces"] == [
        {
            "branch": "plan/landed",
            "worktree": str(landed),
            "kind": "member",
            "outcome": "contained",
            "reason": None,
        },
        {
            "branch": "plan/pending",
            "worktree": str(pending),
            "kind": "member",
            "outcome": None,
            "reason": "not_contained",
        },
    ]
    assert landed.exists()


PROJECT_HOOK = (
    "#!/bin/sh\n"
    'head -n 1 "$1" | grep -q "^feat: " || { echo "subject must be conventional" >&2; exit 1; }\n'
    'if [ -n "$(git diff --cached --name-only --diff-filter=D)" ] && ! grep -q "^Removes:" "$1"\n'
    'then echo "deletions need a Removes section" >&2; exit 1; fi\n'
)
VALID = "feat: synchronize the member\n"


def project_message_hook(root):
    """A project commit-msg hook that judges the subject and the staged change."""

    hooks = state_root(root) / "project-hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "commit-msg"
    hook.write_text(PROJECT_HOOK)
    hook.chmod(0o755)
    git_output(root, "config", "core.hooksPath", str(hooks))


def earlier_engine(monkeypatch):
    """An engine that checked the message only when Git ran the merge."""

    for module in (ops, operation_records, lifecycle):
        for name in ("require_project_commit_message", "require_project_commit_messages"):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, lambda *_: None)
    monkeypatch.setattr(operation_records, "preflight_merge_message", lambda *_: None)
    monkeypatch.setattr(lifecycle, "preflight_merge_message", lambda *_: None)


def pending_records(root):
    directory = state_root(root) / "operations" / "records"
    return sorted(directory.glob("*.json")) if directory.is_dir() else []


def test_a_refused_message_leaves_nothing_pending_and_a_corrected_retry_works(repository):
    root, _ = repository
    member = opened(root, "plan/message")
    commit_file(member, "own.txt")
    source = commit_file(root, "sibling.txt")
    git_output(root, "push", "origin", "main")
    project_message_hook(root)

    with pytest.raises(AdmissionError, match="conventional"):
        ops.workspace_sync(member, message=operation_message())
    assert pending_records(member) == []
    assert ops.workspace_sync(member, message=VALID)["source"] == source


def test_an_open_merge_the_hook_refused_takes_a_corrected_message(repository, monkeypatch):
    root, _ = repository
    member = opened(root, "plan/stale")
    commit_file(member, "own.txt")
    source = commit_file(root, "sibling.txt")
    git_output(root, "push", "origin", "main")
    project_message_hook(root)
    # An earlier engine recorded intent and started the merge before checking the message.
    with monkeypatch.context() as earlier:
        earlier_engine(earlier)
        with pytest.raises(OperationFailed, match="conventional"):
            ops.workspace_sync(member, message=operation_message())
    assert len(pending_records(member)) == 1
    assert ops.workspace_sync(member, message=VALID)["source"] == source
    assert git_output(member, "status", "--porcelain") == ""


def test_a_merge_that_deletes_files_takes_a_corrected_message_after_the_hook_refuses(repository):
    root, _ = repository
    commit_file(root, "gone.txt")
    git_output(root, "push", "origin", "main")
    member = opened(root, "plan/removal")
    commit_file(member, "own.txt")
    git_output(root, "rm", "gone.txt")
    git_output(root, "commit", "-m", "remove gone.txt")
    git_output(root, "push", "origin", "main")
    project_message_hook(root)

    # The preflight judges the message against the real staged deletion: nothing is left behind.
    with pytest.raises(AdmissionError, match="Removes") as refused:
        ops.workspace_sync(member, message=VALID)
    assert "gone.txt" in refused.value.expected
    assert pending_records(member) == []
    assert run_git(member, "rev-parse", "--verify", "MERGE_HEAD").returncode != 0
    result = ops.workspace_sync(member, message=VALID + "\nRemoves:\n- gone.txt\n")
    assert not (member / "gone.txt").exists()
    assert result["source"] == git_output(member, "rev-parse", "HEAD^2")
    assert git_output(member, "show", "-s", "--format=%s", "HEAD") == "feat: synchronize the member"
    assert git_output(member, "status", "--porcelain") == ""


def _deleting_member(root):
    commit_file(root, "gone.txt")
    git_output(root, "push", "origin", "main")
    sibling = opened(root, "plan/sibling")
    commit_approval(sibling, "sibling")
    git_output(sibling, "rm", "gone.txt")
    git_output(sibling, "commit", "-m", "remove gone.txt")
    lifecycle.validate(sibling, "member")
    return sibling


OWNER = {"actor": "Owner", "source": "Owner authorized the fixture batch"}
REMOVES = "feat: open the batch\n\nRemoves:\n- gone.txt\n"


def test_batch_open_judges_a_deleting_first_admission_before_creating_anything(repository):
    root, _ = repository
    sibling = _deleting_member(root)
    project_message_hook(root)

    with pytest.raises(AdmissionError, match="Removes"):
        lifecycle.batch_open(root, (sibling,), "gone", messages=("feat: open\n",), **OWNER)
    assert git_output(root, "branch", "--list", "batch/gone") == ""
    assert list(root.glob(".worktrees/batch~*")) == []
    assert pending_records(root) == []

    result = lifecycle.batch_open(root, (sibling,), "gone", messages=(REMOVES,), **OWNER)
    assert result["status"] == "opened"


def _stuck_batch(root, sibling, monkeypatch):
    """A batch an earlier engine left with a clean open merge and a pending admission."""

    with monkeypatch.context() as earlier:
        earlier_engine(earlier)
        with pytest.raises((OperationFailed, AdmissionError)):
            lifecycle.batch_open(root, (sibling,), "stuck", messages=("feat: open\n",), **OWNER)
    batch = next(root.glob(".worktrees/batch~*"))
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode == 0
    assert len(pending_records(root)) == 1
    return batch


def test_batch_open_retried_with_a_corrected_message_commits_the_open_merge(
    repository, monkeypatch
):
    root, _ = repository
    sibling = _deleting_member(root)
    project_message_hook(root)
    _stuck_batch(root, sibling, monkeypatch)

    result = lifecycle.batch_open(root, (sibling,), "stuck", messages=(REMOVES,), **OWNER)

    assert result["status"] == "opened"
    assert pending_records(root) == [] or all(
        json.loads(p.read_text())["status"] == "completed" for p in pending_records(root)
    )


def test_batch_continue_takes_a_corrected_message_for_the_open_merge(repository, monkeypatch):
    root, _ = repository
    sibling = _deleting_member(root)
    project_message_hook(root)
    batch = _stuck_batch(root, sibling, monkeypatch)

    result = lifecycle.continue_batch(batch, messages=(REMOVES,))

    assert result["status"] in {"admitted", "continued", "passed"}
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode != 0
    assert (batch / "gone.txt").exists() is False


def test_batch_admit_resumes_a_refused_merge_with_a_corrected_message(repository, monkeypatch):
    root, _ = repository
    sibling = _deleting_member(root)
    project_message_hook(root)
    batch = _stuck_batch(root, sibling, monkeypatch)

    result = lifecycle.admit(batch, (sibling,), messages=(REMOVES,))

    assert result["status"] == "admitted"
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode != 0


def test_an_abandoned_stuck_batch_leaves_no_record_and_its_name_is_reusable(
    repository, monkeypatch
):
    root, _ = repository
    sibling = _deleting_member(root)
    project_message_hook(root)
    batch = _stuck_batch(root, sibling, monkeypatch)
    tip = git_output(batch, "rev-parse", "HEAD")

    _owner_abandon(root, batch, tip, discard=True)

    assert pending_records(root) == []
    result = lifecycle.batch_open(root, (sibling,), "stuck", messages=(REMOVES,), **OWNER)
    assert result["status"] == "opened"


def _batch_ready_member(root):
    sibling = opened(root, "plan/sibling")
    commit_approval(sibling, "sibling")
    commit_file(sibling, "sibling.txt")
    lifecycle.validate(sibling, "member")
    return sibling


def test_batch_open_with_a_refused_message_creates_nothing_and_a_valid_retry_opens(repository):
    root, _ = repository
    sibling = _batch_ready_member(root)
    project_message_hook(root)
    arguments = {"actor": "Owner", "source": "Owner authorized the fixture batch"}

    with pytest.raises(AdmissionError, match="conventional"):
        lifecycle.batch_open(
            root, (sibling,), "hooked", messages=(operation_message(),), **arguments
        )
    assert git_output(root, "branch", "--list", "batch/hooked") == ""
    assert list(root.glob(".worktrees/batch~*")) == []
    assert pending_records(root) == []

    opened_batch = lifecycle.batch_open(root, (sibling,), "hooked", messages=(VALID,), **arguments)
    assert opened_batch["status"] == "opened"


def test_batch_admit_with_a_refused_message_records_nothing_and_a_valid_retry_admits(repository):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    sibling = _batch_ready_member(root)
    batch = Path(str(ops.open_workspace(root, "batch/test", base, kind="batch")["worktree"]))
    project_message_hook(root)

    with pytest.raises(AdmissionError, match="conventional"):
        lifecycle.admit(batch, (sibling,), messages=(operation_message(),))
    assert pending_records(batch) == []
    result = lifecycle.admit(batch, (sibling,), messages=(VALID,))
    assert result["status"] == "admitted"


def test_status_reports_stalled_members_from_local_state_only(repository):
    root, _ = repository
    idle = opened(root, "plan/idle")
    dirty = opened(root, "plan/dirty")
    (dirty / "wip.txt").write_text("unsaved")
    worked = opened(root, "plan/worked")
    commit_file(worked, "worked.txt")
    busy = opened(root, "plan/busy")
    commit_file(busy, "busy.txt")
    (busy / "more.txt").write_text("unsaved")
    now = time.time()

    assert stalled_workspaces(root, "main", now=now) == []
    assert "stalled_workspaces" not in workflow_status(
        root, snapshot(root), source=git_output(root, "rev-parse", "HEAD")
    )

    def reasons(**kwargs):
        rows = stalled_workspaces(root, "main", now=now + 3 * 3600, **kwargs)
        return {row["branch"]: row["reasons"] for row in rows}

    assert reasons() == {
        "plan/idle": ["no_commits_beyond_base"],
        "plan/dirty": ["uncommitted_changes", "no_commits_beyond_base"],
        "plan/busy": ["uncommitted_changes"],
    }
    # A threshold longer than the elapsed time reports nothing; the report never blocks.
    assert reasons(uncommitted_after=1000, idle_after=1000) == {}
    assert reasons(idle_after=1000) == {
        "plan/dirty": ["uncommitted_changes"],
        "plan/busy": ["uncommitted_changes"],
    }
    assert idle.exists() and dirty.exists() and busy.exists()
    assert change_main(["status", "--repository", str(root), "--stalled-after", "0"]) != 0
    assert change_main(["current", "--repository", str(root), "--idle-after", "5"]) != 0


DECLARED_RUN_TOOL = wt.run_tool


def test_preparation_may_rebuild_ignored_state_and_names_the_adapter_on_failure(
    repository, monkeypatch, tmp_path
):
    root, _ = repository
    shim = tmp_path / "mise"
    shim.write_text('#!/bin/sh\nshift 2\nexec "$@"\n')  # drops "exec --"
    shim.chmod(0o755)
    monkeypatch.setattr(wt, "mise_executable", lambda: str(shim))
    monkeypatch.setattr(wt, "run_tool", DECLARED_RUN_TOOL)
    rebuild = (
        "from pathlib import Path; import json, sys; p = Path('prepared.state'); "
        "stale = Path('stale').exists(); "
        "print(json.dumps({'expected': 'run just prepare --rebuild-stale'})) if stale else "
        "p.write_text('rebuilt'); sys.exit(4 if stale else 0)"
    )
    preparation_command(root, [sys.executable, "-c", rebuild])
    (root / ".gitignore").write_text("prepared.state\nstale\n.worktrees/\n")
    git_output(root, "add", "signetum.toml", ".gitignore")
    git_output(root, "commit", "-m", "rebuild prepared state")
    member = opened(root, "plan/rebuild")
    assert (member / "prepared.state").read_text() == "rebuilt"

    (member / "stale").touch()
    with pytest.raises(OperationFailed) as refusal:
        ops.worktree_prepare(member)

    assert "test:prepare" in str(refusal.value) and sys.executable in str(refusal.value)
    assert "just prepare --rebuild-stale" in refusal.value.expected


def test_batch_open_authorizes_combination_fix_without_a_change_draft(repository, monkeypatch):
    root, _ = repository
    monkeypatch.setattr(ops, "install_commit_check", install_commit_check)
    base = git_output(root, "rev-parse", "HEAD")
    member = opened(root, "plan/example")
    commit_approval(member, "example")
    commit_file(member, "own.txt")
    lifecycle.validate(member, "member")
    opened_batch = lifecycle.batch_open(
        root,
        (member,),
        actor="Owner",
        source="Owner authorized integration",
        messages=operation_messages(1),
    )
    batch = Path(str(opened_batch["worktree"]))
    record = read_record(state_root(batch), git_output(batch, "branch", "--show-current"))
    assert record.schema_version == 2
    assert record.authorization is not None
    assert record.authorization.actor == "Owner"
    assert record.authorization.members == ("plan/example",)
    assert not (batch / "changes/batch-example").exists()
    assert not git_output(batch, "status", "--porcelain")
    (batch / "combined.txt").write_text("fix under batch authorization")
    git_output(batch, "add", "combined.txt")
    git_output(batch, "commit", "-m", "fix the combination")
    fix = git_output(batch, "rev-parse", "HEAD")
    final = lifecycle.validate(batch, "final")
    review = final["delivery_review"]
    assert isinstance(review, dict)
    inputs = review["inputs"]
    item = next(item for item in inputs["batch_commits"] if item["commit"] == fix)
    assert item["authority"] == "batch-authorization"
    repair = inputs["combination_repairs"][0]
    assert repair["commit"] == fix
    assert repair["authorization"]["source"] == "Owner authorized integration"
    assert repair["subject"] == "fix the combination"
    assert "combined.txt" in repair["diffstat"]
    assert git_output(root, "rev-parse", "HEAD") == base


def test_a_tool_missing_from_the_default_mise_environment_runs_under_the_declared_one(
    repository, monkeypatch, tmp_path
):
    del repository
    tools = tmp_path / "maintainer-tools"
    tools.mkdir()
    tool = tools / "signetum-fixture-wt"
    tool.write_text("#!/bin/sh\nprintf maintained\n")
    tool.chmod(0o755)
    shim = tmp_path / "mise"
    shim.write_text(
        '#!/bin/sh\nshift 2\n[ "${MISE_ENV:-}" = maintainer ] && PATH="'
        + str(tools)
        + ':$PATH"\nexec "$@"\n'
    )
    shim.chmod(0o755)
    monkeypatch.setattr(wt, "mise_executable", lambda: str(shim))
    monkeypatch.setattr(wt, "run_tool", DECLARED_RUN_TOOL)
    monkeypatch.delenv("MISE_ENV", raising=False)
    declared = tmp_path / "declared"
    declared.mkdir()
    (declared / "mise.maintainer.toml").write_text('[tools]\nworktrunk = "0.74.0"\n')
    other = tmp_path / "other"
    other.mkdir()
    (other / "mise.staging.toml").write_text("[tools]\n")

    assert wt.run_tool(declared, (tool.name,)).stdout == "maintained"
    assert wt.run_tool(declared, (tool.name,)).stdout == "maintained"
    with pytest.raises(InfrastructureError) as refusal:
        wt.run_tool(other, (tool.name,))
    assert tool.name in str(refusal.value) and "staging" in str(refusal.value)


def test_preparation_reinstalls_check_after_hooks_path_changes(repository, monkeypatch):
    root, _ = repository
    monkeypatch.setattr(ops, "install_commit_check", install_commit_check)
    git_output(root, "config", "extensions.worktreeConfig", "true")
    member = opened(root, "plan/hook-preparation")
    commit_approval(member)
    hooks = state_root(member) / "project-hooks"
    preparation_command(member, ["git", "config", "--worktree", "core.hooksPath", str(hooks)])
    git_output(member, "add", "signetum.toml")
    git_output(member, "commit", "-m", "prepare a project hooks directory")

    ops.worktree_prepare(member)

    assert install_commit_check(member)["status"] == "active"
    assert (hooks / "reference-transaction").is_file()
    assert not git_output(member, "for-each-ref", "refs/signetum/probe/")
    assert git_output(member, "status", "--porcelain") == ""


def test_foreign_hook_chain_is_probed_and_enforces_approval(repository, monkeypatch):
    root, _ = repository
    # Opening remains allowed even while the project hook is not chained.
    hooks = state_root(root) / "foreign-hooks"
    hooks.mkdir()
    hook = hooks / "reference-transaction"
    hook.write_text("#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    git_output(root, "config", "core.hooksPath", str(hooks))
    monkeypatch.setattr(ops, "install_commit_check", install_commit_check)
    member = opened(root, "plan/chained")
    before = hook.read_bytes()
    inactive = install_commit_check(member)
    assert inactive["status"] == "inactive"
    assert hook.read_bytes() == before
    status = workflow_status(
        member, snapshot(member), source=git_output(member, "rev-parse", "HEAD")
    )
    check = status["commit_check"]
    assert isinstance(check, dict)
    assert check["status"] == "inactive"

    hook.write_text("#!/bin/sh\n" + CHAIN + "\n")
    assert commit_check_status(member)["status"] == "active"
    (member / "implementation.txt").write_text("unapproved\n")
    git_output(member, "add", "implementation.txt")
    refused = run_git(member, "commit", "-m", "implementation before approval")
    assert refused.returncode != 0
    assert "approval" in refused.stderr
    assert not git_output(member, "for-each-ref", "refs/signetum/probe/")


def _shim(root: Path) -> Path:
    return state_root(root) / "hooks" / "reference-transaction"


def test_an_older_engine_leaves_a_newer_shim_alone_and_says_so(repository, monkeypatch, capsys):
    root, _ = repository
    shim = _shim(root)

    def install(version: str) -> dict[str, object]:
        monkeypatch.setattr(commit_check, "__version__", version)
        found = install_commit_check(root)["shim"]
        assert isinstance(found, dict)
        return found

    assert install("9.10.0")["version"] == "9.10.0"
    newer = shim.read_bytes()
    capsys.readouterr()
    kept = install("9.9.0")
    assert shim.read_bytes() == newer
    assert (kept["status"], kept["version"]) == ("intact", "9.10.0")
    assert "9.10.0" in str(kept["note"]) and "9.9.0" in str(kept["note"])
    assert str(kept["note"]) in capsys.readouterr().err

    # A damaged newer shim still names its writer; the older engine does not take it over.
    shim.write_bytes(newer + b"exit 0\n")
    damaged = install("9.9.0")
    assert (damaged["status"], damaged["version"]) == ("damaged", "9.10.0")
    assert "note" not in install("9.10.0")
    assert shim.read_bytes() == newer
    assert install("9.11.0")["version"] == "9.11.0"

    # Releases up to 0.12.1 wrote the same shim without the version line.
    shim.write_text(
        "".join(line for line in shim.read_text().splitlines(True) if "signetum-shim" not in line)
    )
    unversioned = commit_check_status(root)
    assert unversioned["status"] == "active"
    found = unversioned["shim"]
    assert isinstance(found, dict)
    assert found["status"] == "unversioned" and "version" not in found
    assert install("9.9.0") == {"path": str(shim), "status": "intact", "version": "9.9.0"}


@pytest.mark.parametrize("harm", ["missing", "damaged", "foreign"])
def test_status_verifies_the_shim_despite_a_cached_probe(repository, harm):
    root, _ = repository
    assert install_commit_check(root)["status"] == "active"
    shim = _shim(root)
    if harm == "missing":
        shim.unlink()
    elif harm == "damaged":
        # The probe line still answers, but no commit would be judged any more.
        content = shim.read_text()
        shim.write_text(content.replace("input=$(cat)\n", "exit 0\n"))
    else:
        shim.write_text('#!/bin/sh\n: > "$SIGNETUM_COMMIT_CHECK_PROBE"\n')

    check = commit_check_status(root)

    assert check["status"] == "inactive"
    found = check["shim"]
    assert isinstance(found, dict)
    assert found["status"] == ("missing" if harm == "missing" else "damaged")
    assert "worktree-prepare" in str(check["cause"])


def test_check_runs_the_engine_of_the_worktree_updating_the_branch(
    repository, monkeypatch, tmp_path
):
    root, _ = repository
    calls = tmp_path / "engine-calls"

    def fake_engine(worktree):
        engine = worktree / ".venv" / "bin" / "python3"
        engine.parent.mkdir(parents=True)
        engine.write_text(f'#!/bin/sh\ncat >/dev/null\necho "$0" >> {calls}\n')
        engine.chmod(0o755)
        return str(engine)

    def engines_run(worktree, *arguments):
        calls.write_text("")
        completed = run_git(worktree, *arguments)
        assert completed.returncode == 0, completed.stderr
        return set(calls.read_text().splitlines())

    owner = opened(root, "plan/engine-owner")
    other = opened(root, "plan/engine-other")
    main_engine, owner_engine, other_engine = map(fake_engine, (root, owner, other))
    # The engine of one worktree prepares another one, as workspace-open does.
    monkeypatch.setattr(sys, "executable", owner_engine)
    assert install_commit_check(other)["status"] == "active"

    assert engines_run(other, "branch", "plan/from-other") == {other_engine}
    assert engines_run(owner, "branch", "plan/from-owner") == {owner_engine}
    git_output(root, "worktree", "remove", "--force", str(owner))
    assert engines_run(other, "branch", "plan/after-removal") == {other_engine}
    assert engines_run(root, "branch", "plan/from-main") == {main_engine}

    shutil.rmtree(other / ".venv")
    assert engines_run(other, "branch", "plan/fallback") == {main_engine}
    created = tmp_path / "created"
    assert engines_run(root, "worktree", "add", "-b", "plan/created", str(created)) == {main_engine}

    shutil.rmtree(root / ".venv")
    for worktree in (other, root):
        refused = run_git(worktree, "branch", "plan/without-engine")
        assert refused.returncode != 0
        assert "maintenance worktree-prepare" in refused.stderr


def test_check_refuses_when_an_engine_outside_the_repository_is_missing(
    repository, monkeypatch, tmp_path
):
    root, _ = repository
    engine = tmp_path / "engine"
    engine.write_text("#!/bin/sh\ncat >/dev/null\n")
    engine.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(engine))
    assert install_commit_check(root)["status"] == "active"
    engine.unlink()

    refused = run_git(root, "branch", "plan/without-engine")

    assert refused.returncode != 0
    assert "maintenance worktree-prepare" in refused.stderr


def test_pinned_batch_refuses_foreign_checkout_before_any_batch_work(repository, monkeypatch):

    root, state = repository
    base = git_output(root, "rev-parse", "HEAD")
    observed = runtime_identity.identity()
    batch = Path(
        str(
            ops.open_workspace(
                root,
                "batch/pinned",
                base,
                kind="batch",
                engine=BatchEngine(
                    str(observed["version"]), str(observed["implementation"]), "skill"
                ),
            )["worktree"]
        )
    )
    pin = read_record(state_root(batch), "batch/pinned").engine
    assert pin is not None
    monkeypatch.setattr(runtime_identity, "engine_source", lambda repository: "checkout")
    before = git_output(batch, "rev-parse", "HEAD")
    attempts = (state / "attempts").read_text() if (state / "attempts").exists() else None
    for action in (
        lambda: lifecycle.admit(batch, (), messages=operation_messages(0)),
        lambda: lifecycle.continue_batch(batch),
        lambda: lifecycle.sync_batch(batch, message=operation_message()),
        lambda: lifecycle.validate(batch, "final"),
        lambda: lifecycle.batch_deliver(batch, root, base, before, message=operation_message()),
    ):
        with pytest.raises(AdmissionError) as refused:
            action()
        assert "checkout" in str(refused.value)
        assert "installed Skill" in refused.value.expected
    assert git_output(batch, "rev-parse", "HEAD") == before
    assert ((state / "attempts").read_text() if (state / "attempts").exists() else None) == attempts
    status = workflow_status(batch, snapshot(batch), source=before)
    engine = status["engine"]
    assert isinstance(engine, dict)
    assert engine["status"] == "mismatch"


def test_foreign_checkout_cannot_open_batch(repository, monkeypatch):

    root, _ = repository
    monkeypatch.setattr(runtime_identity, "engine_source", lambda repository: "checkout")
    before = git_output(root, "worktree", "list", "--porcelain")
    with pytest.raises(AdmissionError) as refused:
        lifecycle.batch_open(
            root,
            (root,),
            name="foreign",
            actor="Owner",
            source="Approved",
            messages=operation_messages(1),
        )
    assert "installed Skill" in refused.value.expected
    assert git_output(root, "worktree", "list", "--porcelain") == before


def test_repository_pin_follows_batch_location_and_legacy_stays_unpinned(repository, monkeypatch):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    legacy = Path(str(ops.open_workspace(root, "batch/legacy", base, kind="batch")["worktree"]))
    status = workflow_status(legacy, snapshot(legacy), source=base)
    engine = status["engine"]
    assert isinstance(engine, dict) and engine["status"] == "unpinned"

    batch = Path(
        str(
            ops.open_workspace(
                root,
                "batch/repository-engine",
                base,
                kind="batch",
                engine=BatchEngine("0.7.0", "sha256:" + "0" * 64, "repository"),
            )["worktree"]
        )
    )
    monkeypatch.setattr(runtime_identity, "engine_source", actual_engine_source)
    monkeypatch.setattr(runtime_identity, "__file__", str(batch / "engine.py"))
    status = workflow_status(batch, snapshot(batch), source=base)
    engine = status["engine"]
    assert isinstance(engine, dict) and engine["status"] == "matched"
    # The repository pin accepts source evolution at the same batch location.
    (batch / "engine.py").write_text("# admitted engine change\n")
    status = workflow_status(batch, snapshot(batch), source=base)
    engine = status["engine"]
    assert isinstance(engine, dict) and engine["status"] == "matched"
    monkeypatch.setattr(runtime_identity, "__file__", str(root / "engine.py"))
    status = workflow_status(batch, snapshot(batch), source=base)
    engine = status["engine"]
    assert isinstance(engine, dict) and engine["status"] == "mismatch"


def test_self_hosted_batch_open_enters_its_prepared_engine(repository, monkeypatch, tmp_path):
    root, _ = repository
    monkeypatch.setenv("MISE_TRUSTED_CONFIG_PATHS", str(tmp_path))
    source = Path(__file__).resolve().parents[1]
    engine = root / "skills/signetum/scripts/engine"
    shutil.copytree(
        source / "skills/signetum/scripts/engine",
        engine,
        ignore=shutil.ignore_patterns(".venv", "__pycache__", "dist", "*.egg-info"),
    )
    for name in ("pyproject.toml", "uv.lock", "mise.toml"):
        shutil.copy2(source / name, root / name)
    (root / ".gitignore").write_text(".venv/\n__pycache__/\n")
    preparation_command(root, ["uv", "sync", "--locked", "--python", sys.executable])
    git_output(root, "add", ".")
    git_output(root, "commit", "-m", "adopt repository engine for self-hosting")
    git_output(root, "push", "origin", "main")
    member = opened(root, "plan/self-hosted")
    commit_approval(member)
    commit_file(member, "self-hosted.txt")
    assert lifecycle.validate(member, "member")["status"] == "ready"
    monkeypatch.setattr(runtime_identity, "engine_source", actual_engine_source)
    monkeypatch.setattr(runtime_identity, "__file__", str(engine / "signetum/runtime_identity.py"))

    # The handoff must use the production environment isolation and result contract.
    monkeypatch.setattr(wt, "run_tool", actual_run_tool)

    result = lifecycle.batch_open(
        root,
        (member,),
        actor="Owner",
        source="Approved self-hosting",
        messages=operation_messages(1),
    )

    batch = Path(str(result["batch"]))
    pin = read_record(state_root(batch), branch_name(batch)).engine
    assert pin is not None and pin.source == "repository"
    assert (batch / "self-hosted.txt").is_file()
    assert result["admitted"]
    # The opening checkout cannot act for the batch after the handoff.
    with pytest.raises(AdmissionError):
        lifecycle.admit(batch, (), messages=operation_messages(0))


@pytest.mark.parametrize("selector", ["all", "branch"])
@pytest.mark.parametrize("namespace", ["change", "batch"])
@pytest.mark.parametrize("registered", [False, True])
def test_cleanup_removes_delivered_branches_without_checkouts(
    repository, selector, namespace, registered
):
    root, _ = repository
    branch = f"{namespace}/gone"
    [member], deliver = delivery_round(root, "gone")
    checkout = member if namespace == "change" else ops.workspace_destination(root, branch)
    tip = git_output(checkout, "rev-parse", "HEAD")
    git_output(root, "worktree", "lock", str(checkout))
    deliver()
    git_output(root, "worktree", "unlock", str(checkout))
    git_output(root, "worktree", "remove", str(checkout))
    if not registered:
        ops.record_path(state_root(root), branch).unlink()
    git_output(root, "branch", "personal/keep", tip)
    result = (
        ops.cleanup(root, all_delivered=True)
        if selector == "all"
        else ops.cleanup(root, branch=branch)
    )

    removed_rows = result["removed"]
    assert isinstance(removed_rows, list) and len(removed_rows) == 1
    removed = removed_rows[0]
    assert removed["branch"] == branch and removed["tip"] == tip
    assert removed["outcome"] == "delivered"
    retirement = json.loads(Path(removed["retirement"]).read_text())
    assert retirement["tip"] == tip and retirement["outcome"] == "delivered"
    assert bool(retirement["record"]) == registered
    assert not ops.record_path(state_root(root), branch).exists()
    assert run_git(root, "show-ref", "--verify", f"refs/heads/{branch}").returncode
    assert git_output(root, "rev-parse", "personal/keep") == tip
    assert result["retained"] == []
    if selector == "all":
        assert ops.cleanup(root, all_delivered=True)["removed"] == []


@pytest.mark.parametrize("contained", [False, True])
def test_cleanup_keeps_unmerged_loose_branches_even_when_content_landed(repository, contained):
    root, _ = repository
    member = opened(root, "change/loose")
    tip = commit_file(member, "own.txt")
    if contained:
        land(root, tip)
    # Model an interrupted removal, retaining its Signetum record and branch.
    git_output(root, "worktree", "remove", str(member))

    result = ops.cleanup(root, branch="change/loose")

    assert result["removed"] == []
    retained = result["retained"]
    assert isinstance(retained, list) and len(retained) == 1
    assert retained[0]["branch"] == "change/loose"
    assert retained[0]["reason"] == ("not_delivered" if contained else "not_contained")
    assert git_output(root, "rev-parse", "change/loose") == tip
    assert read_record(state_root(root), "change/loose").branch == "change/loose"


def use_real_worktrunk(repository, monkeypatch, tmp_path):
    root, _ = repository
    source = Path(__file__).resolve().parents[1]
    shutil.copy2(source / "mise.toml", root / "mise.toml")
    git_output(root, "add", "mise.toml")
    git_output(root, "commit", "-m", "declare host tools")
    git_output(root, "push", "origin", "main")
    monkeypatch.setenv("MISE_TRUSTED_CONFIG_PATHS", str(tmp_path))
    config = tmp_path / "worktrunk.toml"
    config.write_text("")

    def isolated_worktrunk(repository, arguments, *, json_output=False):
        return actual_worktrunk(
            repository, ("--config", str(config), *arguments), json_output=json_output
        )

    monkeypatch.setattr(wt, "worktrunk", isolated_worktrunk)
    monkeypatch.setattr(wt, "run_tool", actual_run_tool)


def test_cleanup_removes_a_real_worktrunk_checkout_and_branch(repository, monkeypatch, tmp_path):
    use_real_worktrunk(repository, monkeypatch, tmp_path)
    root, _ = repository
    [member], deliver = delivery_round(root, "actual-removal")
    git_output(root, "worktree", "lock", str(member))
    deliver()
    git_output(root, "worktree", "unlock", str(member))
    result = ops.cleanup(root, branch="change/actual-removal")

    assert removed_outcomes(result["removed"]) == {"change/actual-removal": "delivered"}


@pytest.mark.parametrize("fault", ["stopped", "recreated"])
def test_cleanup_diagnoses_interruption_after_rename(repository, monkeypatch, tmp_path, fault):
    use_real_worktrunk(repository, monkeypatch, tmp_path)
    root, _ = repository
    [member], deliver = delivery_round(root, "interrupted")
    git_output(root, "worktree", "lock", str(member))
    deliver()
    git_output(root, "worktree", "unlock", str(member))
    original = ops.run_git
    command = "maintenance cleanup --all-delivered"

    def interrupt(repository, *args, **kwargs):
        if args[:2] == ("worktree", "remove") and args[-1] == str(member):
            assert not member.exists()
            if fault == "stopped":
                raise KeyboardInterrupt
            member.mkdir()
            (member / "late.log").write_text("new data")
        return original(repository, *args, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(ops, "run_git", interrupt)
        if fault == "stopped":
            with pytest.raises(KeyboardInterrupt):
                ops.cleanup(root, all_delivered=True)
        else:
            first = ops.cleanup(root, all_delivered=True)

    if fault == "stopped":
        with pytest.raises(AdmissionError) as error:
            opened(root, "change/new")
        assert str(member) in str(error.value)
        assert command in str(error.value)
    else:
        [staged] = (state_root(root) / "cleanup").glob("*/")
        assert (staged / "interrupted.txt").is_file()
        for result in (first, ops.cleanup(root, all_delivered=True)):
            retained = result["retained"]
            assert isinstance(retained, list)
            [row] = retained
            assert str(staged) in row["reason"]
            assert str(member) in row["reason"]
            assert "move" in row["reason"].lower() and "aside" in row["reason"].lower()
            assert command in row["reason"]
        moved = member.rename(tmp_path / "recreated")
        assert (moved / "late.log").read_text() == "new data"

    result = ops.cleanup(root, all_delivered=True)
    assert removed_outcomes(result["removed"]) == {"change/interrupted": "delivered"}
    assert opened(root, "change/new").is_dir()


@pytest.mark.parametrize("branch", ["main", "personal/keep", "batch/missing"])
def test_branch_only_cleanup_never_adopts_other_names(repository, branch):
    root, _ = repository
    tip = git_output(root, "rev-parse", "HEAD")
    git_output(root, "branch", "personal/keep", tip)
    if branch == "main":
        result = ops.cleanup(root, branch=branch)
        assert result["removed"] == []
        retained = result["retained"]
        assert isinstance(retained, list)
        assert retained[0]["reason"] == "protected"
    else:
        with pytest.raises(AdmissionError):
            ops.cleanup(root, branch=branch)
    assert git_output(root, "rev-parse", "personal/keep") == tip
    assert git_output(root, "rev-parse", "main") == tip
