"""Install and verify the early immutable implementation and record verdicts."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context, copy_context
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from signetum import __version__
from signetum.change.paths import changes_root
from signetum.change.revisions import has_approved_revision
from signetum.change.scope import (
    ChangeError,
    DeliveryScope,
    changed_commitments,
    commit_attribution,
    commit_manifest,
    delivery_scope,
    require_member_commit,
)
from signetum.change_record import parse_change_record
from signetum.decision_proposals import proposal_paths
from signetum.git import GitError, git_output, isolated_git_environment, repository_path, run_git
from signetum.manifest import ManifestError, RepositoryManifest, parse_manifest
from signetum.operation_records import (
    commit_message,
    load_index,
    pending_message,
    pending_tree,
)
from signetum.operations import AdmissionError, OperationError
from signetum.runtime_identity import engine_source
from signetum.source_authority import committed_blob
from signetum.workspaces import (
    WorkspaceError,
    WorkspaceRecord,
    branch_name,
    known_workspaces,
    read_record,
    record_path,
    state_root,
)

HOOK_NAME = "reference-transaction"
MARK = "# signetum-commit-check"
# The first line of a shim after its mark: the writing version and the digest of the rest.
_STAMP = re.compile(r"^# signetum-shim ([0-9]+\.[0-9]+\.[0-9]+) ([0-9a-f]{64})\n", re.MULTILINE)
_JUDGES = 8
# Output fields: commits the hook had not judged, and those of no registered workspace.
LISTED_COMMITS = ("judged_commits", "commits_without_workspace")
_ZERO = re.compile(r"0+")
CHAIN = """input=$(cat)
shim="$(git rev-parse --git-common-dir)/signetum/hooks/reference-transaction"
if [ -x "$shim" ]; then printf '%s\\n' "$input" | "$shim" "$@" || exit $?; fi"""


def _check_directory(repository: Path) -> Path:
    return state_root(repository) / "commit-check"


def activate_commit_check(repository: Path) -> list[str]:
    """Freeze the registered history that predates local hook evidence."""
    root = state_root(repository)
    directory = root / "commit-check"
    baseline = directory / "legacy-tips"
    if not baseline.exists():
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "activation.lock").open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if not baseline.exists():
                refs = git_output(
                    repository, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads"
                )
                tips = {
                    commit
                    for commit, branch in (line.split(" ", 1) for line in refs.splitlines())
                    if record_path(root, branch.removeprefix("refs/heads/")).is_file()
                }
                _write_local(baseline, "\n".join(sorted(tips)), mode=0o600)
    return baseline.read_text(encoding="utf-8").splitlines()


def _makers(repository: Path, commits: frozenset[str], tip: str) -> dict[str, WorkspaceRecord]:
    """The workspace that made each commit: this one first, then the others it integrated."""
    makers: dict[str, WorkspaceRecord] = {}

    def claim(record: WorkspaceRecord, held: str) -> None:
        own = run_git(
            repository, "rev-list", "--first-parent", "--no-merges", held, "--not", record.base
        )
        for commit in commits.intersection(own.stdout.split()):
            makers.setdefault(commit, record)

    claim(read_record(state_root(repository), branch_name(repository)), tip)
    if len(makers) == len(commits):
        return makers
    known = known_workspaces(repository)
    for record, held in known:
        claim(record, held)
    # A member may have moved on since the tip that was admitted.
    for document in load_index(repository).by_commit.values():
        if document.get("kind") == "admission":
            for record, _ in known:
                if record.branch == document["member"]:
                    claim(record, str(document["source"]))
    return makers


def require_checked_commits(
    repository: Path,
    manifest: RepositoryManifest,
    base: str,
    tip: str,
    *,
    delivery_sources: tuple[str, ...] = (),
) -> dict[str, list[str]]:
    """Judge every own commit now and list those the output must name.

    A recorded verdict is a local file anyone can write, so it is never proof: it
    only tells which commits the hook already judged.
    """
    history = git_output(
        repository,
        "rev-list",
        "--parents",
        "--reverse",
        "--ignore-missing",
        "--min-parents=1",
        "--max-parents=1",
        tip,
        "--not",
        base,
        *delivery_sources,
        *activate_commit_check(repository),
    ).splitlines()
    parents = dict(entry.split() for entry in history)
    commits = list(parents)
    makers = _makers(repository, frozenset(commits), tip)

    def judged(commit: str) -> ChangeError | None:
        try:
            return _violation(
                repository,
                commit_manifest(repository, manifest, commit),
                makers.get(commit),
                base,
                parents[commit],
                commit,
            )
        except OperationError:
            raise
        except ValueError as error:
            raise AdmissionError(f"commit {commit} cannot be judged: {error}") from error

    def in_context(context: Context, commit: str) -> ChangeError | None:
        return context.run(judged, commit)

    # Almost all the time is spent waiting for Git; each judge shares the read cache.
    with ThreadPoolExecutor(_JUDGES) as pool:
        running = [pool.submit(in_context, copy_context(), commit) for commit in commits]
        try:
            for commit, verdict in zip(commits, running, strict=True):
                if (refusal := verdict.result()) is not None:
                    raise AdmissionError(
                        f"commit {commit} violates the commit check: {refusal}",
                        expected=refusal.expected,
                    )
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    directory = _check_directory(repository)
    recorded = [commit for commit in commits if not (directory / commit).is_file()]
    for commit in recorded:
        _record_verdict(repository, commit)
    listed = {
        name: names
        for name, names in zip(
            LISTED_COMMITS,
            (recorded, [commit for commit in commits if commit not in makers]),
            strict=True,
        )
        if names
    }
    if listed:
        # Also visible when a later check fails and the operation returns no result.
        print(json.dumps({"event": "commit_check.judged", **listed}), file=sys.stderr)
    return listed


def _record_verdict(repository: Path, commit: str) -> None:
    activate_commit_check(repository)
    (_check_directory(repository) / commit).touch()


def hook_script(engine: str, *, launcher: bool = False, local: str | None = None) -> str:
    """A stable entry touches the probe before filtering branch transactions.

    ``local`` is the engine path relative to the worktree of this repository that
    holds it. The shim is shared by every worktree, so it then names no worktree:
    it runs the engine of the worktree Git runs the hook in, else the main
    checkout's, which covers a worktree still being created. An engine outside
    the repository keeps its absolute path. No engine refuses the update.
    """
    if local is None:
        resolve = f"engine={shlex.quote(engine)}\n"
        resolve += '[ -x "$engine" ] || engine=\n'
    else:
        relative = shlex.quote(local)
        resolve = (
            "top=$(git rev-parse --show-toplevel 2>/dev/null) || top=\n"
            'common=$(CDPATH= cd -- "$(git rev-parse --git-common-dir)" && pwd -P)\n'
            'case "$common" in\n'
            "    */.git) main=${common%/.git} ;;\n"
            "    *) main= ;;\n"
            "esac\n"
            "engine=\n"
            'for root in "$top" "$main"; do\n'
            f'    if [ -n "$root" ] && [ -x "$root"/{relative} ]; then\n'
            f"        engine=$root/{relative}\n"
            "        break\n"
            "    fi\n"
            "done\n"
        )
    resolve += (
        'if [ -z "$engine" ]; then\n'
        "    echo 'Signetum commit check engine is missing; "
        "run maintenance worktree-prepare in this worktree' >&2\n"
        "    exit 1\n"
        "fi"
    )
    command = (
        '"$engine" maintenance commit-check'
        if launcher
        else '"$engine" -I -B -m signetum.maintenance commit-check'
    )
    script = f"""#!/bin/sh
{MARK}
[ "$1" = prepared ] || exit 0
if [ -n "${{SIGNETUM_COMMIT_CHECK_PROBE:-}}" ]; then
    : > "$SIGNETUM_COMMIT_CHECK_PROBE" || exit 1
