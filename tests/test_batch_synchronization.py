"""Real Git scenarios for an open batch, its siblings and their delivery."""

import json
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest
from change_fixtures import ADDED_REQUIREMENT, ADDED_STEP, commit_approval
from operation_messages import operation_message, operation_messages, write_operation_message
from signetum import change_cli, lifecycle, lifecycle_validation, maintenance, runtime_identity
from signetum import manifest as manifest_format
from signetum import workspace_operations as ops
from signetum.change_record import contract_digest, parse_change_record
from signetum.commit_check import (
    activate_commit_check,
    install_commit_check,
    require_checked_commits,
)
from signetum.git import git_output, run_git
from signetum.operation_records import commit_message, load_index
from signetum.operations import AdmissionError, MergeConflict
from signetum.provenance import attested_base, members_and_plans


def opened(repository, branch):
    result = ops.workspace_open(repository, branch, git_output(repository, "rev-parse", "HEAD"))
    return Path(str(result["worktree"]))


def commit_file(repository, name, value="work"):
    (repository / name).write_text(value)
    git_output(repository, "add", name)
    git_output(repository, "commit", "-m", f"implement {name}")


def ready_member(root, change_id, name, value="work", *, clause=None, amends=None):
    member = opened(root, f"change/{change_id}")
    if clause is None:
        commit_approval(member, change_id)
    else:
        claim_clause(member, change_id, clause, amends=amends)
    commit_file(member, name, value)
    lifecycle.validate(member, "member")
    return member


def claim_clause(member, change_id, clause, *, amends=None):
    """Add ``clause``, or amend it when ``amends`` names the change that added it."""
    base = lifecycle._recorded_base(member)
    action, version = ("add", 0) if amends is None else ("amend", 1)
    parents = f'parents = ["{amends}/rule"]\n' if amends else ""
    topic = f"{amends or change_id}-topic"
    revision = (
        ""
        if amends
        else f"""[[change.contract.decisions.topics]]
expected_version = 0
[change.contract.decisions.topics.revision]
id = "{topic}"
version = 1
summary = "Fixture rules."
"""
    )
    authority = f"changes/{change_id}/change.toml#decisions/{change_id}/rule"
    text = f'''[change]
schema_version = 1
id = "{change_id}"
[change.source]
kind = "human_direction"
summary = "Implement the confirmed outcome."
[change.contract]
version = 1
approved_base = "{base}" # pragma: allowlist secret
[[change.contract.requirements]]
id = "REQ-1"
outcome = "Implement the confirmed behavior."
acceptance = ["The declared member check passes."]
[[change.contract.decisions]]
id = "{change_id}/rule"
change_id = "{change_id}"
authority = "{authority}"
reason = "Record the rule."
{parents}{revision}[[change.contract.decisions.clauses]]
id = "{change_id}/{action}-rule"
change_id = "{change_id}"
action = "{action}"
expected = [{{ id = "{clause}", version = {version} }}]
reason = "Add the rule."
authority = "{authority}"
[[change.contract.decisions.clauses.updates]]
id = "{clause}"
version = {version + 1}
topic = "{topic}"
scope = ["Fixture"]
statement = "The {change_id} rule."
rationale = "Fixture."
[[change.execution.steps]]
id = "STEP-1"
requirements = ["REQ-1"]
action = "Implement and validate the outcome."
'''
    digest = contract_digest(parse_change_record(text).contract)
    text += f'''[change.approval]
actor = "Owner"
recorded_at = 2026-11-04
source = "Owner confirmed the fixture outcome."
contract_digest = "{digest}"
'''
    path = member / f"changes/{change_id}/change.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git_output(member, "add", ".")
    git_output(member, "commit", "-m", f"approve change {change_id}")
    accepted = change_cli.main(
        [
            "reconcile",
            "--id",
            "accept",
            "--reason",
            "Apply the approved rule.",
            "--accept-decisions",
            "--repository",
            str(member),
        ]
    )
    assert accepted == 0
    git_output(member, "add", ".")
    git_output(member, "commit", "-m", f"accept the {change_id} rule")


