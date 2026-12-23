---
name: signetum
description: "Develop and deliver code changes with Agents: approved scope, isolated workspaces, validated integration and explicit delivery, for one Agent or many in parallel."
metadata:
  version: "0.14.3"
---

# Reliable Agent development and delivery

Use the project's existing tools to keep decisions available, integrate parallel
work and explicitly deliver the exact checked source. People confirm key choices;
Agents execute and maintain concise records.

Keep cwd in the project. Invoke `sh <skill-base-dir>/scripts/signetum ...`.
This folder is the complete install in any agent tool; a host loads one copy.
The Skill owns a locked environment under `~/.local/share/signetum/runtime`, and
no Signetum dependency belongs in the application. Prerequisites are Git 2.7 or newer for Signetum's
own commands, Mise and host Python 3.12+; setup selects Python, uv and a pinned
Worktrunk (0.74) through Mise, and the engine runs that Worktrunk, so a project
declares none of them for Signetum. Cleanup through Worktrunk needs Git 2.17;
Worktrunk 0.75 or newer would need Git 2.43. Resolve missing tools before
promising a usable workspace.
Read [adoption](references/adoption.md) for setup and the one update procedure.
`update` checks the newest published release against the project and replaces
every installed copy it identifies, this one and each host's, in place;
`update --check` lists the copies with their versions and is read-only. Ordinary commands other than
`update` and `install --release` stay offline. The optional guard is a host
PreToolUse hook that `install --host claude|codex` registers together with a
SessionStart hook that tells the Agent once per session, in adopted repositories
only, to follow this Skill; when `status` reports a `guard` entry, tell the user
once how to enable it and continue.
In repositories with `signetum.toml` the guard refuses stash, destructive reset,
restore, clean and checkout, force push, unbounded `rm -rf`, direct merge or rebase, ad-hoc worktree creation or
removal, `branch -D` and pre-commit on a dirty tree. Use the operation its
refusal names; do not work around it. Without the guard, follow the same rules:
the protocol guarantees still come from receipts and from `batch-deliver` being
the only operation that advances the delivery branch; the guard only refuses
work-losing commands early.
`identity` reports complete Skill and actual engine identities; projects declare
configuration/protocol compatibility, not an implementation pin.

For development planning, read relevant project instructions and the current
decision set through `change current`. Questions and read-only reviews load only
relevant context; do not open a change or run delivery for them. Retrieve original
rationale with `change history`
only when needed. For new or changed behavior, follow [change approval](references/spec-plan-decisions.md):
one authorized change owns outcomes, scope, acceptance and execution autonomy.
Record approval once with actor, recorded_at and a neutral statement; never quote
the owner verbatim. Commit it before implementation. Record later scope changes
without re-approval; final review derives change.toml revisions from history,
starting at the first record that parses as approved. An unparsable change.toml
before that authorization stays a review diagnostic with its commit and parse
cause. Final also reports invalid postapproval revisions that a later valid
record replaces, and derives contract revisions from valid records. An invalid
current record refuses with its path and cause.
`approval.date` is not a substitute for `recorded_at`.
Preserve existing authorization; installation and passing checks confer none.

