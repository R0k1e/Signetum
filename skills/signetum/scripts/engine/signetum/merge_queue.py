"""Merge queue: deliver what passed ready, round by round, through the existing operations.

The queue adds scheduling only. Every effect is one of the existing operations,
run as its own process with the engine that operation would use, so their
receipts, operation records, bindings, locks and authorization checks stay where
they are. The queue keeps one machine-local state file naming its batch, written
before the batch is opened, and holds one lock per repository.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import string
import subprocess  # nosec B404 -- fixed argument vectors, never a shell
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from signetum import runtime_identity
from signetum.gate_records import failed_tip, pending_admissions
from signetum.git import git_output, run_git
from signetum.lifecycle import ready_evidence
from signetum.operation_cli import OperationParser, error_category
from signetum.operation_records import load_index
from signetum.operations import (
    EXIT_CODES,
    AdmissionError,
    InfrastructureError,
    OperationError,
    OperationResult,
    OperationStatus,
)
from signetum.policy import delivery_policy
from signetum.workspace_operations import fresh_delivery
from signetum.workspaces import (
    WorkspaceError,
    WorkspaceRecord,
    batch_held,
    branch_checkouts,
    read_record,
    state_root,
)

# Where a self-hosting repository keeps its engine; batch-open uses the same location.
REPOSITORY_ENGINE = Path("skills/signetum/scripts/engine")
PLACEHOLDERS = frozenset({"operation", "member", "members", "batch", "subject"})
_PROGRAM = (
    "import sys; from importlib import import_module; p = sys.argv.pop(1); "
    "p and sys.path.insert(0, p); m = import_module('signetum.' + sys.argv.pop(1)); "
    "run = m.queue_main if m.__name__ == 'signetum.lifecycle' else m.main; "
    "raise SystemExit(run(sys.argv[1:]))"
)
STATE_SCHEMA = 1


@dataclass(frozen=True)
class Step:
    """One existing operation's exit code and structured result."""

    code: int
    document: dict[str, object]

    @property
    def status(self) -> str:
        return str(self.document.get("status", ""))

    @property
    def passed(self) -> bool:
        return self.code == 0 and self.status == "passed"

    def cause(self) -> dict[str, object]:
        return {
            key: self.document[key]
            for key in ("status", "cause", "expected", "log")
            if key in self.document
        }


class Runner(Protocol):
    def __call__(self, cwd: Path, module: str, arguments: Sequence[str]) -> Step: ...


