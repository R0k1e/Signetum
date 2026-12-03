"""A declared prepared environment is built once per content key and reused read-only."""

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from change_fixtures import commit_approval
from signetum import lifecycle, maintenance
from signetum.git import git_output
from signetum.operations import InfrastructureError
from signetum.validation.prepared import PreparedEnvironmentError, prune
from test_workspace_operations import commit_file, opened

# Appends one mark per build so concurrent builds cannot hide behind a lost update.
BUILD = """
import sys, time
from pathlib import Path
state, root = Path(sys.argv[1]), Path(sys.argv[2])
with open(state / "builds", "a") as log:
    log.write("x")
if (state / "hold-build").exists():
    (state / "building").write_text("")
    deadline = time.monotonic() + 120
    while not (state / "release-build").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
if (state / "build-fails").exists():
    sys.exit(13)
(root / "venv").mkdir()
(root / "venv" / "marker").write_text(Path("env.lock").read_text())
"""

# A check reads the environment; on request it writes into it as a careless test would.
CHECK = """
import os, sys, time
from pathlib import Path
state, root = Path(sys.argv[1]), Path(sys.argv[2])
assert (root / "venv" / "marker").read_text() == Path("env.lock").read_text()
if (state / "contaminate").exists():
    os.chmod(root, 0o755)
    (root / "stray").write_text("written by a check")
if (state / "hold-check").exists():
    (state / "checking").write_text("")
    deadline = time.monotonic() + 120
    while not (state / "release-check").exists() and time.monotonic() < deadline:
        time.sleep(0.05)
"""


@pytest.fixture
def declared(repository):
    root, state = repository
    manifest = root / "signetum.toml"
    text = manifest.read_text()
    text = text.replace(
        '[[validation.shards]]\nname = "test:check"\ncommand = ["true"]\n',
        '[[validation.shards]]\nname = "test:check"\nrequires = ["test:env"]\ncommand = '
        + json.dumps([sys.executable, "-c", CHECK, str(state), "{signetum.prepared_environment}"])
        + "\n"
        + '[[validation.shards]]\nname = "test:env"\nrequires = ["test:prepare"]\ncommand = '
        + json.dumps([sys.executable, "-c", BUILD, str(state), "{signetum.prepared_environment}"])
        + "\n",
    )
    text = text.replace(
        '[[validation.gates]]\nname = "prepare"\nshards = ["test:prepare"]\n',
        '[[validation.gates]]\nname = "prepare"\nshards = ["test:prepare", "test:env"]\n',
    )
    text += (
        "\n[validation.prepared_environment]\n"
        'shard = "test:env"\noutputs = ["venv"]\ninputs = ["env.lock"]\n'
    )
    manifest.write_text(text)
    (root / "env.lock").write_text("locked-v1\n")
    git_output(root, "add", ".")
    git_output(root, "commit", "-m", "declare a prepared environment")
    yield root, state
    # Entries are read-only; scratch cleanup cannot remove them, so prune them all.
    assert not prune(root, 0)["retained"]


def builds(state: Path) -> int:
    return len((state / "builds").read_text()) if (state / "builds").exists() else 0


def member(root: Path, branch: str) -> Path:
    path = opened(root, branch)
    commit_approval(path, branch.rsplit("/", 1)[-1])
    return path


def ready(work: Path) -> dict[str, Any]:
    return lifecycle.validate(work, "member")


def environment_keys(result: dict[str, Any]) -> tuple[str, str]:
    details = result["evidence"]["extensions"]["shard_details"]
    return (
        details["test:env"]["prepared_environment"]["key"],
        details["test:check"]["prepared_environment"]["key"],
    )


def wait_for(path: Path) -> None:
    deadline = time.monotonic() + 120
    while not path.exists():
        assert time.monotonic() < deadline, f"{path.name} never appeared"
        time.sleep(0.05)


def cleanup(root: Path, *arguments: str, monkeypatch, capsys) -> dict:
    monkeypatch.chdir(root)
    assert maintenance.main(["cleanup", "--prepared", *arguments]) == 0
    return json.loads(capsys.readouterr().out.splitlines()[-1])


def test_a_published_environment_is_reused_and_named_in_the_receipt(declared):
    root, state = declared
    work = member(root, "plan/reuse")
    built = builds(state)
    commit_file(work, "feature.txt")
    first = ready(work)
    key, used = environment_keys(first)
    assert key == used
    assert first["preparation"]["prepared_environment"] == {"key": key, "reused": True}
    commit_file(work, "other.txt")
    second = ready(work)
    assert environment_keys(second) == (key, key)
    assert builds(state) == built == 1