def open_batch(root, member):
    return Path(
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


def deliver(root, batch):
    base = lifecycle._recorded_base(batch)
    tip = lifecycle.validate(batch, "final")["source"]
    assert isinstance(tip, str)
    return lifecycle.batch_deliver(batch, root, base, tip, message=operation_message())


def synchronize(batch, monkeypatch, capsys, *arguments):
    monkeypatch.chdir(batch)
    capsys.readouterr()
    message = write_operation_message()
    code = maintenance.main(["workspace-sync", "--message-file", str(message), *arguments])
    result = json.loads(capsys.readouterr().out)
    return code, result


def parallel_batches(root, *, first=("first.txt", "first"), second=("second.txt", "second")):
    batch_a = open_batch(root, ready_member(root, "first", *first))
    batch_b = open_batch(root, ready_member(root, "second", *second))
    return batch_a, batch_b


def test_open_batch_takes_a_sibling_delivery_and_delivers(repository, monkeypatch, capsys):
    root, _ = repository
    original = git_output(root, "rev-parse", "HEAD")
    batch_a, batch_b = parallel_batches(root)
    admitted, _ = members_and_plans(batch_b, original, git_output(batch_b, "rev-parse", "HEAD"))
    deliver(root, batch_a)
    delivered = git_output(root, "rev-parse", "HEAD")
    stale = lifecycle.validate(batch_b, "final")["source"]
    assert isinstance(stale, str)
    with pytest.raises(AdmissionError, match="remote delivery branch differs") as refusal:
        lifecycle.batch_deliver(batch_b, root, original, stale, message=operation_message())
    assert "workspace-sync" in refusal.value.expected

    code, result = synchronize(batch_b, monkeypatch, capsys)

    assert code == 0, result
    assert result["outcome"] == "synchronized"
    assert result["admission_base"] == stale
    assert result["previous_base"] == original
    assert lifecycle._recorded_base(batch_b) == delivered
    tip = git_output(batch_b, "rev-parse", "HEAD")
    assert git_output(batch_b, "show", "-s", "--format=%P", tip).split()[1] == delivered
    assert (batch_b / "first.txt").read_text() == "first"
    members, _ = members_and_plans(batch_b, delivered, tip)
    assert members == admitted
    code, repeated = synchronize(batch_b, monkeypatch, capsys)
    assert code == 0 and repeated["outcome"] == "unchanged"

    final = lifecycle.validate(batch_b, "final")
    assert final["base"] == delivered
    with pytest.raises(AdmissionError, match="recorded batch base differs"):
        lifecycle.batch_deliver(batch_b, root, original, tip, message=operation_message())
    result = lifecycle.batch_deliver(batch_b, root, delivered, tip, message=operation_message())
    assert result["members"] == admitted
    assert git_output(root, "show", "-s", "--format=%P", "HEAD").split() == [delivered, tip]
    assert {(root / "first.txt").read_text(), (root / "second.txt").read_text()} == {
        "first",
        "second",
    }


@pytest.mark.parametrize("manual_commit", [False, True])
def test_conflicting_sibling_delivery_completes_through_batch_continue(
    repository, monkeypatch, capsys, manual_commit
):
    root, state = repository
    original = git_output(root, "rev-parse", "HEAD")
    batch_a, batch_b = parallel_batches(
        root, first=("shared.txt", "first"), second=("shared.txt", "second")
    )
    deliver(root, batch_a)
    delivered = git_output(root, "rev-parse", "HEAD")

    code, refusal = synchronize(batch_b, monkeypatch, capsys)

    assert code != 0
    assert refusal["status"] == "conflict", refusal
    assert "batch-continue" in refusal["expected"]
    assert "git commit --no-edit" in refusal["expected"]
    assert lifecycle._recorded_base(batch_b) == original
    with pytest.raises(MergeConflict, match="open merge"):
        lifecycle.validate(batch_b, "final")
    (batch_b / "shared.txt").write_text("first and second")
    git_output(batch_b, "add", "shared.txt")
    assert install_commit_check(batch_b)["status"] == "active"
    before = git_output(batch_b, "rev-parse", "HEAD")
    refused = run_git(batch_b, "commit", "-m", "resolve the sync conflict")
    assert refused.returncode != 0
    assert "git commit --no-edit" in refused.stderr
    assert "batch-continue" in refused.stderr
    assert git_output(batch_b, "rev-parse", "HEAD") == before
    if manual_commit:
        git_output(batch_b, "commit", "--no-edit")
    attempts = int((state / "attempts").read_text())
    continued = lifecycle.continue_batch(batch_b)
    tip = git_output(batch_b, "rev-parse", "HEAD")
    assert continued["batch_commit"] == tip
    # Only the batch worktree is prepared: without a selection provider nothing
    # executes in the temporary checkout of a staged resolution.
    assert int((state / "attempts").read_text()) == attempts + 1
    assert commit_message(batch_b, tip) == operation_message()
    assert "Signetum-" not in commit_message(batch_b, tip)
    recorded = load_index(batch_b).for_commit(tip)
    assert recorded is not None and recorded["kind"] == "batch-sync"
    assert lifecycle._recorded_base(batch_b) == delivered
    assert lifecycle.validate(batch_b, "final")["source"] == tip
    lifecycle.batch_deliver(batch_b, root, delivered, tip, message=operation_message())
    assert (root / "shared.txt").read_text() == "first and second"


@pytest.mark.parametrize("bound", [False, True])
def test_a_failed_gate_after_a_committed_sync_conflict_is_retried(
    repository, monkeypatch, capsys, bound
):
    root, _ = repository
    original = git_output(root, "rev-parse", "HEAD")
    batch_a, batch_b = parallel_batches(
        root, first=("shared.txt", "first"), second=("shared.txt", "second")
    )
    deliver(root, batch_a)
    delivered = git_output(root, "rev-parse", "HEAD")
    late = ready_member(root, "late", "late.txt")
    code, _ = synchronize(batch_b, monkeypatch, capsys)
    assert code != 0
    (batch_b / "shared.txt").write_text("first and second")
    git_output(batch_b, "add", "shared.txt")
    git_output(batch_b, "commit", "--no-edit")
    tip = git_output(batch_b, "rev-parse", "HEAD")
    gate = lifecycle._run_batch_gate

    def failing_gate(*_args, **_kwargs):
        raise AdmissionError("simulated batch gate failure")

    monkeypatch.setattr(lifecycle, "_run_batch_gate", failing_gate)
    with pytest.raises(AdmissionError, match="simulated batch gate failure"):
        lifecycle.continue_batch(batch_b)
    monkeypatch.setattr(lifecycle, "_run_batch_gate", gate)

    assert lifecycle._recorded_base(batch_b) == original
    if bound:
        # Any history reader binds the committed synchronization as completed.
        assert attested_base(batch_b, tip) == delivered
    refused = (
        f"merged {delivered}, but the recorded base is still {original}"
        if bound
        else "already pending"
    )
    with pytest.raises(AdmissionError, match=refused) as refusal:
        lifecycle.admit(batch_b, (late,), messages=operation_messages(1))
    if bound:
        assert "batch-continue" in refusal.value.expected
    continued = lifecycle.continue_batch(batch_b)
    assert continued["batch_commit"] == tip
    assert lifecycle._recorded_base(batch_b) == delivered
    assert lifecycle.validate(batch_b, "final")["source"] == tip


def test_batch_refuses_a_delivery_that_does_not_descend_from_its_base(
    repository, monkeypatch, capsys
):
    root, _ = repository
    original = git_output(root, "rev-parse", "HEAD")
    batch = open_batch(root, ready_member(root, "second", "second.txt"))
    before = git_output(batch, "rev-parse", "HEAD")
    git_output(root, "checkout", "--orphan", "rewritten")
    git_output(root, "commit", "-m", "rewritten delivery")
    git_output(root, "push", "--force", "origin", "rewritten:main")

    code, refusal = synchronize(batch, monkeypatch, capsys)

    assert code != 0 and "does not descend" in refusal["cause"], refusal
    _, named = synchronize(batch, monkeypatch, capsys, "--batch", str(batch))
    assert "only from the delivery branch" in named["cause"], named
    assert git_output(batch, "rev-parse", "HEAD") == before
    assert lifecycle._recorded_base(batch) == original


def test_admission_refuses_a_clause_identity_another_change_claims(repository):
    root, _ = repository
    first = ready_member(root, "first", "first.txt", clause="TOOL-OBJECT-005")
    second = ready_member(root, "second", "second.txt", clause="TOOL-OBJECT-005")
    batch = open_batch(root, first)
    before = git_output(batch, "rev-parse", "HEAD")
    with pytest.raises(AdmissionError) as refusal:
        lifecycle.admit(batch, (second,), messages=operation_messages(1))
    message = str(refusal.value)
    assert "TOOL-OBJECT-005" in message
    assert "workspace change/first" in message and "workspace change/second" in message
    assert git_output(batch, "rev-parse", "HEAD") == before
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode != 0
    commit_file(first, "more.txt")
    lifecycle.validate(first, "member")
    assert lifecycle.admit(batch, (first,), messages=operation_messages(1))["admitted"]


def test_sync_refuses_a_clause_identity_the_delivered_sibling_claims(
    repository, monkeypatch, capsys
):
    root, _ = repository
    batch_a = open_batch(root, ready_member(root, "first", "first.txt", clause="RULE-001"))
    batch_b = open_batch(root, ready_member(root, "second", "second.txt", clause="RULE-001"))
    before = git_output(batch_b, "rev-parse", "HEAD")
    deliver(root, batch_a)

    code, refusal = synchronize(batch_b, monkeypatch, capsys)

    assert code != 0
    assert "RULE-001" in refusal["cause"]
    assert "workspace change/first" in refusal["cause"]
    assert "workspace change/second" in refusal["cause"]
    assert git_output(batch_b, "rev-parse", "HEAD") == before


def test_a_member_ready_on_an_earlier_delivery_tip_is_admitted_without_sync(repository):
    root, _ = repository
    original = git_output(root, "rev-parse", "HEAD")
    first = ready_member(root, "first", "first.txt")
    late = ready_member(root, "late", "late.txt")
    late_tip = git_output(late, "rev-parse", "HEAD")
    deliver(root, open_batch(root, first))
    delivered = git_output(root, "rev-parse", "HEAD")

    batch = open_batch(root, late)

    assert git_output(late, "rev-parse", "HEAD") == late_tip
    assert lifecycle._recorded_base(batch) == delivered
    admission = git_output(batch, "rev-parse", "HEAD")
    document = load_index(batch).for_commit(admission)
    assert document is not None and document["kind"] == "admission"
    assert document["base"] == original and document["attested_base"] == delivered
    assert git_output(batch, "show", "-s", "--format=%P", admission).split() == [
        delivered,
        late_tip,
    ]
    deliver(root, batch)
    assert (root / "first.txt").is_file() and (root / "late.txt").is_file()


@pytest.mark.parametrize("manual_commit", [False, True])
def test_a_member_on_an_earlier_delivery_tip_conflicts_into_batch_continue(
    repository, manual_commit
):
    root, _ = repository
    original = git_output(root, "rev-parse", "HEAD")
    first = ready_member(root, "first", "shared.txt", "first")
    late = ready_member(root, "late", "shared.txt", "late")
    deliver(root, open_batch(root, first))
    delivered = git_output(root, "rev-parse", "HEAD")

    with pytest.raises(MergeConflict) as conflict:
        open_batch(root, late)

    assert "batch-continue" in conflict.value.expected
    batch = ops.workspace_destination(root, "batch/late")
    (batch / "shared.txt").write_text("first and late")
    git_output(batch, "add", "shared.txt")
    if manual_commit:
        git_output(batch, "commit", "--no-edit")
    continued = lifecycle.continue_batch(batch)
    tip = git_output(batch, "rev-parse", "HEAD")
    assert continued["batch_commit"] == tip
    document = load_index(batch).for_commit(tip)
    assert document is not None and document["kind"] == "admission"
    assert document["base"] == original and document["attested_base"] == delivered
    deliver(root, batch)
    assert (root / "shared.txt").read_text() == "first and late"


def test_admission_compares_clauses_delivered_since_the_member_base(repository):
    root, _ = repository
    first = ready_member(root, "first", "first.txt", clause="RULE-002")
    late = ready_member(root, "late", "late.txt", clause="RULE-002")
    deliver(root, open_batch(root, first))
    delivered = git_output(root, "rev-parse", "HEAD")

    with pytest.raises(AdmissionError) as refusal:
        open_batch(root, late)

    message = str(refusal.value)
    assert "RULE-002" in message and "change late" in message and "change first" in message
    batch = ops.workspace_destination(root, "batch/late")
    assert git_output(batch, "rev-parse", "HEAD") == delivered
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode != 0


def test_batch_records_a_delivery_tip_a_member_already_merged(repository, monkeypatch, capsys):
    root, _ = repository
    batch_a = open_batch(root, ready_member(root, "first", "first.txt"))
    second = ready_member(root, "second", "second.txt")
    batch_b = open_batch(root, second)
    deliver(root, batch_a)
    delivered = git_output(root, "rev-parse", "HEAD")
    ops.workspace_sync(second, message=operation_message())
    lifecycle.validate(second, "member")
    lifecycle.admit(batch_b, (second,), messages=operation_messages(1))
    before = git_output(batch_b, "rev-parse", "HEAD")

    code, result = synchronize(batch_b, monkeypatch, capsys)

    assert code == 0 and result["outcome"] == "synchronized", result
    tip = git_output(batch_b, "rev-parse", "HEAD")
    assert git_output(batch_b, "show", "-s", "--format=%P", tip).split() == [before, delivered]
    assert git_output(batch_b, "rev-parse", f"{tip}^{{tree}}") == git_output(
        batch_b, "rev-parse", f"{before}^{{tree}}"
    )
    assert lifecycle.validate(batch_b, "final")["base"] == delivered
    lifecycle.batch_deliver(batch_b, root, delivered, tip, message=operation_message())


def older_engine(directory, identity=None):
    """A Python whose engine identity is the one an older engine reports."""
    wrapper = directory / "older-engine"
    wrapper.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = -m ] && [ "$2" = signetum.runtime_identity ]; then\n'
        f'  printf "%s\\n" {shlex.quote(json.dumps(identity or {"implementation": "older"}))}; '
        "exit 0\nfi\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    wrapper.chmod(0o755)
    return str(wrapper)


