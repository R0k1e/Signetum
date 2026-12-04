"""Queue inputs are refused before any effect; ordering and messages are deterministic."""

import json
from pathlib import Path

import pytest
from signetum import merge_queue
from signetum.operations import AdmissionError
from signetum.workspaces import WorkspaceRecord

BASE = "0" * 40


def arguments(tmp_path: Path, template: str = "Queue ${operation} ${members}.\n", **changes):
    path = tmp_path / "template.txt"
    path.write_text(template, encoding="utf-8")
    values = {
        "--actor": "Owner",
        "--source": "Owner authorized the queue",
        "--target": str(tmp_path),
        "--message-template": str(path),
        **changes,
    }
    return [item for key, value in values.items() if value is not None for item in (key, value)]


@pytest.mark.parametrize(
    ("changes", "template", "cause"),
    [
        ({"--actor": None}, "Queue.\n", "--actor"),
        ({"--source": None}, "Queue.\n", "--source"),
        ({"--actor": "  "}, "Queue.\n", "non-empty --actor and --source"),
        ({}, "Queue ${operation} ${owner}.\n", "unknown placeholders owner"),
        ({}, "Queue costs $5.\n", "valid ${name} placeholders"),
        ({}, "\n", "needs text"),
        ({"--interval": "-1"}, "Queue.\n", "cannot be negative"),
    ],
)
def test_queue_refuses_missing_authority_and_bad_templates_before_any_effect(
    tmp_path, monkeypatch, capsys, changes, template, cause
):
    monkeypatch.chdir(tmp_path)

    code = merge_queue.main(arguments(tmp_path, template, **changes))

    result = json.loads(capsys.readouterr().out)
    assert code == 2
    assert result["status"] == "invalid"
    assert cause in result["cause"]
    assert not (tmp_path / ".git").exists()


def test_a_template_renders_each_operation_and_escapes_dollars(tmp_path):
    path = tmp_path / "template.txt"
    path.write_text("chore: ${operation} ${member} into ${batch} ($$0)\n\n${subject}\n")
    template = merge_queue.load_template(path)

    rendered = merge_queue.render(
        template, operation="admit", member="change/a", batch="batch/a", subject="Add a."
    )

    assert rendered == "chore: admit change/a into batch/a ($0)\n\nAdd a.\n"
    assert merge_queue.render(template, operation="deliver").startswith("chore: deliver  into")


def test_a_message_file_without_placeholders_is_used_as_is(tmp_path):
    path = tmp_path / "message.txt"
    path.write_text("Deliver the reviewed changes.\n")
    assert merge_queue.render(merge_queue.load_template(path), operation="sync") == (
        "Deliver the reviewed changes.\n"
    )


def test_an_unreadable_template_is_refused(tmp_path):
    with pytest.raises(AdmissionError, match="unreadable"):
        merge_queue.load_template(tmp_path / "missing.txt")


def member(branch: str, parent: str | None = None) -> merge_queue.Workspace:
    record = WorkspaceRecord(
        schema_version=2, branch=branch, base=BASE, kind="member", parent=parent
    )
    return merge_queue.Workspace(branch, Path("/" + branch), BASE, record)


def test_members_are_ordered_by_branch_with_a_stacked_member_after_its_parent():
    ordered = merge_queue.Queue._ordered(
        [
            member("change/a-child", parent="change/z-parent"),
            member("change/b"),
            member("change/z-parent"),
            member("change/c-orphan", parent="change/gone"),
        ]
    )

    assert [item.branch for item in ordered] == [
        "change/b",
        "change/c-orphan",
        "change/z-parent",
        "change/a-child",
    ]


@pytest.mark.parametrize("source", ["skill", "repository"])
def test_each_operation_runs_in_its_own_process_and_returns_its_result(
    tmp_path, monkeypatch, source
):
    # A self-hosting repository runs the engine of the workspace the operation acts in.
    checkout = Path(__file__).parents[2] if source == "repository" else tmp_path
    monkeypatch.setattr(merge_queue.runtime_identity, "engine_source", lambda _: source)

    step = merge_queue.subprocess_runner(checkout)(checkout, "maintenance", ["no-such-command"])

    assert step.code == 2
    assert step.status == "invalid"
    assert step.document["operation"] == "no-such-command"
