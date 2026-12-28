"""Disposable Git and Worktrunk effects shared by in-process and subprocess fixtures."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

from signetum import lifecycle, lifecycle_validation, workspace_operations
from signetum import worktrunk as wt
from signetum.git import git_output
from signetum.operations import InfrastructureError
from signetum.workspaces import branch_name


def patch_worktrunk(root: Path, patch: Callable[..., None]) -> None:
    """Use native Git for Worktrunk effects in the disposable repository."""

    def native_worktrunk(repository, arguments, *, json_output=False):
        del json_output
        if arguments[0] == "list":
            items = []
            for block in git_output(root, "worktree", "list", "--porcelain").split("\n\n"):
                fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
                branch = fields.get("branch", "").removeprefix("refs/heads/")
                if not branch:
                    continue
                path = Path(fields["worktree"])
                items.append(
                    {
                        "branch": branch,
                        "head": {"sha": fields["HEAD"]},
                        "worktree": {
                            "path": str(path),
                            "changes": {
                                "modified": bool(git_output(path, "status", "--porcelain")),
                            },
                        },
                    }
                )
            return {"schema": 2, "items": items}
        destination = None
        if arguments[0] == "--config-set":
            destination = Path(json.loads(arguments[1].split("=", 1)[1]))
            arguments = arguments[2:]
        if arguments[0] == "switch":
            branch = arguments[arguments.index("--create") + 1]
            base = arguments[arguments.index("--base") + 1]
            assert destination is not None
            path = destination
            path.parent.mkdir(parents=True, exist_ok=True)
            assert "--no-hooks" in arguments and "--no-cd" in arguments
            git_output(root, "worktree", "add", "-b", branch, str(path), base)
            return {}
        assert arguments[0] == "remove"
        assert {"--foreground", "--no-hooks", "--force-delete"} <= set(arguments)
        path = Path(arguments[-2])
        branch = branch_name(path)
        git_output(
            root, "worktree", "remove", *(("--force",) if "--force" in arguments else ()), str(path)
        )
        git_output(root, "branch", "-D", branch)
        return [
            {
                "kind": "worktree",
                "branch": branch,
                "path": str(path),
                "branch_outcome": "deleted",
                "branch_checked_out_at": None,
            }
        ]

    patch(wt, "worktrunk", native_worktrunk)


def patch_native_tools(root: Path, patch: Callable[..., None]) -> None:
    """Replace Worktrunk, preparation and commit verdicts for lightweight scenarios."""
    patch_worktrunk(root, patch)

    def native_preparation(repository, command, **kwargs):
        result = subprocess.run(  # noqa: S603 -- the fixture's declared command
            command,
            cwd=repository,
            check=False,
            capture_output=True,
            text=True,
            timeout=kwargs["timeout_seconds"],
        )
        if result.returncode:
            raise InfrastructureError(
                f"fixture preparation exited {result.returncode}: {result.stdout}{result.stderr}"
            )
        return result

    patch(wt, "run_tool", native_preparation)
    # These lightweight scenarios simulate an older runtime without local verdicts.
    patch(
        workspace_operations,
        "install_commit_check",
        lambda worktree: {"status": "skipped", "cause": "fixture scenario"},
    )
    patch(workspace_operations, "activate_commit_check", lambda worktree: [])
    patch(lifecycle, "require_checked_commits", lambda *args, **kwargs: {})
    patch(lifecycle_validation, "require_checked_commits", lambda *args: {})