def ready_under_older_engine(root, monkeypatch, directory, change_id, name):
    with monkeypatch.context() as patched:
        patched.setattr(sys, "executable", older_engine(directory))
        return ready_member(root, change_id, name)


def engine_changing_member(root):
    """A ready member whose manifest uses a field its siblings' manifests do not."""
    member = opened(root, "change/engine")
    commit_approval(member, "engine")
    manifest = member / "signetum.toml"
    manifest.write_text(
        manifest.read_text().replace(
            '[[validation.gates]]\nname = "batch"\nshards = ["test:check"]',
            '[[validation.gates]]\nname = "batch"\nshards = ["test:check", "test:later"]',
        )
        + '[[validation.shards]]\nname = "test:later"\ncommand = ["true"]\nafter = ["test:check"]\n'
    )
    git_output(member, "add", "signetum.toml")
    git_output(member, "commit", "-m", "order a later check")
    lifecycle.validate(member, "member")
    return member


def ready_receipts(member):
    return sorted(path.name for path in lifecycle._receipt_root(member).glob("*-lifecycle-*.json"))


def test_sibling_ready_under_an_older_engine_is_admitted_after_an_engine_change(
    repository, monkeypatch, tmp_path
):
    root, _ = repository
    sibling = ready_under_older_engine(root, monkeypatch, tmp_path, "sibling", "sibling.txt")
    batch = open_batch(root, engine_changing_member(root))
    receipts = ready_receipts(sibling)

    result: Any = lifecycle.admit(batch, (sibling,), messages=operation_messages(1))

    [admitted] = result["admitted"]
    assert admitted["ready_evidence"] in receipts
    assert ready_receipts(sibling) == receipts
    assert "test:check" in result["static"]["executed"]
    assert (batch / "sibling.txt").exists()