fi
input=$(cat)
case "$input" in *" refs/heads/"*) ;; *) exit 0 ;; esac
{resolve}
printf '%s\\n' "$input" | {command}
"""
    stamp = f"# signetum-shim {__version__} {hashlib.sha256(script.encode()).hexdigest()}\n"
    return script.replace(MARK + "\n", MARK + "\n" + stamp, 1)


def _shim(repository: Path) -> Path:
    return state_root(repository) / "hooks" / HOOK_NAME


def _newer(version: str) -> bool:
    """Whether a newer Signetum than this engine wrote ``version``."""
    written, running = (tuple(map(int, value.split("."))) for value in (version, __version__))
    return written > running


def _shim_status(repository: Path) -> dict[str, str]:
    """Read the shim itself: that it exists, is intact and which version wrote it."""
    path = _shim(repository)
    found = {"path": str(path)}
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {**found, "status": "missing"}
    except (OSError, UnicodeError):
        return {**found, "status": "damaged"}
    stamp = _STAMP.search(content)
    if stamp is None:
        if MARK not in content:
            return {**found, "status": "damaged"}
        return {
            **found,
            "status": "unversioned",
            "note": "written by Signetum 0.12.1 or earlier; the next preparation by this "
            f"engine ({__version__}) replaces it",
        }
    version, digest = stamp.groups()
    script = content[: stamp.start()] + content[stamp.end() :]
    intact = hashlib.sha256(script.encode()).hexdigest() == digest
    found.update(status="intact" if intact else "damaged", version=version)
    if _newer(version):
        found["note"] = (
            f"written by Signetum {version}; this engine ({__version__}) is older and leaves it "
            "unchanged. Run update, or delete the shim to let this engine write its own"
        )
    return found


def _worktree_engine(repository: Path, engine: str) -> str | None:
    """The engine path relative to the worktree of ``repository`` that holds it."""
    listed = git_output(repository, "worktree", "list", "--porcelain")
    roots = {
        Path(line.removeprefix("worktree ")).resolve()
        for line in listed.splitlines()
        if line.startswith("worktree ")
    }
    path = Path(engine).absolute()
    # The nearest one: linked worktrees may live inside the main checkout.
    for parent in path.parents:
        if parent.resolve() in roots:
            return path.relative_to(parent).as_posix()
    return None


def _inside_worktree(directory: Path) -> bool:
    existing = directory
    while not existing.is_dir():
        existing = existing.parent
    completed = run_git(existing, "rev-parse", "--is-inside-work-tree")
    return completed.returncode == 0 and completed.stdout.strip() == "true"


def _write_local(target: Path, content: str, *, mode: int) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".signetum-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
        Path(temporary).chmod(mode)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _probe(worktree: Path, target: Path) -> dict[str, object]:
    with tempfile.TemporaryDirectory(prefix="signetum-hook-probe-") as temporary:
        probe = Path(temporary) / "observed"
        ref = "refs/signetum/probe/" + uuid4().hex
        environment = isolated_git_environment()
        environment["SIGNETUM_COMMIT_CHECK_PROBE"] = str(probe)
        created = run_git(worktree, "update-ref", ref, "HEAD", environment=environment)
        try:
            active = created.returncode == 0 and probe.exists()
        finally:
            deleted = run_git(worktree, "update-ref", "-d", ref, environment=environment)
        return {
            "status": "active" if active and deleted.returncode == 0 else "inactive",
            "hook": str(target),
            **(
                {}
                if active and deleted.returncode == 0
                else {
                    "cause": created.stderr.strip()
                    or deleted.stderr.strip()
                    or "the effective hook did not invoke the Signetum shim",
                    "chaining": CHAIN,
                }
            ),
        }


def _cache(worktree: Path) -> Path:
    return repository_path(worktree, "rev-parse", "--git-path", "signetum-commit-check.json")


def _signature(target: Path) -> list[object]:
    stat = target.stat() if target.exists() else None
    return [str(target), stat.st_mtime_ns if stat else None, stat.st_mode if stat else None]


def commit_check_status(worktree: Path, *, refresh: bool = False) -> dict[str, object]:
    target = repository_path(worktree, "rev-parse", "--git-path", "hooks") / HOOK_NAME
    shim = _shim_status(worktree)
    signature = [*_signature(target), *_signature(_shim(worktree))]
    cache = _cache(worktree)
    result = None
    if not refresh:
        try:
            document = json.loads(cache.read_text())
            if document["signature"] == signature:
                result = document["result"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if result is None:
        result = _probe(worktree, target)
        cache.write_text(json.dumps({"signature": signature, "result": result}) + "\n")
    if shim["status"] in {"missing", "damaged"}:
        # A damaged shim can still answer the probe without judging any commit.
        result = {
            **result,
            "status": "inactive",
            "cause": f"the commit check shim is {shim['status']}; "
            f"run maintenance worktree-prepare {worktree}",
        }
    return {**result, "shim": shim}


def install_commit_check(worktree: Path) -> dict[str, object]:
    """Refresh the local shim, preserve project hooks and probe the actual chain."""
    activate_commit_check(worktree)
    shim = _shim(worktree)
    launcher = engine_source(worktree) == "skill"
    engine = (
        str(Path(os.environ["SIGNETUM_SKILL"]) / "scripts/signetum") if launcher else sys.executable
    )
    local = _worktree_engine(worktree, engine)
    shim.parent.mkdir(parents=True, exist_ok=True)
    with (shim.parent / "install.lock").open("a+b") as lock:
        # Installed copies share this shim; an older one must not undo a newer one.
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        found = _shim_status(worktree)
        newer = "version" in found and _newer(found["version"])
        if newer:
            print(f"signetum: commit check shim {found['note']}", file=sys.stderr)
        else:
            _write_local(shim, hook_script(engine, launcher=launcher, local=local), mode=0o755)
    target = repository_path(worktree, "rev-parse", "--git-path", "hooks") / HOOK_NAME
    managed = target.exists() and MARK in target.read_text(encoding="utf-8", errors="replace")
    if not _inside_worktree(target.parent) and (not target.exists() or (managed and not newer)):
        _write_local(target, "#!/bin/sh\n" + MARK + "\n" + CHAIN + "\n", mode=0o755)
    return commit_check_status(worktree, refresh=True)


def judge(repository: Path, branch: str, old: str, new: str) -> ChangeError | None:
    """The refusal for ``new`` on ``branch``, or None when it passes or is not judged."""

    try:
        record = read_record(state_root(repository), branch)
    except WorkspaceError:
        return None
    parents = git_output(repository, "rev-list", "--parents", "-n", "1", new).split()[1:]
    if len(parents) == 2 and parents[0] == old:
        merge_head = run_git(repository, "rev-parse", "--verify", "MERGE_HEAD")
        if merge_head.returncode == 0 and merge_head.stdout.strip() == parents[1]:
            follow = "; then run batch-continue" if record.kind == "batch" else ""
            try:
                frozen = pending_message(repository, branch, old, parents[1])
            except AdmissionError as error:
                return ChangeError(str(error), expected="retry the recorded operation" + follow)
            if frozen is not None:
                if commit_message(repository, new) != frozen:
                    return ChangeError(
                        "merge message does not match the recorded operation",
                        expected=(
                            "commit with git commit --no-edit to keep the recorded message" + follow
                        ),
                    )
                expected_tree = pending_tree(repository, branch, old, parents[1])
                if (
                    expected_tree is not None
                    and git_output(repository, "rev-parse", f"{new}^{{tree}}") != expected_tree
                ):
                    return ChangeError(
                        "merge tree does not match the recorded operation",
                        expected=(
                            "commit with git commit --no-edit to keep the recorded message" + follow
                        ),
                    )
    if len(parents) != 1:
        return None
    parent = parents[0]
    # An amend replaces the old tip with a sibling and is judged against its parent.
    if parent != old and parent != git_output(
        repository, "rev-parse", "--verify", f"{old}^", check=False
    ):
        return None
    manifest = parse_manifest(git_output(repository, "show", f"{new}:signetum.toml"))
    refusal = _violation(repository, manifest, record, record.base, parent, new)
    if refusal is None:
        _record_verdict(repository, new)
    return refusal


def _violation(
    repository: Path,
    manifest: RepositoryManifest,
    record: WorkspaceRecord | None,
    base: str,
    parent: str,
    new: str,
) -> ChangeError | None:
    """The one commit check, for the hook and the gates, from committed objects only.

    ``record`` is None when the workspace that made the commit is not registered here;
    the commit is then judged by its content from the base of the gate that holds it.
    """
    # A batch base advances with synchronization; a commit is judged from the one it held.
    base = git_output(repository, "merge-base", record.base if record else base, new)
    try:
        changes = git_output(
            repository, "diff", "--name-only", "-z", "--no-renames", parent, new, strip=False
        )
        paths = tuple(filter(None, changes.split("\0")))
        decisions = manifest.repository.decisions.rstrip("/") + "/"
        if any(path.startswith(decisions) for path in paths) and (
            proposals := proposal_paths(repository, manifest, parent, new)
        ):
            raise ChangeError("commit adds or modifies proposal decisions: " + ", ".join(proposals))
        # The parent contains this workspace's newly approved packages too. Only
        # packages already held at the registered base are delivered authority.
        delivered = delivery_scope(repository, manifest, base, new)
        changed = delivery_scope(repository, manifest, parent, new, paths=paths)
        delivered_ids = {item.change_id for item in delivered.previously_delivered}
        scope = DeliveryScope(
            (),
            tuple(item for item in changed.previously_delivered if item.change_id in delivered_ids),
        )
        rewritten = changed_commitments(repository, manifest, parent, new, scope)
        if rewritten:
            raise ChangeError("commit rewrites delivered commitments: " + ", ".join(rewritten))
        for change_id in delivered.first_delivered:
            path = f"{changes_root(manifest)}/{change_id}/change.toml"
            try:
                source = committed_blob(repository, new, path)
                if source is not None:
                    parse_change_record(source[1])
            except GitError:
                raise
            except ValueError as error:
                if has_approved_revision(repository, path, parent):
                    raise ChangeError(f"invalid change record {path}: {error}") from error
        if record is not None and record.kind == "batch":
            commit_attribution(repository, manifest, replace(record, base=base), new)
        else:
            require_member_commit(repository, manifest, base, new, registered=record is not None)
    except ChangeError as error:
        return error
    return None


def main() -> int:
    try:
        repository = Path(git_output(Path.cwd(), "rev-parse", "--show-toplevel"))
    except GitError:
        return 0
    for line in sys.stdin.read().splitlines():
        fields = line.split()
        if len(fields) != 3:
            continue
        old, new, ref = fields
        if not ref.startswith("refs/heads/") or _ZERO.fullmatch(old) or _ZERO.fullmatch(new):
            continue
        branch = ref.removeprefix("refs/heads/")
        try:
            refusal = judge(repository, branch, old, new)
        except (GitError, ManifestError, WorkspaceError, ValueError, OSError) as error:
            print(
                f"signetum: commit check skipped for {branch}: {error}; "
                "ready and final judge the commit.",
                file=sys.stderr,
            )
            continue
        if refusal is not None:
            print(f"signetum: commit refused on {branch}: {refusal}", file=sys.stderr)
            if refusal.expected:
                print(refusal.expected, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
