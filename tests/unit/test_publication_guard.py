"""The pre-push guard admits only the negotiated update and keeps the repository's own hook."""

import io
import sys

import pytest
from signetum import publication_guard

REF, BASE, NEW = "refs/heads/main", "1" * 40, "2" * 40


def guard(monkeypatch, rows: str, original: str, *arguments: str) -> int:
    monkeypatch.setattr(sys, "argv", ["guard", REF, BASE, NEW, original, *arguments])
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(rows.encode())))
    return publication_guard.main()


@pytest.mark.parametrize(
    "rows",
    [
        "",
        f"refs/heads/main {NEW} {REF} {'3' * 40}\n",
        f"refs/heads/main {NEW} {REF} {BASE}\nrefs/heads/other {NEW} {REF} {BASE}\n",
        f"refs/heads/main {NEW} {REF}\n",
    ],
)
def test_the_guard_refuses_anything_but_the_negotiated_update(tmp_path, monkeypatch, rows):
    assert guard(monkeypatch, rows, str(tmp_path / "absent")) == 1


def test_the_guard_runs_the_original_hook_with_the_same_input(tmp_path, monkeypatch):
    row = f"refs/heads/main {NEW} {REF} {BASE}\n"
    assert guard(monkeypatch, row, str(tmp_path / "absent")) == 0
    seen = tmp_path / "seen"
    original = tmp_path / "pre-push"
    original.write_text(f'#!/bin/sh\necho "$1" > {seen}\ncat >> {seen}\nexit 7\n')
    original.chmod(0o755)

    assert guard(monkeypatch, row, str(original), "origin") == 7
    assert seen.read_text() == "origin\n" + row