def subprocess_runner(primary: Path) -> Runner:
    """Run each operation as its own process with the engine that operation would use.

    A self-hosting repository runs every operation with the engine of the workspace
    it acts in, as its recipes do; an installed Skill runs this same engine.
    """

    self_hosted = runtime_identity.engine_source(primary) == "repository"

    def run(cwd: Path, module: str, arguments: Sequence[str]) -> Step:
        python, engine = Path(sys.executable), ""
        if self_hosted:
            candidate = cwd / ".venv/bin/python"
            if candidate.is_file() and (cwd / REPOSITORY_ENGINE / "signetum").is_dir():
                python, engine = candidate, str(cwd / REPOSITORY_ENGINE)
        completed = subprocess.run(  # noqa: S603 # nosec B603 -- prepared interpreter, fixed program
            [str(python), "-I", "-B", "-c", _PROGRAM, engine, module, *arguments],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
        sys.stderr.write(completed.stderr)
        return Step(completed.returncode, _last_document(completed.stdout, completed.stderr))

    return run


def _last_document(stdout: str, stderr: str) -> dict[str, object]:
    for line in reversed(stdout.splitlines()):
        try:
            document = json.loads(line)
        except ValueError:
            continue
        if isinstance(document, dict):
            return document
    raise InfrastructureError(
        "operation returned no structured result: " + (stderr.strip() or stdout.strip())[-2000:]
    )


@dataclass(frozen=True)
class Settings:
    repository: Path
    target: Path
    actor: str
    source: str
    template: string.Template
    once: bool = False
    interval: float = 60.0
    push_retries: int = 3
    retry_delay: float = 5.0


@dataclass(frozen=True)
class Workspace:
    branch: str
    path: Path
    head: str
    record: WorkspaceRecord


@dataclass
class Report:
    number: int
    fields: dict[str, object] = field(default_factory=dict)
    admitted: list[dict[str, object]] = field(default_factory=list)
    skipped: list[dict[str, object]] = field(default_factory=list)
    synchronizations: list[dict[str, object]] = field(default_factory=list)
    status: OperationStatus = OperationStatus.PASSED
    cause: str | None = None
    expected: str | None = None

    def finish(
        self,
        outcome: str,
        next_action: str,
        *,
        status: OperationStatus = OperationStatus.PASSED,
        cause: str | None = None,
        expected: str | None = None,
    ) -> Report:
        self.fields["outcome"] = outcome
        self.fields["next"] = next_action
        self.status, self.cause, self.expected = status, cause, expected
        return self

    def document(self) -> dict[str, object]:
        return OperationResult(
            "queue",
            self.status,
            {
                "pass": self.number,
                "admitted": self.admitted,
                "skipped": self.skipped,
                **(
                    {"batch_synchronizations": self.synchronizations}
                    if self.synchronizations
                    else {}
                ),
                **self.fields,
            },
            self.cause,
            self.expected,
        ).document()


class Stopped(Exception):
    """The queue was asked to stop between two operations."""


def _proof_commit(document: dict[str, object]) -> str:
    proof = document.get("proof")
    return str(proof.get("commit")) if isinstance(proof, dict) else ""


def _status(step: Step) -> OperationStatus:
    try:
        return OperationStatus(step.status)
    except ValueError:
        return OperationStatus.FAILED


def _items(value: object) -> list[object]:
    return list(value) if isinstance(value, list) else []


def load_template(path: Path) -> string.Template:
    """Read the caller's commit message template and refuse unknown placeholders."""

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise AdmissionError(f"message template is unreadable: {path}") from error
    template = string.Template(text)
    if not text.strip() or not template.is_valid():
        raise AdmissionError(
            "message template needs text and valid ${name} placeholders; write $$ for $"
        )
    unknown = sorted(set(template.get_identifiers()) - PLACEHOLDERS)
    if unknown:
        raise AdmissionError(
            f"message template names unknown placeholders {', '.join(unknown)}; "
            f"use {', '.join(sorted(PLACEHOLDERS))}"
        )
    return template


def render(template: string.Template, **values: str) -> str:
    return template.substitute({name: values.get(name, "") for name in PLACEHOLDERS})


class Queue:
    def __init__(
        self,
        settings: Settings,
        runner: Runner,
        *,
        sleep: Callable[[float], None] = time.sleep,
        emit: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        self.settings = settings
        self.repository = settings.repository
        self.runner = runner
        self.sleep = sleep
        self.emit = emit or (lambda document: print(json.dumps(document, sort_keys=True)))
        self.stop = False
        self.root = state_root(self.repository)
        self.state_path = self.root / "queue" / "state.json"
        self.delivery_branch = delivery_policy(self.repository).branch

    # -- state -----------------------------------------------------------------

    def _state(self) -> dict[str, object]:
        try:
            document = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema_version": STATE_SCHEMA, "batch_branch": None, "skipped": {}}
        except (OSError, ValueError) as error:
            raise AdmissionError(f"queue state is unreadable: {self.state_path}") from error
        if not isinstance(document, dict) or document.get("schema_version") != STATE_SCHEMA:
            raise AdmissionError(f"queue state is invalid: {self.state_path}")
        return document

    def _save(self, state: dict[str, object]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".state-", dir=self.state_path.parent)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(state, indent=2, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.state_path)

    def _skipped(self, state: dict[str, object]) -> dict[str, dict[str, object]]:
        skipped = state.setdefault("skipped", {})
        if not isinstance(skipped, dict):
            raise AdmissionError(f"queue state is invalid: {self.state_path}")
        return skipped

    # -- reading workspaces ----------------------------------------------------

    def _workspaces(self) -> list[Workspace]:
        found = []
        for name, path, head in branch_checkouts(self.repository):
            if name == self.delivery_branch or not path.is_dir():
                continue
            try:
                record = read_record(self.root, name)
            except WorkspaceError:
                continue
            found.append(Workspace(name, path, head, record))
        return sorted(found, key=lambda item: item.branch)

    def _ancestor(self, ancestor: str, descendant: str) -> bool:
        completed = run_git(self.repository, "merge-base", "--is-ancestor", ancestor, descendant)
        if completed.returncode not in (0, 1):
            raise AdmissionError(completed.stderr.strip() or "cannot compare history")
        return completed.returncode == 0

    def _admissions(self, batch: str, head: str | None = None) -> list[dict[str, object]]:
        """Completed admissions of a batch, in the order its history merged them."""

        documents = [
            document
            for document in load_index(self.repository).by_id.values()
            if document.get("kind") == "admission"
            and document.get("branch") == batch
            and document.get("status") == "completed"
            and isinstance(document.get("proof"), dict)
        ]
        if head is None:
            return documents
        order = git_output(
            self.repository, "rev-list", "--first-parent", "--reverse", head
        ).splitlines()
        position = {commit: index for index, commit in enumerate(order)}
        merged = [document for document in documents if _proof_commit(document) in position]
        return sorted(merged, key=lambda item: position[_proof_commit(item)])

    def _claimed(self, batches: list[Workspace], own: str | None) -> set[str]:
        """Member branches another open batch admitted or still owes an admission."""

        claimed: set[str] = set()
        index = load_index(self.repository).by_id.values()
        for batch in batches:
            if batch.branch == own:
                continue
            claimed.update(batch.record.members)
            claimed.update(
                str(document.get("member"))
                for document in index
                if document.get("kind") == "admission" and document.get("branch") == batch.branch
            )
            for path in pending_admissions(self.repository, batch.branch):
                claimed.update(
                    name
                    for name, checkout, _ in branch_checkouts(self.repository)
                    if checkout == path
                )
        return claimed

    def _clean(self, path: Path) -> bool:
        return not git_output(path, "status", "--porcelain")

    def _subject(self, commit: str) -> str:
        return git_output(self.repository, "log", "-1", "--format=%s", commit)

    @staticmethod
    def _ordered(members: list[Workspace]) -> list[Workspace]:
        """Branch order, except that a stacked member follows its parent."""

        names = {member.branch for member in members}
        remaining = sorted(members, key=lambda item: item.branch)
        ordered: list[Workspace] = []
        while remaining:
            placed = {item.branch for item in ordered}
            following = next(
                (
                    item
                    for item in remaining
                    if item.record.parent not in names or item.record.parent in placed
                ),
                remaining[0],  # A cycle cannot be recorded; fall back to branch order.
            )
            ordered.append(following)
            remaining.remove(following)
        return ordered

    # -- running operations ----------------------------------------------------

    def _check_stop(self) -> None:
        if self.stop:
            raise Stopped

    def _run(
        self, cwd: Path, module: str, arguments: Sequence[str], *, message: str | None = None
    ) -> Step:
        self._check_stop()
        if message is None:
            return self.runner(cwd, module, arguments)
        with tempfile.TemporaryDirectory(prefix="signetum-queue-") as directory:
            path = Path(directory) / "message.txt"
            path.write_text(message, encoding="utf-8")
            return self.runner(cwd, module, [*arguments, "--message-file", str(path)])

    def _message(self, operation: str, **values: str) -> str:
        return render(self.settings.template, operation=operation, **values)

    def _withdraw(self, batch: Path, tip: str) -> Step:
        return self._run(
            batch, "maintenance", ["admission-withdraw", "--batch", str(batch), "--tip", tip]
        )

    # -- one pass ----------------------------------------------------------------

    def run_pass(self, number: int) -> Report:
        report = Report(number)
        try:
            return self._pass(report)
        except Stopped:
            return report.finish("stopped", "Run queue again to resume; it continues its batch.")

    def _pass(self, report: Report) -> Report:
        state = self._state()
        _, delivered = fresh_delivery(self.repository)
        delivery = state.get("delivery")
        if state.get("phase") == "delivered" and isinstance(delivery, dict):
            report.fields["resumed"] = True
            report.fields.update(delivery)
            return self._finish_cleanup(report, state)
        workspaces = self._workspaces()
        batch = self._own(state, "batch_branch", workspaces)
        if batch is not None and self._delivered(batch, delivered):
            # An interrupted pass published it; finish what follows delivery.
            report.fields["resumed"] = True
            return self._after_delivery(report, state, batch, None)
        batches = self._open_batches(workspaces, delivered)
        busy = [item.branch for item in batches if batch_held(self.repository, item.branch)]
        if busy:
            report.fields["busy_batches"] = busy
            return report.finish(
                "waiting", "A batch operation such as final is running; the next pass continues."
            )
        if batch is None:
            # A batch opened while the previous final ran is this pass's batch.
            batch = self._own(state, "next_branch", workspaces)
            if batch is not None:
                state.update(batch_branch=batch.branch, next_branch=None)
                self._save(state)
        if batch is not None:
            report.fields["resumed"] = True
            blocked = self._recover(report, batch)
            if blocked is not None:
                return blocked
            head = git_output(batch.path, "rev-parse", "HEAD")
            if read_record(self.root, batch.branch).base != delivered and self._admissions(
                batch.branch, head
            ):
                # Merge the delivery before admitting more, so a member that conflicts
                # with it stops at its own admission rather than at this synchronization.
                blocked = self._sync_batch(report, batch, delivered)
                if blocked is not None:
                    return blocked
        claimed = self._claimed(batches, batch.branch if batch else None)
        candidates = self._candidates(workspaces, claimed, delivered, state, batch)
        if batch is None:
            if not candidates:
                return report.finish(
                    "waiting", "No open member holds passing ready evidence on its tip."
                )
            batch, candidates = self._open(report, state, "batch_branch", candidates)
            if batch is None:
                return report.finish(
                    "waiting", "No ready member could open a batch; see skipped for causes."
                )
        for member in candidates:
            if not self._admit(report, state, batch, member):
                break
        head = git_output(batch.path, "rev-parse", "HEAD")
        report.fields["batch"] = str(batch.path)
        report.fields["batch_branch"] = batch.branch
        if not self._admissions(batch.branch, head):
            return report.finish(
                "waiting", "The open batch has no admitted member yet; it stays for the next pass."
            )
        return self._deliver(report, state, batch)

    def _open_batches(self, workspaces: list[Workspace], delivered: str) -> list[Workspace]:
        return [
            item
            for item in workspaces
            if item.record.kind == "batch" and not self._delivered(item, delivered)
        ]

    def _delivered(self, workspace: Workspace, delivered: str) -> bool:
        head = git_output(workspace.path, "rev-parse", "HEAD")
        return head != workspace.record.base and self._ancestor(head, delivered)

    def _own(
        self, state: dict[str, object], key: str, workspaces: list[Workspace]
    ) -> Workspace | None:
        branch = state.get(key)
        if not isinstance(branch, str):
            return None
        found = next((item for item in workspaces if item.branch == branch), None)
        if found is None or found.record.kind != "batch":
            # Never opened, cleaned up or abandoned: nothing of it remains to resume.
            state[key] = None
            self._save(state)
            return None
        return found

    def _recover(self, report: Report, batch: Workspace) -> Report | None:
        """Withdraw an admission an interrupted queue left pending; stop at any other merge."""

        pending = [
            document
            for document in load_index(self.repository).by_id.values()
            if document.get("status") == "pending" and document.get("branch") == batch.branch
        ]
        for document in pending:
            kind = document.get("kind")
            if kind != "admission":
                return report.finish(
                    "blocked",
                    f"Finish the pending {kind} operation in {batch.path}, then run queue again.",
                    status=OperationStatus.CONFLICT,
                    cause=f"{batch.branch} holds a pending {kind} operation",
                    expected=f"batch-continue --batch {batch.path}",
                )
            tip = str(document.get("source"))
            withdrawn = self._withdraw(batch.path, tip)
            if not withdrawn.passed:
                return report.finish(
                    "blocked",
                    f"Inspect status in {batch.path}.",
                    status=_status(withdrawn),
                    cause=str(withdrawn.document.get("cause")),
                    expected=str(withdrawn.document.get("expected")),
                )
            report.skipped.append(
                {
                    "branch": str(document.get("member")),
                    "tip": tip,
                    "reason": "interrupted",
                    "cause": "an interrupted admission was withdrawn; it is retried this pass",
                }
            )
        if run_git(batch.path, "rev-parse", "--verify", "--quiet", "MERGE_HEAD").returncode == 0:
            return report.finish(
                "blocked",
                f"Finish the open merge in {batch.path} with batch-continue, then run queue.",
                status=OperationStatus.CONFLICT,
                cause=f"{batch.branch} has an open merge the queue did not start",
                expected=f"batch-continue --batch {batch.path}",
            )
        return None

    def _candidates(
        self,
        workspaces: list[Workspace],
        claimed: set[str],
        delivered: str,
        state: dict[str, object],
        batch: Workspace | None,
    ) -> list[Workspace]:
        """Clean, undelivered members holding ready evidence on their tip.

        A member whose ready passed on an earlier delivery tip is admitted as it is.
        """

        skipped = self._skipped(state)
        batch_head = git_output(batch.path, "rev-parse", "HEAD") if batch else None
        found = []
        for member in workspaces:
            if member.record.kind != "member" or member.branch in claimed:
                continue
            head = member.head
            if self._ancestor(head, delivered):
                continue  # Delivered already.
            if batch_head is not None and self._ancestor(head, batch_head):
                continue
            remembered = skipped.get(member.branch)
            if isinstance(remembered, dict) and remembered.get("tip") == head:
                continue
            if not self._clean(member.path) or ready_evidence(member.path) is None:
                continue
            found.append(member)
        return self._ordered(found)

    def _skip(
        self,
        report: Report,
        state: dict[str, object],
        branch: str,
        tip: str,
        reason: str,
        detail: dict[str, object],
    ) -> None:
        report.skipped.append({"branch": branch, "tip": tip, "reason": reason, **detail})
        self._skipped(state)[branch] = {"tip": tip, "reason": reason}
        self._save(state)

    def _batch_name(self, member: Workspace) -> str:
        task = member.branch.split("/", 1)[-1].replace("/", "-").lower()
        task = re.sub(r"[^a-z0-9-]+", "-", task).strip("-")[:96].strip("-") or "queue"
        name, suffix = task, 1
        while (
            run_git(
                self.repository, "rev-parse", "--verify", "--quiet", f"refs/heads/batch/{name}"
            ).returncode
            == 0
        ):
            suffix += 1
            tail = f"-{suffix}"
            name = task[: 96 - len(tail)].strip("-") + tail
        return name

    def _open(
        self, report: Report, state: dict[str, object], key: str, candidates: list[Workspace]
    ) -> tuple[Workspace | None, list[Workspace]]:
        """Open a batch with the first candidate that batch-open accepts."""

        for position, member in enumerate(candidates):
            name = self._batch_name(member)
            branch = f"batch/{name}"
            # Recorded before the batch exists, so an interrupted queue finds it again.
            state[key] = branch
            self._save(state)
            step = self._run(
                self.repository,
                "lifecycle",
                [
                    "batch-open",
                    "--actor",
                    self.settings.actor,
                    "--source",
                    self.settings.source,
                    "--name",
                    name,
                    "--member",
                    str(member.path),
                ],
                message=self._message(
                    "admit",
                    member=member.branch,
                    members=member.branch,
                    batch=branch,
                    subject=self._subject(member.head),
                ),
            )
            opened = next((item for item in self._workspaces() if item.branch == branch), None)
            if opened is None:
                state[key] = None
                self._save(state)
                self._skip(report, state, member.branch, member.head, "refused", step.cause())
                continue
            target = report.fields if key == "batch_branch" else self._next_fields(report)
            target["opened"] = branch
            if step.passed:
                self._admitted(report, key, member, step)
            elif not self._handle_refusal(report, state, key, opened, member, step):
                return opened, []
            return opened, candidates[position + 1 :]
        return None, []

    @staticmethod
    def _next_fields(report: Report) -> dict[str, object]:
        fields = report.fields.setdefault("next_batch", {"admitted": []})
        if not isinstance(fields, dict):
            raise AdmissionError("queue report next_batch is malformed")
        return fields

    def _admitted(self, report: Report, key: str, member: Workspace, step: Step) -> None:
        admitted = step.document.get("admitted")
        commit = None
        if isinstance(admitted, list) and admitted and isinstance(admitted[-1], dict):
            commit = admitted[-1].get("admission_commit")
        entry = {"branch": member.branch, "tip": member.head, "admission_commit": commit}
        if key == "batch_branch":
            report.admitted.append(entry)
            return
        listed = self._next_fields(report)["admitted"]
        if isinstance(listed, list):
            listed.append(entry)

    def _admit(
        self,
        report: Report,
        state: dict[str, object],
        batch: Workspace,
        member: Workspace,
        key: str = "batch_branch",
    ) -> bool:
        step = self._run(
            batch.path,
            "lifecycle",
            ["batch-admit", "--batch", str(batch.path), "--member", str(member.path)],
            message=self._message(
                "admit",
                member=member.branch,
                members=member.branch,
                batch=batch.branch,
                subject=self._subject(member.head),
            ),
        )
        if step.passed:
            self._admitted(report, key, member, step)
            return True
        return self._handle_refusal(report, state, key, batch, member, step)

    def _handle_refusal(
        self,
        report: Report,
        state: dict[str, object],
        key: str,
        batch: Workspace,
        member: Workspace,
        step: Step,
    ) -> bool:
        """Skip a member whose admission did not complete; False stops admitting."""

        if step.status == "conflict":
            withdrawn = self._withdraw(batch.path, member.head)
            if not withdrawn.passed:
                report.fields["withdrawal"] = {"batch": batch.branch, **withdrawn.cause()}
                return False
            self._skip(
                report,
                state,
                member.branch,
                member.head,
                "conflict",
                {
                    **step.cause(),
                    "withdrawn": withdrawn.document.get("outcome"),
                    # The merge was withdrawn, so the admission's own recovery no longer applies.
                    "expected": (
                        f"resolve it in a batch: batch-admit --batch <batch> --member "
                        f"{member.path}, resolve, then batch-continue; or run maintenance "
                        f"workspace-sync in {member.path}, resolve, and run ready there"
                    ),
                },
            )
            return True
        head = git_output(batch.path, "rev-parse", "HEAD")
        if any(
            document.get("source") == member.head
            for document in self._admissions(batch.branch, head)
        ):
            # The merge landed but its batch gate did not pass; the batch keeps it.
            self._admitted(report, key, member, step)
            report.fields["gate"] = {"batch": batch.branch, "branch": member.branch, **step.cause()}
            return False
        if step.status == "infrastructure_error":
            report.fields["infrastructure"] = {"branch": member.branch, **step.cause()}
            return False
        self._skip(report, state, member.branch, member.head, "refused", step.cause())
        return True

    # -- delivery ----------------------------------------------------------------

    def _final_receipt(self, base: str, tip: str) -> bool:
        for path in (self.root / "validation").glob("final-*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (
                isinstance(payload, dict)
                and payload.get("source") == tip
                and payload.get("base") == base
                and payload.get("valid") is True
            ):
                return True
        return False

    def _delivery_message(self, state: dict[str, object], batch: Workspace, tip: str) -> str:
        stored = state.get("delivery_message")
        if isinstance(stored, dict) and stored.get("tip") == tip:
            return str(stored["message"])
        admissions = self._admissions(batch.branch, tip)
        members = list(dict.fromkeys(str(item.get("member")) for item in admissions))
        subjects = [self._subject(str(item.get("source"))) for item in admissions]
        message = self._message(
            "deliver",
            member=members[0] if len(members) == 1 else "",
            members=" ".join(members),
            batch=batch.branch,
            subject="; ".join(dict.fromkeys(subjects)),
        )
        state["delivery_message"] = {"tip": tip, "message": message}
        self._save(state)
        return message

    def _sync_batch(self, report: Report, batch: Workspace, delivered: str) -> Report | None:
        step = self._run(
            batch.path,
            "maintenance",
            ["workspace-sync"],
            message=self._message(
                "sync",
                member=batch.branch,
                members=batch.branch,
                batch=batch.branch,
                subject=self._subject(delivered),
            ),
        )
        report.synchronizations.append(
            {"delivered": delivered, **step.cause(), "outcome": step.document.get("outcome")}
        )
        if step.passed:
            return None
        if step.status == "conflict":
            return report.finish(
                "blocked",
                f"Resolve the delivery merge in {batch.path} and run batch-continue --batch "
                f"{batch.path}; then run queue again.",
                status=OperationStatus.CONFLICT,
                cause=str(step.document.get("cause")),
                expected=f"batch-continue --batch {batch.path}",
            )
        return report.finish(
            "blocked",
            "Inspect the batch synchronization result; then run queue again.",
            status=_status(step),
            cause=str(step.document.get("cause")),
            expected=str(step.document.get("expected")),
        )

    def _final(
        self, report: Report, state: dict[str, object], batch: Workspace, message: str
    ) -> Step:
        """Run final --deliver while gathering members that pass ready into the next batch."""

        settings = self.settings
        outcome: list[Step | BaseException] = []

        def final() -> None:
            try:
                outcome.append(
                    self.runner(
                        batch.path,
                        "lifecycle",
                        [
                            "final",
                            "--deliver",
                            "--target",
                            str(settings.target),
                            "--actor",
                            settings.actor,
                            "--source",
                            settings.source,
                            "--message-file",
                            str(path),
                        ],
                    )
                )
            except BaseException as error:  # re-raised in the queue thread
                outcome.append(error)

        self._check_stop()
        with tempfile.TemporaryDirectory(prefix="signetum-queue-") as directory:
            path = Path(directory) / "message.txt"
            path.write_text(message, encoding="utf-8")
            worker = threading.Thread(target=final, name="signetum-queue-final", daemon=True)
            worker.start()
            while worker.is_alive():
                worker.join(max(settings.interval, 0.05))
                if worker.is_alive() and not self.stop:
                    try:
                        self._gather(report, state, batch)
                    except Stopped:
                        pass
                    except (OperationError, ValueError, OSError) as error:
                        self._next_fields(report)["error"] = str(error)[-2000:]
        result = outcome[0]
        if isinstance(result, BaseException):
            raise result
        return result

    def _gather(self, report: Report, state: dict[str, object], current: Workspace) -> None:
        """Admit members that pass ready while final runs into the next batch.

        The next batch is based on the same delivery tip as the running one; it merges
        that delivery before its own final.
        """

        workspaces = self._workspaces()
        delivered = git_output(
            self.repository, "rev-parse", f"refs/remotes/origin/{self.delivery_branch}"
        )
        following = self._own(state, "next_branch", workspaces)
        batches = self._open_batches(workspaces, delivered)
        if any(
            batch_held(self.repository, item.branch)
            for item in batches
            if item.branch != current.branch
        ):
            return
        claimed = self._claimed(batches, following.branch if following else None)
        candidates = self._candidates(workspaces, claimed, delivered, state, following)
        if not candidates:
            return
        if following is None:
            following, candidates = self._open(report, state, "next_branch", candidates)
            if following is None:
                return
        self._next_fields(report)["batch_branch"] = following.branch
        for member in candidates:
            if not self._admit(report, state, following, member, "next_branch"):
                return

    def _deliver(self, report: Report, state: dict[str, object], batch: Workspace) -> Report:
        settings = self.settings
        for _ in range(3):
            _, delivered = fresh_delivery(self.repository)
            record = read_record(self.root, batch.branch)
            if delivered != record.base:
                blocked = self._sync_batch(report, batch, delivered)
                if blocked is not None:
                    return blocked
                record = read_record(self.root, batch.branch)
            tip = git_output(batch.path, "rev-parse", "HEAD")
            if failed_tip(batch.path, batch.branch, None) == tip:
                return report.finish(
                    "batch_failed",
                    "A gate failed on this batch tip. Fix a member defect in its workspace and "
                    "run ready; the queue admits its new tip. Fix a combination defect in the "
                    "batch. Then the queue runs final again.",
                    status=OperationStatus.FAILED,
                    cause=f"the last gate on {batch.branch} failed at {tip}",
                    expected="repair the failure, then run queue again",
                )
            message = self._delivery_message(state, batch, tip)
            step = None
            if self._final_receipt(record.base, tip):
                # A final that passed before an interruption or a failed push is reused.
                step = self._publish(batch, record.base, tip, message)
                if step.status == "invalid":
                    step = None
            if step is None:
                step = self._final(report, state, batch, message)
                report.fields["final"] = {**step.cause(), "outcome": step.document.get("outcome")}
            attempts = 0
            while (
                not step.passed
                and self._final_receipt(record.base, tip)
                and attempts < settings.push_retries
            ):
                # Final passed and publication did not: retry it alone, with backoff.
                self._pause(settings.retry_delay * 2**attempts)
                attempts += 1
                _, delivered = fresh_delivery(self.repository)
                if delivered != record.base and not self._ancestor(tip, delivered):
                    break
                step = self._publish(batch, record.base, tip, message)
            report.fields["publication_attempts"] = attempts
            if step.passed:
                return self._after_delivery(report, state, batch, step.document)
            _, delivered = fresh_delivery(self.repository)
            if delivered != record.base and not self._ancestor(tip, delivered):
                continue  # Another delivery landed first: merge it and qualify again.
            if self._final_receipt(record.base, tip):
                return report.finish(
                    "publication_failed",
                    "Final passed; publication did not. Run queue again to retry it.",
                    status=_status(step),
                    cause=str(step.document.get("cause")),
                    expected=str(step.document.get("expected")),
                )
            return report.finish(
                "final_failed",
                "Final failed. Fix a member defect in its workspace and run ready; the queue "
                "admits its new tip. Fix a combination defect in the batch.",
                status=_status(step),
                cause=str(step.document.get("cause")),
                expected=str(step.document.get("expected")),
            )
        return report.finish(
            "waiting",
            "The delivery branch kept advancing; the next pass qualifies the batch again.",
        )

    def _publish(self, batch: Workspace, base: str, tip: str, message: str) -> Step:
        return self._run(
            batch.path,
            "lifecycle",
            ["batch-deliver", str(batch.path), str(self.settings.target), base, tip],
            message=message,
        )

    def _pause(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not self.stop and time.monotonic() < deadline:
            self.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
        self._check_stop()

    # -- after delivery ------------------------------------------------------------

    def _after_delivery(
        self,
        report: Report,
        state: dict[str, object],
        batch: Workspace,
        delivery: dict[str, object] | None,
    ) -> Report:
        """Clean up after a delivery.

        Remaining members stay on their tip: one whose ready passed on an earlier
        delivery tip is admitted as it is, so synchronizing it would only void that
        evidence.
        """

        report.fields["batch"] = str(batch.path)
        report.fields["batch_branch"] = batch.branch
        report.fields["delivery"] = {
            "delivery_commit": (
                delivery["delivery_commit"]
                if delivery is not None
                else fresh_delivery(self.repository)[1]
            ),
            "members": list(
                dict.fromkeys(
                    str(item.get("member"))
                    for item in self._admissions(
                        batch.branch, git_output(batch.path, "rev-parse", "HEAD")
                    )
                )
            ),
        }
        state["phase"] = "delivered"
        state["delivery"] = {
            key: report.fields[key] for key in ("batch", "batch_branch", "delivery")
        }
        self._save(state)
        return self._finish_cleanup(report, state)

    def _finish_cleanup(self, report: Report, state: dict[str, object]) -> Report:
        try:
            cleanup = self._run(self.settings.target, "maintenance", ["cleanup", "--all-delivered"])
        except (OperationError, OSError) as error:
            status, expected = error_category(error)
            cleanup = Step(
                EXIT_CODES[status],
                {"status": status.value, "cause": str(error), "expected": expected},
            )
        report.fields["cleanup"] = {
            "status": cleanup.document.get("outcome") if cleanup.passed else cleanup.status,
            "retained": cleanup.document.get("retained", []),
            **({"hint": cleanup.document["hint"]} if "hint" in cleanup.document else {}),
            "previous_saved": {
                item["branch"]: item["previous_saved"]
                for item in _items(cleanup.document.get("removed"))
                if isinstance(item, dict) and "previous_saved" in item
            },
            "saved": {
                item["branch"]: item["saved"]
                for item in _items(cleanup.document.get("removed"))
                if isinstance(item, dict) and "saved" in item
            },
            "removed": [
                item.get("branch")
                for item in _items(cleanup.document.get("removed"))
                if isinstance(item, dict)
            ],
            **({} if cleanup.passed else cleanup.cause()),
        }
        following = state.get("next_branch")
        self._save(
            {
                "schema_version": STATE_SCHEMA,
                "batch_branch": following if isinstance(following, str) else None,
                "next_branch": None,
                "skipped": {},
            }
        )
        if isinstance(following, str):
            self._next_fields(report)["batch_branch"] = following
        return report.finish(
            "delivered",
            f"{following} holds members that passed ready during final; the next pass "
            "synchronizes and delivers it."
            if isinstance(following, str)
            else "Waiting for members to pass ready.",
        )

    # -- the loop --------------------------------------------------------------------

    def run(self) -> int:
        number = 0
        code = 0
        while True:
            number += 1
            try:
                report = self.run_pass(number)
            except Exception as error:
                status, expected = error_category(error)
                report = Report(number).finish(
                    "error",
                    "Inspect the cause; the next pass resumes the batch.",
                    status=status,
                    cause=str(error)[-2000:],
                    expected=expected,
                )
            self.emit(report.document())
            code = EXIT_CODES[report.status]
            if self.settings.once or self.stop or report.fields.get("outcome") == "stopped":
                return code
            if report.fields.get("outcome") != "delivered":
                try:
                    self._pause(self.settings.interval)
                except Stopped:
                    return code


@contextmanager
def queue_lock(repository: Path) -> Iterator[None]:
    """One queue per repository; a second one refuses, naming the holder."""

    path = state_root(repository) / "queue" / "lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            handle.seek(0)
            holder = handle.read().strip() or "another process"
            raise AdmissionError(
                f"a queue already runs for this repository: {holder}",
                expected="stop that queue, or let it deliver",
            ) from error
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid {os.getpid()} since {datetime.now(UTC).isoformat()}\n")
        handle.flush()
        yield
    finally:
        handle.close()


def _parser() -> argparse.ArgumentParser:
    parser = OperationParser(
        prog="queue",
        description=(
            "Deliver what passed ready, round by round: open a batch with the ready members, "
            "admit the others, run final --deliver and clean up. Members that passed ready on "
            "an earlier delivery tip are admitted as they are. Members whose admission "
            "conflicts or is refused are skipped and "
            "reported. Authority is only the --actor and --source given."
        ),
    )
    parser.add_argument("--actor", required=True, help="Owner who authorized delivery.")
    parser.add_argument("--source", required=True, help="Where the owner authorized it.")
    parser.add_argument(
        "--target", type=Path, required=True, help="Existing delivery worktree directory."
    )
    parser.add_argument(
        "--message-template",
        type=Path,
        required=True,
        help=(
            "Commit message template for every commit the queue causes; placeholders "
            "${operation} (admit, deliver or sync), ${member}, ${members}, ${batch} and "
            "${subject}. A file without placeholders is used as is."
        ),
    )
    parser.add_argument("--once", action="store_true", help="Stop after one pass.")
    parser.add_argument(
        "--interval", type=float, default=60.0, help="Seconds between passes (default 60)."
    )
    parser.add_argument(
        "--push-retries",
        type=int,
        default=3,
        help="Publication retries after a passing final (default 3).",
    )
    parser.add_argument(
        "--retry-delay",
        type=float,
        default=5.0,
        help="First publication retry delay in seconds, doubling each time (default 5).",
    )
    return parser


def settings_from(repository: Path, supplied: Sequence[str]) -> Settings:
    parsed = _parser().parse_args(list(supplied))
    if not parsed.actor.strip() or not parsed.source.strip():
        raise AdmissionError("queue requires a non-empty --actor and --source")
    if not parsed.target.is_dir():
        raise AdmissionError(f"--target must be an existing delivery worktree: {parsed.target}")
    if parsed.interval < 0 or parsed.push_retries < 0 or parsed.retry_delay < 0:
        raise AdmissionError("--interval, --push-retries and --retry-delay cannot be negative")
    return Settings(
        repository=repository,
        target=parsed.target.resolve(),
        actor=parsed.actor,
        source=parsed.source,
        template=load_template(parsed.message_template),
        once=parsed.once,
        interval=parsed.interval,
        push_retries=parsed.push_retries,
        retry_delay=parsed.retry_delay,
    )


def run(
    settings: Settings,
    runner: Runner | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
    emit: Callable[[dict[str, object]], None] | None = None,
) -> int:
    queue = Queue(
        settings, runner or subprocess_runner(settings.repository), sleep=sleep, emit=emit
    )

    def stop(_signal: int, _frame: object) -> None:
        queue.stop = True

    previous = {number: signal.signal(number, stop) for number in (signal.SIGTERM, signal.SIGINT)}
    try:
        with queue_lock(settings.repository):
            return queue.run()
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def main(arguments: list[str] | None = None) -> int:
    supplied = sys.argv[1:] if arguments is None else arguments
    repository = Path.cwd().resolve()
    try:
        return run(settings_from(repository, supplied))
    except (AdmissionError, WorkspaceError, OSError) as error:
        status, expected = error_category(error)
        document = OperationResult(
            "queue", status, {"next_command": "signetum queue --help"}, str(error), expected
        ).document()
        print(f"queue: {error}", file=sys.stderr)
        print(json.dumps(document, sort_keys=True))
        return EXIT_CODES[status]


if __name__ == "__main__":
    raise SystemExit(main())