def test_carried_evidence_is_refused_when_the_siblings_own_inputs_changed(
    repository, monkeypatch, tmp_path
):
    root, state = repository
    tool = state / "tool"
    tool.write_text("v1")
    identity = [sys.executable, "-c", "import sys; print(open(sys.argv[1]).read())", str(tool)]
    manifest = root / "signetum.toml"
    manifest.write_text(
        manifest.read_text()
        + '[[validation.tools]]\nname = "fixture"\nidentity_command = '
        + json.dumps(identity)
        + "\n"
    )
    git_output(root, "add", "signetum.toml")
    git_output(root, "commit", "-m", "declare a tool")
    sibling = ready_under_older_engine(root, monkeypatch, tmp_path, "sibling", "sibling.txt")
    batch = open_batch(root, engine_changing_member(root))
    before = git_output(batch, "rev-parse", "HEAD")
    tool.write_text("v2")

    # Its earlier evidence no longer proves its inputs, so it is admitted without own ready.
    admitted: Any = lifecycle.admit(batch, (sibling,), messages=operation_messages(1))
    assert admitted["admitted"][0]["ready_evidence"] == ""
    assert git_output(batch, "rev-parse", "HEAD") != before


def test_operations_name_the_supported_path_for_a_newer_batch_manifest(
    repository, monkeypatch, capsys
):
    root, _ = repository
    sibling = ready_member(root, "sibling", "sibling.txt")
    batch = open_batch(root, ready_member(root, "first", "first.txt"))
    # The batch manifest as an engine newer than this one wrote it.
    manifest = batch / "signetum.toml"
    manifest.write_text(manifest.read_text() + "[future]\nsetting = true\n")
    git_output(batch, "add", "signetum.toml")
    git_output(batch, "commit", "-m", "use a newer manifest field")
    monkeypatch.chdir(sibling)
    capsys.readouterr()

    message = write_operation_message()
    code = lifecycle.main(
        [
            "batch-admit",
            "--batch",
            str(batch),
            "--member",
            str(sibling),
            "--message-file",
            str(message),
        ]
    )

    result = json.loads(capsys.readouterr().out)
    assert code == 2, result
    assert "future" in result["cause"]
    assert "batch workspace" in result["expected"]