Use `status` for blockers and the next action. Develop in registered isolated
worktrees. The seven delivery operations are `workspace-open`, `ready`,
`batch-open`, `batch-admit`, `batch-continue`, `final`, `batch-deliver`.
`batch-open` requires `--actor` and `--source` citing the owner authorization;
combination fixes use that recorded authority and appear in final review without
a separate change draft. Schema-1 batches keep parent-approved batch-owned records.
`ready` is the development loop: commit, run `ready`, fix, commit and rerun it
until it passes. A hook those operations install refuses an implementation commit
before the committed approval of the workspace's own change record; commit the
approval first, never bypass the hook. It also refuses added or modified Proposed
decisions and rewritten delivered commitments, including in records-only commits,
through the predicates final uses. For a package introduced in the workspace,
new single-parent commits must leave a valid record once an approved version exists
in history. Ready and final run the same check on every own commit, list those the
hook had not judged as `judged_commits`, list those whose workspace registration is
missing as `commits_without_workspace` and refuse a violation. Never hand back a member or call it done without a passing
`ready` on its current tip, unless it is integrated with a group: admission needs an
approved, committed and clean member, not its own ready, so members that build one
feature together are admitted as a group and validated once by `ready` run in the
batch worktree. That batch ready checks the exact batch tip with checks selected by
the combined impact; any later admission or commit makes it stale. `status` lists
members admitted without their own ready and whether the batch ready is current.
`ready --explain` shows its selection without checks.
Follow [work and validation](references/worktree-validation.md) during development
and parallel coordination; use [delivery and recovery](references/delivery-recovery.md)
for integration, review, explicit delivery and cleanup. The coordinating Agent owns
scope, shared interfaces and integration and runs heavy validation serially;
Signetum does not schedule Agents. Deliver what is ready, round by round, as a merge queue does.
With the owner's delivery authorization, run `queue --actor <owner> --source
<authorization> --target <delivery-worktree> --message-template <path>` from the
delivery checkout; it is the default way to deliver. Each pass opens a batch with
every member whose tip passed ready, skips and reports a member whose admission
conflicts or is refused, runs `final --deliver`, admits members that pass ready
during that final into the next batch and runs cleanup; remaining members stay on
their tip. `--once` stops after one pass; otherwise it repeats until stopped. It never
infers authority or runs ready. Without the queue, run the
same operations by hand: whenever admitted members exist and no final is running,
run final and deliver; members that pass ready meanwhile open the next batch. Never
hold ready members for a planned set. A worker leaves a workspace only with every
change committed. `status` lists stalled member workspaces.
Every workspace ends delivered, contained (its content already reached the
delivery branch) or abandoned. Publication leaves workspaces in place and reports
cleanup as pending. `maintenance cleanup --all-delivered` removes the first two;
its sweep also recovers delivered or contained local
`change/*` and `batch/*` branches whose worktrees are already gone, subject to
non-forced Git deletion. `maintenance cleanup --branch <branch>` selects one.
Git refusals retain the branch with a diagnostic. `status` lists what each open
workspace proves. Use
`maintenance workspace-abandon`, or `branch-abandon` for a branch without a checkout,
only with the owner's actual confirmation of that tip. You may run it yourself with
`--source` citing where the owner confirmed it, such as this conversation; never infer
a confirmation. `maintenance leftovers` lists checkouts and branches created outside
Signetum that need it, including detached checkouts, with whether their HEAD is
kept by another ref and whether their tree is clean.

Tell the user which tests change, why, and whether evidence is removed or relaxed.
Use existing project checks. First failures remain failed after diagnostic retry.
Failure receipts retain diagnostics only, with no owed-node ledger.
Final runs every repository-selected shard to completion without failure or
unreached nodes. Scheduling, preparation, concurrency and test selection belong
to repository configuration and the operating model.
Bring a fix already in the batch into a member through
`maintenance workspace-sync --batch <batch-worktree> --message-file <path>`, not cherry-pick or a manual merge.
Every automatic commit takes the caller's message file. Follow the project's commit
convention. Where the project declares none, use one lightweight Conventional Commit
subject and do not choose `feat`, `release` or another type from the lifecycle stage.
Signetum does not add trailers or internal tags to that message. The operation record
is the proof: it is written before the Git effect and completed with the commit,
parents and tree Git stored. The same record also binds a human decision-numbering
commit: `maintenance record-decision-mapping --commit <commit> --base <approved-base>
--directory <decision-directory> --message-file <path>` requires the file to match
that commit and creates no second commit. Records stay local to the repository;
do not read or edit the Skill's private operation files. A missing or conflicting
record, or one whose commit no longer matches Git where it is used, refuses.
Copied trailers do not become proof. History before the first structured
operation stays readable through the old engine's exact merge text; once an
operation is an ancestor, a later commit cannot fall back to message proof.
Split a large change into stacked members: `workspace-open <branch> <parent-branch>`
bases a member on another open member's tip, and its ready selects only its own diff.
After a sibling batch delivers, run `maintenance workspace-sync --message-file <path>`
in the open batch to merge the new delivery tip; members stay admitted and conflicts
use `batch-continue`. A member whose ready passed on an earlier delivery tip is
admitted as it is: do not synchronize it or rerun ready only because the delivery
branch moved. A conflict with the newer delivery stops its admission for
`batch-continue`; the batch gate and final check the integration.
Admission and that sync refuse two changes claiming one decision clause ID.
Ready, admission, continuation and final require approved source packages, intact
journal ancestry. Observations never block; pending observations and deferrals
appear in delivery review unfinished work. Repair an admitted defect in
a member and admit its new ready tip when that is quick; otherwise deliver the
others without it as [delivery and recovery](references/delivery-recovery.md)
describes. Never amend a commit bound by a journal.
Ready reuses passing evidence of each `inherit = true` shard that the impact
rules show no follow-up path affects, with or without a provider; a path no rule
explains reruns them all. Admission and current static or world checks remain required.
Path-partitioned rules, inheritable slow test shards, worker budgets and a
prepared environment are optional [validation speed](references/adoption.md#validation-speed) settings.
Commit non-record deliverables before final; a later non-record commit needs a
new ready and final.
A commit that changes only change records keeps the earlier ready evidence: ready
starts no check and re-admission runs no batch gate. A batch may record, resolve or
defer findings of the changes it integrates; a deferral needs only its reason.
Record consequential discoveries and their reasons through `change record/resolve`;
current decisions are derived. Ordinary command output stays in local logs. Keep
no second handwritten decision set, execution diary or delivery report. Use the
closure section of [change approval](references/spec-plan-decisions.md)
when closing an owned change.

When behavior, ownership, commands or prerequisites change, reconcile affected
current architecture and instructions in the same change. History preserves the
reason; it does not replace current instructions. Historical approvals stay intact.
For concurrent/background/lazy paths read [stability](references/stability.md).
Read [optional validation optimization](references/validation-optimization.md)
only for requested selection, scheduling or CI partition work.

Report the furthest evidenced state: ready, integrated or delivered. Final performs
complete semantic review and emits a versioned publication binding; batch ready emits
the same binding after its selected checks. `signetum.toml` declares per delivery target,
in `[[delivery.targets]]` with `branch` and `requires = "ready" | "final"`, which
credential delivery needs; a target without an entry needs final. Delivery applies the
stricter of the levels declared at the expected base and at the delivered tip; never
lower it for one delivery. Delivery only
verifies that binding, exact source, local evidence and authority, and the expected
remote base; it never reparses historical journals or runs checks. Old final
receipts without that binding require a fresh final. Show the generated final
review before delivery when authorization is still missing. With explicit prior
delivery authorization, `final --deliver --target <worktree> --actor <owner>
--source <authorization> --message-file <path>` validates then publishes through the same owner.
Cleanup is a separate maintenance operation, not a publication prerequisite. Human acceptance
requires its own evidence. The maintained source is [Signetum](https://github.com/R0k1e/Signetum).

Operate consumer repositories through the installed Skill launcher, for example
`sh ~/.claude/skills/signetum/scripts/signetum <operation>`. Project wrappers
set `SIGNETUM_SKILL` and call that launcher's `scripts/signetum`; they never
call an engine in another development checkout. Open batches continue under an
updated installed Skill. Run final again before delivery. Repository self-hosting runs
batch operations from the batch worktree with its own engine. When that
checked-out engine rejects `--message-file`, adopt the qualified repository
engine and the declared preparation inputs it needs before admission. The source
is an approved Ready commit in this repository. A later call with a new message
and Ready source continues an engine-only handoff when the preparation bundle
does not match. The caller message is kept, and the pin stays `repository`.
An interrupted handoff retries the recorded object.

A project that owns `core.hooksPath` should chain the machine-local Signetum
shim from its `reference-transaction` hook:

```sh
input=$(cat)
shim="$(git rev-parse --git-common-dir)/signetum/hooks/reference-transaction"
if [ -x "$shim" ]; then printf '%s\n' "$input" | "$shim" "$@" || exit $?; fi
```

Preparation verifies the effective chain with a real Git probe. Check status for
`commit_check.status`: an inactive check warns with its cause and chaining
snippet, and `commit_check.shim` states the shim's version and whether it is intact.