def test_changing_a_declared_input_builds_a_new_environment(declared):
    root, state = declared
    work = member(root, "plan/input")
    commit_file(work, "feature.txt")
    first = ready(work)
    commit_file(work, "env.lock", "locked-v2\n")
    second = ready(work)
    assert second["preparation"]["prepared_environment"]["reused"] is False
    assert environment_keys(second)[0] != environment_keys(first)[0]
    assert builds(state) == 2


def test_a_failed_build_is_never_reused(declared):
    root, state = declared
    work = member(root, "plan/failure")
    commit_file(work, "env.lock", "locked-v2\n")
    (state / "build-fails").touch()
    with pytest.raises(InfrastructureError):
        ready(work)
    (state / "build-fails").unlink()
    result = ready(work)
    assert result["preparation"]["prepared_environment"]["reused"] is False
    assert builds(state) == 3


def test_a_check_writing_into_the_environment_makes_the_next_use_refuse(
    declared, monkeypatch, capsys
):
    root, state = declared
    work = member(root, "plan/contamination")
    commit_file(work, "feature.txt")
    (state / "contaminate").touch()
    key = environment_keys(ready(work))[0]
    (state / "contaminate").unlink()
    commit_file(work, "other.txt")
    with pytest.raises(PreparedEnvironmentError) as refusal:
        ready(work)
    assert key in str(refusal.value)
    assert "cleanup --prepared" in refusal.value.expected
    result = cleanup(root, monkeypatch=monkeypatch, capsys=capsys)
    assert {"key": key, "reason": "unverified"} in result["removed"]
    built = builds(state)
    assert ready(work)["status"] == "ready"
    assert builds(state) == built + 1


def test_concurrent_readies_of_one_key_build_it_once(declared):
    root, state = declared
    first, second = member(root, "plan/first"), member(root, "plan/second")
    for work in (first, second):
        commit_file(work, "env.lock", "locked-shared\n")
    built = builds(state)
    (state / "hold-build").touch()
    results: dict[str, Any] = {}

    def concurrent(name: str, work: Path) -> None:
        try:
            results[name] = ready(work)
        except Exception as error:  # reported by the assertion below
            results[name] = error

    threads = [threading.Thread(target=concurrent, args=("first", first))]
    threads[0].start()
    # The first ready now builds while holding the key.
    wait_for(state / "building")
    attempts = int((state / "attempts").read_text())
    threads.append(threading.Thread(target=concurrent, args=("second", second)))
    threads[1].start()
    # The second ready has run the shard before the build; it reaches the key next.
    deadline = time.monotonic() + 120
    while int((state / "attempts").read_text()) == attempts:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    (state / "release-build").touch()
    for thread in threads:
        thread.join(timeout=300)
    assert all(isinstance(result, dict) for result in results.values()), results
    assert builds(state) == built + 1
    keys = {environment_keys(result)[0] for result in results.values()}
    assert len(keys) == 1


def test_cleanup_keeps_recent_and_held_environments(declared, monkeypatch, capsys):
    root, state = declared
    work = member(root, "plan/eviction")
    keys = []
    for version in ("v2", "v3", "v4"):
        commit_file(work, "env.lock", f"locked-{version}\n")
        keys.append(environment_keys(ready(work))[0])
    result = cleanup(root, "--keep", "2", monkeypatch=monkeypatch, capsys=capsys)
    removed = {item["key"] for item in result["removed"]}
    retained = {item["key"] for item in result["retained"]}
    assert set(keys[1:]) <= retained
    assert keys[0] in removed
    # The newest environment stays while a check holds it, even with nothing kept.
    commit_file(work, "feature.txt")
    (state / "hold-check").touch()
    outcome: list[dict[str, Any]] = []
    holder = threading.Thread(target=lambda: outcome.append(ready(work)))
    holder.start()
    wait_for(state / "checking")
    held = cleanup(root, "--keep", "0", monkeypatch=monkeypatch, capsys=capsys)
    (state / "release-check").touch()
    holder.join(timeout=300)
    assert outcome and outcome[0]["status"] == "ready"
    assert {"key": keys[-1], "reason": "in use"} in held["retained"]
    assert keys[1] in {item["key"] for item in held["removed"]}
