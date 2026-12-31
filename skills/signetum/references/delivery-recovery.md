# Delivery and recovery

Use the repository's seven lifecycle operations: `workspace-open`, `ready`,
`batch-open`, `batch-admit`, `batch-continue`, `final`, `batch-deliver`.
Use separate local maintenance utilities only within their authorization.
Approval to implement or passing validation does not authorize publication.

Named members enter a batch through admission. A member needs its approved change
record, committed approval, intact journal ancestry, commits the commit check
accepts and a clean committed tip; its own ready is optional. Deliver what is ready,
round by round, as a merge queue does: whenever admitted members exist and no
final is running, run final and deliver under the owner's authorization. Members
that pass ready while a final runs open the next batch, which synchronizes with
that delivery as described below. Never wait for a planned set of members.
Admit a stacked member after its parent, in the same `batch-admit` with the
parent named first or in a later one. Admission refuses a child whose parent's latest admission in the batch is not
the exact parent tip the child holds; synchronize the child or readmit the parent.
A `workspace-sync --batch` from a batch that admitted the parent also gives the
child that admitted parent tip.
The final review lists each member with its own changes and its parent. Admission and
`batch-continue` run only the declared batch gate over the commits added since
its last pass; it may run no integration checks. Final stays complete, so a
failure that appears only when members combine surfaces at final. Before final, reconcile
retained findings with `status` and the journal tools. Final checks the
frozen source and generates the delivery review; do not write a duplicate review
file. The review lists superseded invalid record revisions by commit and parse
cause. An invalid current record refuses with its path and cause.
Show the approved outcomes, standing answers, accepted decision changes,
evidence, test changes and their effect on coverage, and unfinished work before
explicitly authorized delivery. Source journals and
admitted receipts remain bound to that exact review. With the owner's delivery
authorization, [`queue`](#merge-queue) runs this cadence by default.

A member whose ready passed on an earlier delivery tip is admitted without
synchronization or another ready. Its admission record keeps the batch base as the
attested base and the member's own delivered base, the merge base of its tip and
the batch base, as the operation base; patch identity and the decision clause
comparison start there, so changes delivered since are compared. A conflict with
them stops the admission for `batch-continue`. Its ready evidence still covers only
its tip and contribution; the batch gate and the batch validation check the integration. A member
sharing no history with the batch base is refused.

When another batch delivers first, run `maintenance workspace-sync --message-file <path>`
in the open batch. It merges the new delivery tip, advances the recorded batch base,
keeps every admitted member and runs the batch gate over the merged commits; then run
final again. A conflict keeps the frozen message: resolve and stage paths, run
`git commit --no-edit`, then `batch-continue`. The commit check refuses a different
message. `batch-continue` also accepts a staged, uncommitted resolution and commits
the frozen message. If its batch gate fails, rerun `batch-continue`; the base
advances only after the gate passes, and admission refuses until then. Do not
discard and reopen the batch. If admission or synchronization refuses a decision clause ID
claimed by two changes, give one change a distinct ID, commit, run ready, retry.
When the engine no longer loads a delivered `signetum.toml`, migrate it in one
member and run ready there; `workspace-open` opens that member with preparation
`unavailable` and the cause. `status`, `batch-open`, `batch-admit` and
synchronization read only the locations of the older batch manifest, so that
member is admitted and the batch gate validates the merged manifest; `status`
reports the cause. A member that keeps the old manifest is refused.

When `batch-open` or `batch-admit` stops at a conflict, the members named after it
stay pending; the result and `status` list them, and `batch-continue` admits them
after the resolution. Keep the frozen message with `git commit --no-edit`, then run
`batch-continue`. It can also commit the staged resolution itself. Messages for the
pending members were frozen with the interrupted admission. An admission that was
already pending under the previous engine has no frozen messages for the members
it had not started: pass one `--message-file` per remaining member. Those files
are stored before the merge is completed, and the merge keeps its snapshotted
legacy message.

Failure receipts are diagnostics only. Historical owed ledgers are ignored;
there is no node retirement or discharge ceremony. First failure remains failure
within a run, and an unreached selected node fails it. Final runs the complete
repository-selected gate. Pending observations and deferrals remain visible in
`unfinished_work` without blocking qualification.

On failure, inspect the structured result, retained diagnostics and exact local
and remote identities before acting. Fix every failed shard and check it lists in
one round before validating again. Preserve work after conflict or publication
uncertainty. Resolve an open batch merge through `batch-continue`. After a failed
final, fix a defect owned by one member in that member, run ready and admit its
new tip when that repair is quick. It costs that member's ready, the batch gate
over its new commits and another complete final, while the other members wait.
Otherwise move the others forward without it: with the owner's confirmation of
the batch tip, abandon the batch through `maintenance workspace-abandon` and
`batch-open` a new batch with the other members. Their ready evidence stays
usable while their checked inputs are unchanged. It costs that confirmation, a
new batch gate and complete final, and redoing any combination repair made in
the abandoned batch; the failing member joins a later round once it passes ready.
Fix a defect that appears only in the combination directly in the batch
under the authorization recorded by `batch-open --actor <owner> --source <approval>`.
Final lists each combination repair with its commit, subject, diffstat and
authorization. No draft change record or journal entry is required. A schema-1
batch keeps its legacy rule: commit its batch-owned approval before the fix.
The hook and final judge each commit against its own parent, so a later
re-approval never invalidates an earlier authorized fix. Then run final again.
There is no special recovery verdict that turns a failed validation green.

Publish only through explicit
`batch-deliver <source-worktree> <target-worktree> <expected-base> <expected-batch-tip> --message-file <path>`.
`source` and `target` are existing worktree directories. A branch name is not a
path. `expected-base` and `expected-batch-tip` are full commits. A changed or
missing versioned publication binding requires fresh final. Delivery accepts the credential level the target requires, as
[group validation](#group-validation-and-delivery-levels) describes. Final, or batch ready, checks all
semantic review inputs once and fingerprints mutable local evidence and authority
before and after validation. Delivery verifies the exact commit and those
fingerprints without reconstructing the review or executing checks. Publication
recovery confirms the exact remote identity before moving the local target.
A modern publication resumes only when the pending or completed operation already
matches the caller message, parents and tree. An old publication resumes only
when that commit is explicit legacy evidence. An unrelated commit with the same
tree does not become a new operation. Never substitute force-push, history
rewriting or ad-hoc cleanup.

When the owner already authorized publication, run `final --deliver --target
<delivery-worktree> --actor <owner> --source <authorization> --message-file <path>`.
It records that authority, completes the same full final and calls the same
publication owner only after success. Missing authorization is refused before validation starts.
Separate final and delivery remain available when the review is needed first.
The push guard checks Git's negotiated old OID and preserves configured hooks;
receive-pack then rejects a competing update atomically without a forced push.

## Workspace cleanup

After confirming publication and advancing the local target, delivery runs
`maintenance cleanup --all-delivered` once. The result reports removals and
retentions with their reasons under `cleanup`. Failure or refusal reports its
cause there and leaves delivery successful. Repeat the command from the target
after an interruption or when a retained checkout is no longer in use.

If cleanup stops after renaming a checkout but before Git removes its
registration, run `maintenance cleanup --all-delivered` from the delivery
checkout before retrying `workspace-open`. If a writer recreated the old
folder, the diagnostic names the original checkout under `signetum/cleanup/`
in the Git common directory, so move the recreated folder aside and run
`maintenance cleanup --all-delivered` to finish.

Cleanup removes a clean batch at its published tip and members at the exact
tips admitted into that batch. It checks completed operation records against
Git and the fetched delivery branch. A synchronized workspace, a branch at
someone else's tip and a workspace whose changes landed through a cherry-pick
or squash stay. `status` also reports content already present in delivery.
An open operation, a fresh base, a changed tip, hidden edits, a held batch or
an active checkout keeps the workspace in place.

To keep a checkout before delivery, run `git worktree lock <path>` from the
repository. Run `git worktree unlock <path>` when it can go. Cleanup reports
each refusal separately and continues. For a missing checkout inspect
`git worktree prune --dry-run` before pruning stale registrations.

For an already adopted project, first have everyone update to a Skill
that supports `reproducible`. Versions through 0.14.3 refuse a manifest
containing that field. Then add the list to the existing `[repository]`
table in `signetum.toml` and commit it. For example

```toml
[repository]
reproducible = ["node_modules/", "/build/", "reports/*.xml"]
```

Cleanup reads the manifest at each checkout's delivered tip. A checkout
opened before the declaration that still carries the earlier manifest
sends its ignored dependencies to `signetum/saved/` once, subject to the
cache and bytecode exceptions below.

The checkout goes with ignored paths declared in its delivered
`[repository] reproducible` list, directories marked by a valid
`CACHEDIR.TAG` and compiled Python files backed by tracked source.
The list uses root Git ignore syntax. It grants no permission to discard
tracked or ordinary untracked files. Without it, cleanup reports how to
declare rebuildable paths. Preparation alone grants no exemption.

Signetum moves other ignored files, including links, into a private directory
under the Git common directory's `signetum/saved/`, preserving relative paths.
Each affected removal reports `saved.path` and `saved.bytes` (regular file
bytes). The queue reports these under `cleanup.saved` by branch. A failed move
keeps the checkout and reports any data already moved. A new delivery can
finish the removal at the new tip. If a path was reused, earlier copies appear
in `previous_saved`. Cleanup checks again after isolating the checkout
by renaming it, before Git removes its registration. A process that still
holds an open file or directory can write after that last check. Lock the
worktree before delivery while such a writer is active.

A socket or FIFO outside declared paths keeps the checkout. Stop its owner
and move or remove the entry before retrying. Move a nested repository with
commits or edits to safety first. If a Git lock file remains after a crash,
check that no Git process is running before removing the named lock by hand.

### Inspect and empty saved data

Signetum never expires saved files. From the delivery checkout, locate the
storage and inspect its contents and disk use, including hidden entries.

```sh
saved="$(git rev-parse --git-common-dir)/signetum/saved"
ls -la "$saved"
du -sh "$saved"
```

Open each directory named in the cleanup results and move anything you need
back to a safe location. To empty the store, wait for cleanup to finish,
then delete the reviewed directories inside `saved` in your file manager.
Keep the directory itself. Deleting a saved directory discards its contents
permanently.

The same proof applies to loose `change/*` and `batch/*` branches. Use
`maintenance cleanup --branch batch/<task>` to select one. Git can refuse
`git branch -d`, in which case the branch stays with its diagnostic.
An interrupted removal resumes from its local record, including after the
checkout or branch disappears. An empty sweep succeeds.

For work without delivery proof that the owner decides to drop, run
`maintenance workspace-abandon <worktree> <confirmed-tip> --actor <owner> --source <confirmation> --reason <why>`
with the owner's actual confirmation of that exact full commit; never infer it.
An Agent may run it itself: `--actor` names the owner and `--source` cites where
the owner confirmed that tip, such as the conversation. It acts on the named
workspace's repository from any directory.
`maintenance leftovers` lists checkouts created outside Signetum and branches
without a checkout that the delivery branch lacks, each with its command; remove
such a branch with `maintenance branch-abandon <branch> <confirmed-tip> ...` under
the same confirmation, never raw `git branch -D`.
It also lists every linked worktree in detached HEAD state, such as a pinned
source snapshot, as `detached_checkout` with its path, HEAD, `reachable` (whether
a branch, tag or remote-tracking ref keeps that commit), `clean` and `state`
(including submodules) and its `workspace-abandon` command. Show the owner an
unreachable HEAD's warning before asking for confirmation. Remove such a
checkout with that command, never raw `git worktree remove`: it refuses
uncommitted work unless `--discard`, staged work always, a locked worktree and
submodules holding commits neither the superproject nor their remotes keep,
then removes checkouts with submodules safely. An `operation_checkout` belongs
to a running `ready` or `batch-continue`, which removes it itself.
Removals leave a retirement record with the tip, outcome and proof under the Git
common directory's `signetum/retired`.

Accepted decision filenames stay stable; final validates source without renaming
authorities or rewriting their references.

If an authorized review needs a remote branch, share a readable name. Its
publisher owns ref cleanup after delivery: verify that the exact remote tip is
reachable from the delivery branch and refuse deletion if the tip has changed.
Preserve unmerged work. Local workspace cleanup does not prune remote branches.

Batch names default to the member task names; that default needs no further
meaning. Pass any short task slug through `--name` only when the default exceeds
the 96-character slug limit or a combined outcome needs one:
`batch-open --actor <owner> --source <approval> --name <task-slug> --member <path> --message-file <path> ...`.
One message file is required for each member, in the same order. Reusing a name does not
authorize a different base or workspace role. Publication uses the caller message.
Ordinary Git merges keep project hooks enabled. `commit-tree` publication runs
the project `commit-msg` hook and fails closed if that hook rejects or changes
the frozen message. Follow the project's commit convention; do not invent a
release subject from the delivery stage.

## Group validation and delivery levels

Members that build one feature together need not each pass a complete member
gate before integration. `batch-admit` admits an approved, committed and clean
member without its own ready, records no ready evidence for it, runs the commit
check on its commits and stops at a conflict for `batch-continue` as usual; an
unapproved member is refused. Ready evidence of the tip, when it exists, is bound
as before. `status` in the batch lists `batch.members` with `own_ready`,
`batch.admitted_without_ready`, `batch.ready.current` and the target's required
level in `batch.delivery`.

Run `ready` in the batch worktree to validate the group once. It checks the exact
batch tip with final's source, proposal, numbering, commitment and commit checks,
selects the member-gate checks from the impact of the batch's combined change
since its recorded base, generates the same delivery review and records a batch
ready credential (`batch-ready-lifecycle-*.json`) with a publication binding. The
credential binds that exact commit, base, configuration, toolchain and selection.
Admitting another member, a combination repair or a synchronization makes a new
tip, which needs a new batch ready or final.

Each delivery target declares the credential it requires in `signetum.toml`:

```toml
[delivery]
branch = "main"

[[delivery.targets]]
branch = "main"
requires = "ready"   # or "final"
```

A target without an entry requires `final`. Delivery applies the stricter of the
level declared at the expected base and at the delivered tip, so a lowering takes
effect only after it has itself been delivered under the earlier policy; no command
option lowers it. `batch-deliver` publishes only with a credential of at least the
required level for the exact tip and base, made by the current engine, whose
binding still holds; a final credential satisfies a `ready` target. The result's
`validation.level` and `validation.required` name both. `final --deliver` and the
merge queue keep running final.

## Merge queue

`queue` runs that cadence over the operations above; it is not another lifecycle
operation and bypasses none of their checks. Run it from the delivery checkout with
the owner's delivery authorization:

```text
queue --actor <owner> --source <authorization> --target <delivery-worktree>
      --message-template <path> [--once] [--interval <seconds>]
      [--push-retries <n>] [--retry-delay <seconds>]
```

Without a non-empty `--actor` and `--source` it refuses before any effect; it never
infers authority. Every commit it causes takes a message rendered from the template:
`${operation}` is `admit`, `deliver` or `sync`, and `${member}`, `${members}`,
`${batch}` and `${subject}` (the member's tip subject, or the subjects of the
delivered members) fill the rest; `$$` writes `$`. A file without placeholders is
used as is, and an unknown placeholder refuses. Follow the project's convention.

Each pass:

1. Finds open member workspaces that are clean, not yet delivered, hold passing
   ready evidence on their current tip, on any earlier delivery tip, and are not in
   another open batch. A batch it resumes first merges a delivery that landed
   meanwhile with its `workspace-sync`.
2. Waits when there is none, or while another process holds a batch lock, such
   as a running final.
3. Opens a batch with `batch-open` and the first of them, in branch order with a
   stacked member after its parent, and admits each other one with `batch-admit`.
   A member whose admission conflicts is skipped and its merge withdrawn with
   `maintenance admission-withdraw`; a refused member is skipped. Both are reported
   with their cause and not retried until their tip changes or a delivery lands. A
   conflict names its resolutions: admit the member by hand and finish with
   `batch-continue`, or synchronize the member, resolve and run ready there.
4. Merges a delivery that landed meanwhile with the batch's `workspace-sync`, then
   runs `final --deliver`. While final runs, members that pass ready open the next
   batch on the same base. When final passed and publication failed, it retries
   `batch-deliver` with doubling delays, without rerunning final.
5. Finishes [delivery cleanup](#workspace-cleanup) from the target after the
   batch process exits. Remaining members keep their tips and ready evidence.

`--once` stops after one pass; otherwise passes repeat every `--interval` seconds
(default 60), and immediately after a delivery. The next pass delivers a batch the
previous final gathered. A failed gate or final is not rerun on the same tip: fix
a member and run ready, and the queue admits its new tip, or fix a combination
defect in the batch. SIGINT or SIGTERM stops it after the current operation. Each
pass prints one structured result with `outcome` (`delivered`, `waiting`,
`blocked`, `batch_failed`, `final_failed`, `publication_failed` or `stopped`),
`admitted`, `skipped`, `next_batch`, `cleanup` and `next`.

One queue runs per repository; a second refuses and names the holder. The queue
records its batch before opening it. A killed queue leaves no batch, or a batch the
operations above recover; started again, it resumes that batch, withdraws an
admission the interruption left open and finishes a publication or the cleanup
after it.

`maintenance admission-withdraw --batch <batch> --tip <member-tip>` withdraws the
pending admission of that exact tip when it produced no commit. It keeps a
retirement record before any Git effect, aborts its open merge, removes the pending
operation and releases the members pending after it, leaving the batch clean at its
earlier tip. A committed admission, another tip or another open merge refuses. Use
it by hand when a conflicting member should wait for a later batch instead of being
resolved in this one.

## Continue an open batch after a Skill update

After [updating the Skill](adoption.md#update-the-skill), continue in the same
batch. Run final again before delivery. Existing ready receipts remain usable
when the member's checked inputs are unchanged.