def test_a_member_that_synchronized_a_delivered_record_is_admitted_beside_its_amendment(
    repository,
):
    root, _ = repository
    batch_a = open_batch(root, ready_member(root, "first", "first.txt", clause="RULE-001"))
    synchronized = opened(root, "change/synchronized")
    deliver(root, batch_a)
    commit_approval(synchronized, "synchronized")
    commit_file(synchronized, "synchronized.txt")
    ops.workspace_sync(synchronized, message=operation_message())
    lifecycle.validate(synchronized, "member")
    amending = ready_member(root, "amending", "amending.txt", clause="RULE-001", amends="first")
    batch = open_batch(root, amending)

    result: Any = lifecycle.admit(batch, (synchronized,), messages=operation_messages(1))

    assert [item["branch"] for item in result["admitted"]] == ["change/synchronized"]
    assert (batch / "synchronized.txt").exists()


def older_manifest_engine(patched):
    """An engine that still knows the ``legacy`` shard field this engine removed."""
    current = manifest_format.manifest_from_mapping

    def tolerant(data):
        for shard in data.get("validation", {}).get("shards", ()):
            shard.pop("legacy", None)
        return current(data)

    patched.setattr(manifest_format, "manifest_from_mapping", tolerant)


def test_a_member_migrating_an_older_delivered_manifest_is_admitted(
    repository, monkeypatch, capsys
):
    root, _ = repository
    path = root / "signetum.toml"
    path.write_text(
        path.read_text().replace(
            'name = "test:check"\ncommand = ["true"]\n',
            'name = "test:check"\ncommand = ["true"]\nlegacy = ["removed"]\n',
        )
    )
    git_output(root, "commit", "-am", "deliver a manifest an older engine wrote")
    git_output(root, "push", "origin", "main")
    with monkeypatch.context() as patched:
        older_manifest_engine(patched)
        stale = ready_member(root, "stale", "stale.txt")
        migrating = opened(root, "change/migrating")
    commit_approval(migrating, "migrating")
    migrated = migrating / "signetum.toml"
    migrated.write_text(
        migrated.read_text()
        .replace('legacy = ["removed"]\n', "")
        .replace(
            '[[validation.gates]]\nname = "batch"\nshards = ["test:check"]',
            '[[validation.gates]]\nname = "batch"\nshards = ["test:migrated"]',
        )
        + '[[validation.shards]]\nname = "test:migrated"\ncommand = ["true"]\n'
    )
    git_output(migrating, "commit", "-am", "migrate the manifest")
    lifecycle.validate(migrating, "member")

    with pytest.raises(manifest_format.UnsupportedManifestError, match="legacy"):
        lifecycle.batch_open(
            root,
            (stale,),
            name="wave",
            actor="Owner",
            source="Owner authorized the fixture batch",
            messages=operation_messages(1),
        )
    batch = ops.workspace_destination(root, "batch/wave")
    opened_tip = git_output(batch, "rev-parse", "HEAD")
    capsys.readouterr()
    assert change_cli.main(["status", "--repository", str(batch)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["workspace"]["kind"] == "batch"
    assert "legacy" in status["manifest"]["cause"]
    assert "migrates" in status["next"]

    result: Any = lifecycle.admit(batch, (migrating,), messages=operation_messages(1))

    assert [item["branch"] for item in result["admitted"]] == ["change/migrating"]
    assert result["static"]["executed"] == ["test:migrated"]
    with pytest.raises(manifest_format.UnsupportedManifestError, match="legacy"):
        lifecycle.admit(batch, (stale,), messages=operation_messages(1))
    assert git_output(batch, "rev-parse", "HEAD^1") == opened_tip
    assert not (batch / "stale.txt").exists()
    capsys.readouterr()
    assert change_cli.main(["status", "--repository", str(batch)]) == 0
    assert "manifest" not in json.loads(capsys.readouterr().out)


def test_a_member_synchronized_from_its_batch_keeps_its_own_change(repository):
    root, _ = repository
    member = ready_member(root, "owned", "owned.txt")
    other = ready_member(root, "other", "other.txt")
    batch = open_batch(root, member)
    lifecycle.admit(batch, (other,), messages=operation_messages(1))
    ops.workspace_sync(member, batch, message=operation_message())
    commit_file(member, "owned-more.txt")

    ready: Any = lifecycle.validate(member, "member")

    assert [item["change_id"] for item in ready["approvals"]] == ["owned"]
    result: Any = lifecycle.admit(batch, (member,), messages=operation_messages(1))
    assert [item["branch"] for item in result["admitted"]] == ["change/owned"]
    assert (batch / "owned-more.txt").exists()


def test_installed_engine_update_continues_an_open_batch(repository, monkeypatch, capsys, tmp_path):
    root, _ = repository
    base = git_output(root, "rev-parse", "HEAD")
    owner = ["--actor", "Owner", "--source", "Owner authorized the fixture operation"]
    messages = [
        write_operation_message(tmp_path, name=f"member-{index}.txt", text=message)
        for index, message in enumerate(operation_messages(3), start=1)
    ]

    def invoke(cwd, arguments, status, *, exit_code=0):
        monkeypatch.chdir(cwd)
        capsys.readouterr()
        code = (
            maintenance.main(arguments[1:])
            if arguments[0] == "maintenance"
            else lifecycle.main(arguments)
        )
        outcome = json.loads(capsys.readouterr().out)
        assert code == exit_code, outcome
        assert outcome["status"] == (status if exit_code else "passed"), outcome
        if not exit_code:
            assert outcome["outcome"] == status, outcome
        return outcome

    def member_args(member, message):
        return ["--member", str(member), "--message-file", str(message)]

    def approved_member(index):
        change_id = f"member-{index}"
        opened = invoke(root, ["workspace-open", f"change/{change_id}", "main"], "opened")
        assert opened["base"] == base
        member = Path(opened["worktree"])
        commit_approval(member, change_id)
        commit_file(member, f"{change_id}.txt", change_id)
        return member

    members, admitted = [], []
    old_identity = {
        **runtime_identity.identity(),
        "version": "0.9.5",
        "implementation": "sha256:" + "f" * 64,
    }
    with monkeypatch.context() as older:
        older.setattr(runtime_identity, "identity", lambda: old_identity)
        older.setattr(sys, "executable", older_engine(tmp_path, old_identity))
        member = approved_member(1)
        record = member / "changes/member-1/change.toml"
        incomplete = record.read_text() + ADDED_REQUIREMENT
        record.write_text(incomplete)
        git_output(member, "commit", "-am", "Add a requirement without its step")
        invalid = git_output(member, "rev-parse", "HEAD")
        record.write_text(incomplete + ADDED_STEP)
        git_output(member, "commit", "-am", "Add the missing step")
        ready = invoke(member, ["ready"], "ready")
        opened = invoke(
            root,
            ["batch-open", "--name", "original", *owner, *member_args(member, messages[0])],
            "opened",
        )
        batch = Path(opened["worktree"])
        assert opened["engine"] == old_identity
        [entry] = opened["admitted"]
        assert entry["original"] == ready["source"]
        assert entry["ready_evidence"] == Path(ready["receipt"]).name
        admitted.append(entry)
        members.append(member)
        old_final = invoke(batch, ["final"], "final")

    old_tip = old_final["source"]
    publication_message = write_operation_message(tmp_path, name="publication.txt")
    stale = invoke(
        batch,
        [
            "batch-deliver",
            str(batch),
            str(root),
            base,
            old_tip,
            "--message-file",
            str(publication_message),
        ],
        "invalid",
        exit_code=2,
    )
    assert "engine" in stale["cause"] and "rerun final" in stale["cause"]
    assert git_output(root, "rev-parse", "HEAD", "origin/main").splitlines() == [base, base]
    assert change_cli.main(["status", "--repository", str(batch)]) == 0
    assert "Run final" in json.loads(capsys.readouterr().out)["next"]

    monkeypatch.setattr(ops, "activate_commit_check", activate_commit_check)
    monkeypatch.setattr(ops, "install_commit_check", install_commit_check)
    monkeypatch.setattr(lifecycle, "require_checked_commits", require_checked_commits)
    monkeypatch.setattr(lifecycle_validation, "require_checked_commits", require_checked_commits)
    assert install_commit_check(batch)["status"] == "active"
    for index, message in enumerate(messages[1:], start=2):
        member = approved_member(index)
        before = git_output(batch, "rev-parse", "HEAD")
        synced = invoke(
            member,
            [
                "maintenance",
                "workspace-sync",
                "--batch",
                str(batch),
                "--message-file",
                str(message),
            ],
            "synchronized",
        )
        assert synced["source"] == git_output(member, "rev-parse", "HEAD^2") == before
        ready = invoke(member, ["ready"], "ready")
        result = invoke(
            root, ["batch-admit", "--batch", str(batch), *member_args(member, message)], "admitted"
        )
        assert result["engine"] == runtime_identity.identity()
        [entry] = result["admitted"]
        assert entry["original"] == ready["source"]
        assert entry["ready_evidence"] == Path(ready["receipt"]).name
        admitted.append(entry)
        members.append(member)
    tips = [item["original"] for item in admitted]
    assert [
        path.name
        for path in lifecycle._receipt_root(batch).glob("member-lifecycle-*.json")
        if json.loads(path.read_text())["source"] == tips[0]
    ] == [admitted[0]["ready_evidence"]]
    assert [git_output(member, "rev-parse", "HEAD") for member in members] == tips
    assert git_output(
        batch, "rev-list", "--first-parent", "--reverse", f"{base}..HEAD"
    ).splitlines() == [item["admission_commit"] for item in admitted]

    batch_tip = git_output(batch, "rev-parse", "HEAD")
    assert change_cli.main(["status", "--repository", str(batch)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["engine"]["pinned"]["version"] == old_identity["version"]
    assert status["engine"]["pinned"]["implementation"] == old_identity["implementation"]
    delivered = invoke(
        batch,
        [
            "final",
            "--deliver",
            "--target",
            str(root),
            *owner,
            "--message-file",
            str(publication_message),
        ],
        "delivered",
    )
    assert delivered["source"] == batch_tip
    assert delivered["base"] == base
    assert [item["original"] for item in delivered["members"]] == tips
    assert delivered["cleanup"]["status"] == "cleaned"
    assert delivered["engine"] == runtime_identity.identity()
    assert delivered["validation"]["final_receipt"] != old_final["receipt"]
    final = json.loads(Path(delivered["validation"]["final_receipt"]).read_text())
    assert final["valid"] is True
    review = final["delivery_review"]["inputs"]
    assert [item["changes"] for item in review["member_chain"]] == [
        [f"member-{index}"] for index in range(1, 4)
    ]
    assert review["combination_repairs"] == []
    approvals = {item["change_id"]: item for item in final["delivery_review"]["approvals"]}
    [diagnostic] = approvals["member-1"]["superseded_invalid"]
    assert diagnostic["commit"] == invalid
    assert "execution steps must cover exactly the owned requirements" in diagnostic["cause"]
    assert (
        git_output(root, "rev-parse", "HEAD", "origin/main").splitlines()
        == [delivered["delivery_commit"]] * 2
    )
    assert git_output(root, "rev-parse", "HEAD^{tree}") == git_output(
        batch, "rev-parse", "HEAD^{tree}"
    )
    assert set(git_output(root, "diff", "--name-only", base, "HEAD").splitlines()) == {
        path
        for index in range(1, 4)
        for path in (f"member-{index}.txt", f"changes/member-{index}/change.toml")
    }
    for index in range(1, 4):
        assert (root / f"member-{index}.txt").read_text() == f"member-{index}"

    cleaned = delivered["cleanup"]
    assert {item["branch"]: item["reason"] for item in cleaned["retained"]} == {
        "batch/original": "active_runtime"
    }
    assert {item["branch"]: item["outcome"] for item in cleaned["removed"]} == {
        **{f"change/member-{index}": "delivered" for index in range(1, 4)},
    }
    assert all(not member.exists() for member in members)
    assert batch.exists()
    repeated = invoke(root, ["maintenance", "cleanup", "--all-delivered"], "cleaned")
    assert [(item["branch"], item["outcome"]) for item in repeated["removed"]] == [
        ("batch/original", "delivered")
    ]
    assert not batch.exists()
    assert git_output(root, "branch", "--format=%(refname:short)") == "main"


@pytest.mark.parametrize("manual_commit", [False, True])
def test_members_after_a_conflict_are_admitted_by_batch_continue(repository, capsys, manual_commit):
    root, _ = repository
    first = ready_member(root, "first", "shared.txt", "first")
    second = ready_member(root, "second", "shared.txt", "second")
    third = ready_member(root, "third", "third.txt")
    with pytest.raises(MergeConflict) as conflict:
        lifecycle.batch_open(
            root,
            (first, second, third),
            name="wave",
            actor="Owner",
            source="Owner authorized the fixture batch",
            messages=operation_messages(3),
        )
    assert "batch-continue" in conflict.value.expected
    assert str(third) in conflict.value.expected
    batch = ops.workspace_destination(root, "batch/wave")
    capsys.readouterr()
    assert change_cli.main(["status", "--repository", str(batch)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["pending_admissions"] == [str(third)]
    assert "batch-continue" in status["next"]
    (batch / "shared.txt").write_text("both")
    git_output(batch, "add", "shared.txt")

    assert "git commit --no-edit" in conflict.value.expected
    assert install_commit_check(batch)["status"] == "active"
    before = git_output(batch, "rev-parse", "HEAD")
    refused = run_git(batch, "commit", "-m", "resolve the admission conflict")
    assert refused.returncode != 0
    assert "git commit --no-edit" in refused.stderr
    assert git_output(batch, "rev-parse", "HEAD") == before
    if manual_commit:
        git_output(batch, "commit", "--no-edit")
    result: Any = lifecycle.continue_batch(batch)

    resumed = result["resumed_admission"]
    assert [item["branch"] for item in resumed["admitted"]] == ["change/third"]
    assert (batch / "third.txt").exists()
    capsys.readouterr()
    assert change_cli.main(["status", "--repository", str(batch)]) == 0
    assert "pending_admissions" not in json.loads(capsys.readouterr().out)


def test_interrupted_admission_retries_before_the_resolution_commit(repository, monkeypatch):
    root, _ = repository
    first = ready_member(root, "first-crash", "shared.txt", "first")
    second = ready_member(root, "second-crash", "shared.txt", "second")
    third = ready_member(root, "third-crash", "third.txt")
    with pytest.raises(MergeConflict):
        lifecycle.batch_open(
            root,
            (first, second, third),
            name="crash",
            actor="Owner",
            source="Owner authorized the fixture batch",
            messages=operation_messages(3),
        )
    batch = ops.workspace_destination(root, "batch/crash")
    (batch / "shared.txt").write_text("both")
    git_output(batch, "add", "shared.txt")
    before = git_output(batch, "rev-parse", "HEAD")
    original = lifecycle.create_commit

    def explode(*_args, **_kwargs):
        raise AdmissionError("simulated crash before the resolution commit")

    monkeypatch.setattr(lifecycle, "create_commit", explode)
    with pytest.raises(AdmissionError, match="simulated crash before the resolution commit"):
        lifecycle.continue_batch(batch)
    assert git_output(batch, "rev-parse", "HEAD") == before
    assert run_git(batch, "rev-parse", "--verify", "MERGE_HEAD").returncode == 0
    monkeypatch.setattr(lifecycle, "create_commit", original)
    result: Any = lifecycle.continue_batch(batch)
    resumed = result["resumed_admission"]
    assert [item["branch"] for item in resumed["admitted"]] == ["change/third-crash"]
    assert (batch / "third.txt").is_file()
    assert git_output(batch, "rev-parse", "HEAD") != before


def test_why_gathers_one_clause_with_its_approval_and_commits(repository, capsys):
    root, _ = repository
    member = ready_member(root, "first", "first.txt", clause="RULE-001")
    capsys.readouterr()
    assert change_cli.main(["why", "RULE-001", "--repository", str(member)]) == 0
    explained = json.loads(capsys.readouterr().out)
    [revision] = explained["revisions"]
    assert revision["version"] == 1 and revision["statement"] == "The first rule."
    assert revision["decision_reason"] and revision["edit_reason"]
    [owner] = explained["changes"]
    assert owner["change_id"] == "first"
    assert owner["approval"]["source"] == "Owner confirmed the fixture outcome."
    assert [item["subject"] for item in owner["commits"]] == [
        "accept the first rule",
        "approve change first",
    ]
    assert change_cli.main(["why", "RULE-404", "--repository", str(member)]) != 0
    assert "RULE-404" in json.loads(capsys.readouterr().out.strip().splitlines()[-1])["cause"]


def test_a_member_opens_on_an_older_delivered_manifest_and_migrates_it(
    repository, monkeypatch, capsys
):
    root, _ = repository
    path = root / "signetum.toml"
    path.write_text(
        path.read_text().replace(
            'name = "test:check"\ncommand = ["true"]\n',
            'name = "test:check"\ncommand = ["true"]\nlegacy = ["removed"]\n',
        )
    )
    git_output(root, "commit", "-am", "deliver a manifest an older engine wrote")
    git_output(root, "push", "origin", "main")
    capsys.readouterr()
    assert change_cli.main(["status", "--repository", str(root)]) == 0
    assert "legacy" in json.loads(capsys.readouterr().out)["manifest"]["cause"]

    base = git_output(root, "rev-parse", "HEAD")
    opened_result: Any = ops.workspace_open(root, "change/migrating", base)

    assert opened_result["preparation"]["status"] == "unavailable"
    assert "legacy" in opened_result["manifest"]["cause"]
    migrating = Path(str(opened_result["worktree"]))
    with pytest.raises(manifest_format.UnsupportedManifestError, match="legacy"):
        lifecycle.validate(migrating, "member")
    commit_approval(migrating, "migrating")
    migrated = migrating / "signetum.toml"
    migrated.write_text(migrated.read_text().replace('legacy = ["removed"]\n', ""))
    git_output(migrating, "commit", "-am", "migrate the manifest")
    assert lifecycle.validate(migrating, "member")["status"] == "ready"
