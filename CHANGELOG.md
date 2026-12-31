# Changelog

This file records user-visible Signetum releases. Earlier RepoSeal entries retain
their original release history. Git and accepted change records retain reasoning.

## 0.15.0 - 2026-12-31

- Delivery now runs the all-delivered cleanup once and reports removals and
  retention reasons. A cleanup failure leaves the delivery successful.
- Require exact publication and admission records for removal. Keep synchronized,
  contained, locked and dirty workspaces, including edits hidden by Git settings.
  Declare rebuildable ignored paths once in `repository.reproducible` using Git
  ignore patterns. Move other ignored data outside caches to `signetum/saved`
  under the Git common directory and report its path and size. Saved files
  stay there until you remove them. Resume interrupted removals across new
  deliveries and continue past stale or damaged checkouts.

- Before adding `repository.reproducible` to `signetum.toml`, update every
  user's Skill. Versions through 0.14.3 refuse the field. Checkouts still
  carrying the earlier manifest save ignored dependencies once at cleanup,
  except tagged caches and source-backed Python bytecode.
- Move each ignored file once even when Git lists its parent directory too.
  Check the isolated checkout again for files written during cleanup.
  If a folder reappears at the original path, the report identifies the
  preserved checkout and explains how to resume cleanup.

## 0.14.3 - 2026-12-24

- The work and validation reference now asks for a task branch that names what
  changes: no opaque identifier, plan or version label, or generic word such as
  `fixes`, `misc` or `cleanup`.

## 0.14.2 - 2026-12-23

- The commit-check shim of a repository that runs its own engine no longer keeps
  the path of the worktree prepared last. A hook runs the engine of its own
  worktree, else the main checkout's, so removing one worktree no longer refuses
  branch updates in the others or runs another worktree's engine version. With
  no engine the update is refused and names `maintenance worktree-prepare`.
  Run `maintenance worktree-prepare` once to replace a shim already written.

## 0.14.1 - 2026-12-22

- `ready` in a batch worktree gives the member gate commands the batch's range
  values: `{signetum.base}`, `{signetum.ratchet_baseline}` and
  `{signetum.contribution_paths_file}` listing the paths the batch changed since
  its base. In 0.14.0 they were empty, so a gate command that requires its
  contribution paths failed in every batch ready.

## 0.14.0 - 2026-12-22

- `batch-admit` and `batch-open` no longer require a member's own `ready`. A
  member is admitted when its change is approved, its tip is committed and clean,
  its commits pass the commit check and it merges into the batch; a conflict
  continues through `batch-continue` and an unapproved member is still refused.
  Ready evidence is recorded when it exists. The merge queue still admits only
  members whose tip passed `ready`.
- `ready` in a batch worktree validates the batch's exact tip: it applies final's
  source and review checks, runs the member-gate checks selected by the batch's
  combined change and records a batch ready credential with a publication
  binding. Admitting another member or any new commit makes it stale.
- `signetum.toml` can declare `[[delivery.targets]]` with `branch` and
  `requires = "ready"` or `"final"`. A target without an entry requires final.
  Delivery applies the stricter of the levels declared at the expected base and
  at the delivered tip and publishes only with a credential of at least that level
  for the exact tip; its result names `validation.level` and
  `validation.required`.
- `status` in a batch lists the admitted members, which of them were admitted
  without their own `ready`, whether the batch ready is current and the level
  the delivery target requires.

## 0.13.0 - 2026-12-21

- `ready` and `final` judge a commit that has no recorded hook verdict on the
  spot instead of refusing it. They run the commit check on every own commit,
  from the commit itself; one that passes without a verdict gets it recorded and
  is listed as `judged_commits`, and a violation is refused by name. A commit
  whose workspace registration is gone, for example pruned or made in another
  clone, is judged by its content and listed as `commits_without_workspace`. A verdict
  file or a `git replace` entry is no proof. History registered before verdict
  tracking first activated stays exempt.
- `update` updates every installed copy it can identify: the running one and
  those in the Claude Code and Codex user skills directories. `update --check`
  lists each copy with its version. Each copy has its own result in `copies`; one
  that fails keeps its previous content and the others still update. A folder
  that is not a complete Signetum Skill is reported and left alone.
- The commit-check shim, which all copies share in a repository, carries the
  version that wrote it. An older engine leaves a newer shim unchanged and says
  so, and `status` reports whether the shim is intact, damaged, missing or
  unversioned. Releases up to 0.12.1 do not know this rule and can still replace
  the shim; `ready` and `final` then judge the commits themselves, and one
  `update` brings all copies to a release that does.

## 0.12.1 - 2026-12-05

0.12.0 was prepared but never published; this release carries its changes.

- `queue` delivers what passed ready, round by round, as a merge queue: each
  pass opens a batch with every clean member whose tip passed ready, admits the
  others, skips and reports a member whose admission conflicts or is refused,
  runs `final --deliver`, gathers members that pass ready during that final into
  the next batch and runs cleanup. Remaining members stay on their tip, so their
  ready evidence stays valid. It needs `--actor`, `--source`, `--target` and a
  `--message-template` for the commits it causes, runs one pass with `--once` or
  repeats until stopped, retries a failed publication without rerunning final,
  runs one queue per repository and resumes its batch after an interruption,
  merging a newer delivery before admitting more members.
- A member whose ready passed on an earlier delivery tip is admitted into a batch
  on the current delivery tip as it is, without `workspace-sync` or another ready.
  The admission record keeps the batch base and records the member's own
  delivered base; decision clauses delivered since that base are still compared,
  a conflict stops for `batch-continue`, and final still checks the integrated
  batch. Admission previously refused such a member with "operation base is not
  an ancestor of the merge".
- `maintenance admission-withdraw --batch <batch> --tip <member-tip>` withdraws
  a conflicting admission that produced no commit, leaving the batch clean
  without abandoning it. The queue uses it and names how to resolve the conflict.

## 0.11.0 - 2026-12-04

- `maintenance leftovers` also lists linked worktrees in detached HEAD state,
  such as one created with `git worktree add --detach` to pin a source
  snapshot, as `detached_checkout`. Every checkout row now states whether
  another branch, tag or remote-tracking ref keeps its HEAD, with a warning
  when none does, and whether the tree is clean including its submodules.
  A temporary checkout of a running `ready` or `batch-continue` appears as
  `operation_checkout`.
- `maintenance workspace-abandon` removes such a detached checkout with the
  owner's confirmation of its exact HEAD, `--actor`, `--source` and
  `--reason`, and writes a retirement record. It refuses uncommitted work
  unless `--discard` is given, staged work always, and submodules holding
  commits that neither the superproject nor their remotes keep; it removes
  checkouts with submodules safely, without a raw `git worktree remove --force`.

## 0.10.0 - 2026-12-03

- `ready` prepares its checkout only when a check will run. A change whose
  selected checks all inherit passing evidence, such as a documentation fixup,
  passes without running the prepare command. A preparation failure now names
  the shard, its command and the committed source instead of a removed
  temporary directory.
- A project can opt in to a prepared environment by declaring
  `[validation.prepared_environment]` in `signetum.toml`. The environment is
  keyed by the declared inputs, commands, tools and host platform, prepared
  once, kept read-only and reused by later checks; commands receive it through
  `{signetum.prepared_environment}`. A modified entry is refused rather than
  used, and `maintenance cleanup --prepared [--keep N]` evicts old entries.
  Projects without the table behave as before; the manifest schema change is
  additive.

## 0.9.8 - 2026-11-26

- The Skill recommends delivering what is ready, round by round, as a merge
  queue does: whenever admitted members exist and no final is running, run final
  and deliver; members that pass ready meanwhile open the next batch. It no
  longer suggests waiting for a planned set of members.
- A member that fails final is repaired in its workspace and readmitted when
  that is quick; otherwise the other members move on through a new batch after
  the owner confirms abandoning the current one. The guidance names the cost of
  each path.
- A default batch name needs no meaning.

## 0.9.7 - 2026-11-25

- An updated installed Skill can continue an open batch. Delivery requires a
  fresh final after the engine changes. Foreign checkout engines remain refused.
- Ready and final identify commits that skipped the commit check and explain how
  to recreate them through the hook. Existing registered history is grandfathered
  when local tracking first activates.

## 0.9.6 - 2026-11-24

- The commit check refuses invalid change records after approval in registered
  members and batches, including records-only commits. It reports the record
  path and validation cause before the branch moves.
- Final lists superseded invalid record revisions with their commits and causes.
  Contract revisions compare consecutive valid records. An invalid current
  record produces a structured refusal naming the record.
- Rebuilding a 0.9.5 batch under 0.9.6 preserved member ready evidence and
  recorded synchronization history when checked inputs were unchanged.

## 0.9.5 - 2026-11-19

- Abandoning a workspace or branch, or removing a delivered workspace, retires
  its pending operation records and keeps their summaries in the retirement
  record, so a record no longer outlives the work and blocks reopening a batch of
  the same name.
- Before anything is recorded or created, `workspace-sync`, `batch-open` and
  `batch-admit` compute the merge result and run the project's commit-msg hook
  against the final message and the real staged change, so a refusal (for example
  a missing deletion section) leaves no record, branch or worktree and names the
  deleted paths.
- A clean merge a hook refused, left open by an earlier release, takes a corrected
  `--message-file` through `batch-open`, `batch-admit`, `batch-continue` or
  `workspace-sync` and is committed.
- A pending operation whose branch or checkout is gone never blocks a new
  operation; it is retired into the journal.
- `maintenance workspace-abandon --discard` aborts an open merge itself after
  checking the confirmed tip. Without `--discard` it still refuses and names the
  flag.

## 0.9.4 - 2026-11-18

- A commit message the project's commit-msg hook refuses no longer leaves
  anything behind. `workspace-sync`, `batch-open`, `batch-admit`, `batch-continue`
  and `batch-deliver` check it first, so no pending operation, batch workspace or
  branch is created.
- An operation that produced no commit takes a corrected `--message-file` on
  retry, including a clean merge the hook refused because of the staged change
  (for example a required deletion section). Records an earlier release left
  pending with a refused message no longer block a retry.

## 0.9.3 - 2026-11-18

- The Skill description is shorter and states the outcome: develop and deliver
  code changes with Agents, for one Agent or many in parallel.
- `install` also registers a SessionStart hook. In a repository with
  `signetum.toml` it tells the Agent once per session, with one generic notice,
  that development and delivery follow the Signetum Skill; elsewhere it is
  silent. Run `install --host claude|codex` again to add it; `status` reports the
  missing entry. Adoption still writes only `signetum.toml`.
- Signetum provides its own pinned Worktrunk like Python and uv: `setup` selects
  it through Mise, the engine runs it and evidence records its identity.
  Projects no longer need to pin or declare Worktrunk; a project that still does
  keeps working.
- The Skill states the parallel coordination rules: a worker leaves a workspace
  only with every change committed, the coordinating Agent runs heavy validation
  serially, and a failed final is fixed as the whole failure list in one round.
- `status` reports `stalled_workspaces`: member workspaces with uncommitted
  changes and no recent commit, and members with no commit beyond their base.
  It is advisory and offline; `--stalled-after` and `--idle-after` set the
  thresholds in minutes (30 and 60 by default).

## 0.9.2

- Automatic commits take a caller-supplied `--message-file`. The project's commit
  convention remains authoritative. Where the project declares none, guidance
  stays one lightweight Conventional Commit subject and does not assign a type
  from the lifecycle stage.
- Local structured records bind synchronization, admission, publication,
  baselines and decision mappings to the actual commit, parents and tree. That
  exact-object evidence replaces generated Signetum trailers in new operation
  messages; a copied message does not become proof. Each record is validated
  when written and checked against Git where it is used.
- History before the first structured operation stays readable through the old
  engine's exact merge text. Finish a batch an older engine opened with that
  engine before updating.
- A `batch-continue` whose batch gate fails stays retryable: the batch base
  advances only after the gate passes, and admission refuses a batch whose tip
  is a synchronization the base has not reached.
- A stacked member that takes its parent's newer admission through
  `maintenance workspace-sync --batch` now holds that admitted parent tip. A
  later plain `workspace-sync` still reports `unchanged`, and `batch-admit`
  accepts the child instead of comparing against its original base.
- When Signetum develops itself, the commit check runs the engine of the
  worktree updating a branch, falling back to the main worktree's engine, so
  removing a worktree no longer blocks branch updates. Skill installations are
  unchanged.
- Operations reuse exact Git object queries within one invocation.

## 0.9.1

- An invalid change record before the first valid approval stays a diagnostic
  and no longer blocks delivery of an otherwise authorized change. Authorization
  history starts at that approval and does not treat the draft as authority.
- An invalid revision after approval still fails review. A history with no valid
  approval still cannot qualify implementation. Current records still refuse
  `approval.date` in place of `recorded_at`.
- Valid later scope revisions remain reviewed. Configuration schema 6, change
  schema 2, validation evidence 3 and the public protocol are unchanged.

## 0.9.0

The release is a candidate until published.

- Final performs the complete review and validation once, then binds publication
  to the exact source, base, configuration, member evidence and authorization.
  Delivery checks those identities without repeating historical review or tests.
- Add explicit `final --deliver` with owner authorization; separate final and
  delivery use the same safe publication and recovery path.
- Guard the negotiated remote base while preserving existing Git hooks, and
  retain recovery when the remote publication succeeded before local completion.
- Report cleanup as pending after successful publication. Run
  `maintenance cleanup --all-delivered` separately; cleanup failure does not
  turn a completed publication into a failed delivery.
- Keep configuration schema 6, change schema 2 and validation evidence 3.
  Earlier final receipts require a fresh final to obtain the versioned publication
  binding. Finish open batches before updating the Skill and restart sessions.

## 0.8.0

- Enforce six delivery invariants while recording scope revisions without
  contract-digest binding or re-approval. Approval uses actor, date and a neutral
  statement; final review derives later contract revisions from source history.
- Pending observations never block qualification. Record needs a summary;
  resolve needs an observation and reason, with optional evidence.
- Remove owed-node accounting and M5 discharge. Failure receipts retain current
  diagnostics; final still completes every repository-selected shard without
  failure or unreached nodes.
- Infer current member changes, generate optional journal IDs, retry writer
  contention briefly and name open-merge paths and recovery commands.
- Add record schema 2 and configuration schema 6. Existing 0.7 records and
  format-5 configuration remain readable; historical approval digests and owed
  ledgers are ignored. New records use the neutral approval statement, and
  configuration migration happens in a member, separately from Skill updates.
- Preserve stacking, exact-content evidence, explicit delivery authorization and
  cleanup of delivered workspaces and orphaned Signetum branches. Update the
  Skill only after closing open batches; restart sessions after updating.

## 0.7.2

- Cleanup with `--all-delivered` or `--branch` now also finds Signetum branches
  whose worktrees are gone, proves their delivered or contained content, and
  removes them with non-forced Git deletion, reporting each removal or refusal.
- The delivery sweep includes these orphaned `change/*` and `batch/*` branches;
  existing protections for active workspaces and uncommitted work remain in place.

## 0.7.1

- Refuse synchronization and admission merge commits that drop, alter or duplicate
  Signetum's prepared trailers, preserving the branch tip and merge authority.
- Conflict recovery now directs users to `git commit --no-edit` and, for batches,
  `batch-continue`, so the prepared merge message survives resolution.

## 0.7.0

Judge work when it happens, keep batch execution stable, and repay test debt
according to what was actually owed.

- Attribute each implementation commit against its parent approval and path
  bindings. Later re-approval preserves earlier authorized work; member
  re-approval after implementation needs no extra code commit.
- `batch-open` now requires `--actor` and `--source`, recording immutable owner
  authorization in schema-2 workspace registrations instead of an excluded
  draft. Combination repairs use that authorization and appear in final review.
  Existing schema-1 batches retain their legacy authority; older engines cannot
  read the new registration format.
- Pin a batch's engine when it opens and refuse mismatched batch operations.
  Self-hosted engines stay bound to the batch checkout, while installed engines
  retain their version and implementation identity. Legacy unpinned batches
  remain usable. Invalidated evidence names every changed input.
- Verify the effective commit-hook chain after preparation, preserve project
  hooks, and expose inactive checks with a chaining remedy in status. Installed
  Skill shims use the stable launcher through `maintenance commit-check`.
- Refuse added or modified Proposed decisions and rewritten delivered commitments
  before the branch moves, including records-only commits, using final's existing
  predicates. Valid new records and execution refinements remain allowed.
- Passing shards can release retired owed parametrized cases through optional
  node-report `not_collected`, bound to a file-changing commit since the failure.
  Receipts retain the retiring commit and basis; runners omitting the field keep
  existing release behavior. The packaged pytest runner supports
  `--priority-nodes` to report collection retirement.
- A node owed only because it was unreached is discharged when the runner reports
  a non-failing terminal outcome, including a declared skip. Actual failure and
  retry-recovered debt still require a pass or existing journal evidence release.
  Receipts identify discharge outcomes and preserve debt provenance across
  failed or partial gates.

## 0.6.0

Approval now comes first at commit time, and a failed gate names every failure.

- Approval comes before implementation at commit time, not only at final. A
  `reference-transaction` hook that `workspace-open` and `batch-open` install
  refuses a commit in a member or batch that changes anything outside change
  records and decisions before a committed approval of the workspace's own change
  record, by the same rule final and `ready` apply, and names the fix: commit the
  approval first. It needs Git 2.28; final and `ready` still check.
- `batch-open` writes the batch's own draft change record,
  `changes/batch-<task>/change.toml`, excluded from Git status, so a fix that only
  the combination needs has a record to approve first and an unused draft is never
  delivered.
- `maintenance workspace-abandon` and `cleanup --worktree` act on the named
  workspace's repository from any directory.
- A tool missing from the default Mise environment runs under the one Mise
  environment the project declares for it, such as `MISE_ENV=maintainer`;
  otherwise the refusal names the environments to set.
- `workspace-abandon` and `branch-abandon` say that an Agent may run them with
  `--source` citing where the owner confirmed the exact tip.
- A failed gate's failure record (`signetum/failures/<workspace>.json`) and the
  failed operation result list `failed_shards`: every shard that did not pass,
  with its exit code and the failed checks its runner reported, and for a skipped
  shard the prerequisites it was skipped after. The `cause` ends with one line
  naming them all, so a truncated cause no longer hides earlier failures.
  Previously a run whose static shards failed recorded `"failed": []`.
- The node report accepts an optional `"failed_checks": [...]` naming non-test
  checks that failed. They are reported only, never owed. Runners that omit it
  keep working; their failed shards are listed with the exit code alone.

## 0.5.0

The Skill folder is the whole product again, in every agent tool. The
`signetum@signetum` plugin and its marketplace are removed; the command guard
becomes an optional hook that one command registers in the host's own settings.

- Install by unpacking `signetum-skill-<version>.zip` into an agent tool's
  skills directory as `signetum`. Every operation works without the guard.
- `install --host claude|codex` places the Skill in `~/.claude/skills` or
  `~/.codex/skills` and adds one PreToolUse guard entry to Claude Code's
  `settings.json` or Codex's `hooks.json`, keeping other settings. `--skills-dir`
  places the Skill for any other tool, `--source` or `--release` picks the source,
  `--preview` shows the plan and `--remove` reverses it. Codex reviews the hook
  once; updates keep its path and need no new review.
- The guard now applies only in Git work trees whose root holds `signetum.toml`,
  so one user-level hook covers exactly the adopted repositories.
- `status` reports a `guard` entry with the install command and the exact hook
  entry when a Claude Code or Codex Skill runs without its guard. It never blocks.
- `update` reads the newest published GitHub release, verifies `SHA256SUMS`,
  `release-source.json` and the Skill digest, and replaces the folder in place. It
  runs no host plugin manager.
- Adoption writes only `signetum.toml`; it no longer enables a plugin in
  `.claude/settings.json` or `.codex/config.toml`.
- A release is one version change plus its tag. `release pin` and the marketplace
  file are removed.
- Breaking: the Skill moved from `plugins/signetum/skills/signetum` to
  `skills/signetum`. To migrate from the plugin, run
  `sh <skill>/scripts/signetum install --host claude --host codex` from the new
  Skill; it removes a user-scope plugin after the Skill and hook are in place and
  lists a project-scope one with its command. Then run `claude plugin marketplace
  remove signetum` and `codex plugin marketplace remove signetum`, and remove the
  plugin entries earlier adoption wrote to project settings through each
  project's own change.
- A member that migrates a delivered `signetum.toml` the engine no longer loads
  is admitted: `status`, `batch-open`, `batch-admit` and batch synchronization
  read only the identity, repository and delivery tables of the older batch
  manifest, the batch gate validates the merged manifest, and `status` reports
  the cause.

Delivering parallel work needs less manual recovery:

- A remembered failing test that the change deleted or renamed is released when
  its shard passes without it, and the receipt lists it; every other first
  failure stays owed. Failed results list `first_attempt_failures`.
- `SIGNETUM_VALIDATION_WORKER_LIMIT` caps every shard's workers on a shared host;
  receipts record the allocation and load average.
- `change resolve` accepts the record's `--id` as target and a pytest node id as
  evidence, and its help and refusals show each form. `change why <clause-id>`
  gathers one clause's revisions, approvals and commits.
- A member keeps its own change after `workspace-sync --batch`.
- `workspace-open` opens a member on a delivered manifest the engine no longer
  loads, so that member can migrate it.
- Members after an admission conflict stay pending; `batch-continue` admits them.
- Journal writes lock only their own worktree; others never wait.
- `status` is compact by default; `--verbose` adds resolved observations.
- A failing prepare shard names itself, its command and the adapter's expected
  action; a prepare shard may rebuild ignored state and continue.
- `maintenance leftovers` lists checkouts and branches created outside Signetum;
  `branch-abandon` and `workspace-abandon` remove them with the owner's confirmed tip.

The release is a candidate until published.

## 0.4.0

Every workspace ends delivered, contained or abandoned, and only that proof
removes it. An open batch takes a sibling's delivery without being reopened, and
concurrent decision clause identities are refused before they are integrated.

- Contained: a clean workspace whose commits outside the delivery branch are all
  patch-equivalent to delivery commits, with no merge resolution of its own, or
  whose changed paths all have the same content in the delivery branch. Cleanup
  removes it like a delivered one, including a batch left over after its members
  landed through another batch.
- `batch-deliver` now sweeps every registered workspace after publication, not
  only the delivered members, and `maintenance cleanup --all-delivered` runs the
  same sweep. Dirty, fresh, mid-operation and uncontained workspaces stay with a
  reason. `--discard` requires a selected worktree or branch.
- `maintenance workspace-abandon <worktree> <confirmed-tip> --actor --source
  --reason [--discard]` removes undelivered work only with the owner's
  confirmation of that exact full commit. It refuses delivered or contained
  workspaces. `maintenance batch-discard` is removed; abandon replaces it.
- Cleanup and delivery results list each removed workspace with its branch, tip,
  outcome and proof instead of a bare path. Each removal writes a retirement
  record under the Git common directory's `signetum/retired`.
- `status` lists every registered workspace with the outcome it proves against
  the last fetched delivery branch, or the reason it stays.
- `maintenance workspace-sync` run in an open batch merges the fresh delivery tip
  as a merge commit and advances the recorded batch base to it. Admitted members
  stay admitted with their ready receipts and plans, the batch gate runs over the
  merged commits, and `final` and `batch-deliver` then bind the new base. A
  conflict stays open for `batch-continue`. Delivery history that does not descend
  from the batch base, or `--batch` named from a batch, is refused.
- `batch-admit` and batch synchronization refuse when two different changes write
  one decision clause ID, naming the clause, both changes and their workspaces.
- A member that synchronized delivered change records no longer claims their
  decision clauses at admission, so a batch sibling may amend those clauses.
- `batch-deliver` onto a delivery branch that moved names batch synchronization
  as the recovery.
- A member that changes the engine or the manifest schema no longer strands its
  ready siblings. `batch-admit` run with the batch's engine accepts a sibling's
  ready receipt produced by an older engine without rerunning its checks, as long
  as the sibling's own inputs are unchanged; the batch gate then runs over the
  merged result. An engine that cannot read a newer manifest names this path
  instead of reporting only an unknown field.
- Member ratchets measure their baseline in a checkout prepared by the declared
  prepare gate, so a baseline command that needs the project environment runs.
  A baseline that cannot be measured now fails the shard with its cause instead
  of passing against an empty baseline; `baseline_unavailable` is removed from
  the ratchet details.
- Stacked members split one large change into a chain delivered through one
  batch. `workspace-open <branch> <parent-branch>` bases a member on another open
  member's tip and records that parent; its `ready` selects only its own diff.
  In a stacked member, `maintenance workspace-sync` merges the parent's later
  commits until the parent is delivered, and `ready` and admission refuse until it
  does. `batch-admit` requires the parent admitted first at the exact tip the child
  holds. The final review names each member's parent, and the `status` next action
  names the needed sync or the admission order.
- Breaking: `changed` is removed; the lifecycle has seven operations. `ready` is
  the development loop (commit, ready, fix, ready), and `ready --explain` shows its
  selection without running checks.
- Admission and `batch-continue` run only the declared batch gate, which may run
  no integration check; they no longer refuse a gate that does not run the member
  shards an increment selects. Final stays complete, so cross-member failures
  surface there.
- Breaking: the shard field `covers` is removed; a manifest that declares it is
  refused at load. Delete it from `signetum.toml`.
- A defect that appears only when members combine may be fixed by commits made
  directly in the batch under the batch's own approved change record. Final
  attributes each such commit in the review and refuses an unattributed direct
  implementation commit; after a failed final, `status` names both repairs.
- Recording a decision no longer costs a validation round. A commit that changes
  only change records, keeping every contract digest, keeps the member's ready
  evidence: `ready` runs source admission and no check, and admission, `status`
  and final accept the earlier receipt. A records-only batch increment runs no
  batch gate check. In test inheritance a change-record path affects no shard.
- `change record`, `resolve`, `retract` and `retire` work in a batch for the
  changes it integrates, without claiming them; final attributes such record-only
  batch commits to those changes.
- Breaking: `change resolve --disposition deferred` needs only a reason; the
  follow-up requirement and its approved transfer are no longer required. An
  optional `--followup change-id[#REQ-ID]` may name an approved change on any
  local branch and is judged only when written. The final review lists every
  deferred item in a top-level `unfinished_work`.
- Resolution evidence may also name a machine-local validation receipt.

Signetum ships as one plugin for Claude Code and Codex: the Skill plus a command
guard, installed and updated by the host plugin managers.

- Install with `claude plugin marketplace add R0k1e/Signetum` and
  `claude plugin install signetum@signetum`, or `codex plugin marketplace add
  R0k1e/Signetum` and `codex plugin add signetum@signetum`. The Skill is now
  `signetum:signetum`. Remove an earlier standalone copy in
  `~/.claude/skills/signetum` or `~/.codex/skills/signetum`, or both Skills stay
  listed, and review the plugin hook in Codex at its next start.
- The plugin's Bash PreToolUse guard refuses stash, destructive reset, restore,
  clean and checkout, forced checkout or switch, force push including
  `--force-with-lease`, unbounded `rm -rf`, any `git merge` or `rebase`,
  `wt step rebase|push`, `wt merge`, ad-hoc `git worktree add|move|remove`,
  `wt remove`, `wt switch --create`, `git branch -D` and pre-commit on a tree with
  unstaged changes, and names the Signetum operation to use. Quoted mentions and
  read-only Git pass. A guard that cannot run allows the command.
- Adoption also enables the plugin at project scope in `.claude/settings.json`
  and `.codex/config.toml`, so the guard follows adopted repositories.
- The engine environment moves to `~/.local/share/signetum/runtime/<fingerprint>`
  and is shared by every installed copy; run `setup` once after installing the
  plugin.
- `update` checks the release pinned in the marketplace against the project and
  upgrades each host through its plugin manager. `update --to`, `update --source`,
  version directories and entry switching are removed.
- Other agent tools, such as OpenClaw, Grok, Gemini CLI or Cursor, install the
  same Skill folder as a plain Skill from `signetum-skill-<version>.zip`, without
  the guard; Claude Code and Codex users install only the plugin. Receipts and
  `batch-deliver` still carry the protocol guarantees without the guard. `update`
  on a plain Skill replaces the folder in place after the same compatibility
  check, runs no host command and refuses a folder inside a Git work tree;
  results report `install` as `plugin` or `plain`.

A long validation round loses less work: owed nodes run first, unrun nodes stay
owed, and one failing check no longer hides the others.

- Breaking: `SIGNETUM_NODE_REPORT` is removed. A runner that reports node
  outcomes must declare `{signetum.node_report_file}` as a whole argument of its
  shard command; the packaged pytest runner takes it as
  `--node-report {signetum.node_report_file}` before `--`. The report keeps
  `{"failed": [...], "passed": [...]}` and may add `"unreached": [...]`, read even
  after the shard's time bound. Unreached entries fail the gate, the result
  reports their count, and the next gate owes them.
- `{signetum.priority_nodes_file}` is replaced by a file,
  `{"schema_version": 1, "nodes": [...]}`, listing the entries that shard owes
  from an earlier failed gate, to run first. Unknown `{signetum.*}` arguments are
  refused.
- `after = [...]` on a shard orders it after other shards without skipping it
  when they fail, so one round reports every failure. `requires` still gates.
- `ready` inherits test evidence per shard. Impact rules decide, with or without
  a selection provider, which `inherit = true` shards the paths changed since
  the previous ready affect; each unaffected shard reuses that ready's passing
  evidence and the affected ones rerun. A modified test file reruns only the
  shards its rules name. A path no rule explains still reruns every shard, and
  final, batch admission and continuation never inherit.
- `after` no longer adds its prerequisite to a gate: it only orders shards the
  gate already runs. `requires` prerequisites still run with their dependents.
- When no implementation commit follows the latest approval, `ready` refuses
  naming the approval commit, and its expected action and the `status` next
  action give the remedy.

Every engine value now reaches a runner through a declared command placeholder.

- Breaking: `SIGNETUM_BASE`, `SIGNETUM_RATCHET_BASELINE`,
  `SIGNETUM_CONTRIBUTION_PATHS`, `SIGNETUM_ADMISSION_BASE`,
  `SIGNETUM_VALIDATION_WORKERS`, `SIGNETUM_RECOVERY_REPORT` and
  `SIGNETUM_SCHEDULE_FILE` are removed. A shard that needs one must declare
  `{signetum.base}`, `{signetum.ratchet_baseline}`,
  `{signetum.contribution_paths_file}` (a file holding
  `{"schema_version": 1, "paths": [...]}`), `{signetum.admission_base}`,
  `{signetum.validation_workers}` or `{signetum.recovery_report_file}` as a whole
  command argument. Range values outside the member and batch gates, and the
  admission base outside a batch gate, are explicit empty arguments.
- Breaking: the scheduling weights file is the `[validation] schedule_file`
  setting, which must be listed in `repository.lockfiles`, and reaches a runner as
  `{signetum.schedule_file}`. Declaring that placeholder without the setting is
  refused.
- Breaking: the packaged pytest runner takes `--recovery-report`, `--workers` and
  `--schedule-file` before `--`, next to `--node-report`; repositories using it
  must declare `--workers {signetum.validation_workers}` and
  `--recovery-report {signetum.recovery_report_file}` to keep worker allocation
  and retry recovery evidence.
- A ratchet command may declare `{signetum.validation_workers}`; no other
  placeholder. An engine run inside an outer pytest-xdist worker still runs one
  lane.

Small synchronization repairs.

- A conflicted `maintenance workspace-sync` names `git commit --no-edit` as the
  way to keep its `Signetum-Sync` trailer. If the trailer was lost, rerunning the
  same sync recognizes the merge it recorded and reports `recognized`, so the
  source's paths no longer count as the member's own.
- A batch synchronization merge subject names the batch branch once instead of
  `batch/batch/...`.

## 0.3.3

Batch gates can declare which member shards they stand for, and a recorded root
cause releases one remembered failed node.

- A validation shard may declare `covers = ["<shard>", ...]`: the shards whose
  selected checks it executes for its own range. Batch admission accepts a
  selected shard when a batch-gate shard covers it, directly or transitively.
  Manifest load rejects covers that name an undeclared shard, the shard itself,
  a world shard, a world covering shard, or a cycle.
- A remembered failed node is released when a change record observation of the
  workspace names it as evidence with its root cause, even when its shard stays
  selected. Without that record it must report passing in the next run. A
  retry-only pass still never offsets a first failure.

## 0.3.2

Declared commands use one Mise resolver, and ready qualifies the committed tree.
The release is a candidate until published.

- Preparation, tool identity, shard commands, findings commands, and ratchet
  diagnostics run through `mise exec --`. Repository Git context and foreign
  Python environments are removed. The Skill engine environment is not prepended
  onto application PATH.
- `ready` prepares and checks a temporary detached checkout of the member commit.
  The editing worktree stays. The result shows each carried approval's actor,
  date, source, and contract digest.
- `adopt inspect` reports tool versions, the Git 2.7 and 2.17 floors, and PATH
  uv beside `mise exec -- uv`. A difference does not fail inspection.
- `update --check` can send a GitHub token without printing it. A rate limit
  stays unavailable and names `update --source`.
- `batch-deliver` states that source and target are worktree directories and the
  last two arguments are full commits.
- A repeated adopt preview names the existing file. `change open` without a
  member workspace names `workspace-open`.
- A manual merge or a copied `Signetum-Sync:` trailer still does not move the
  ratchet baseline. A failed ratchet now lists those merges and names
  `maintenance workspace-sync` and `maintenance workspace-sync --batch`. Member
  gate shards receive `SIGNETUM_BASE` and `SIGNETUM_RATCHET_BASELINE`, and the
  member receipt binds both.
- Workspace listing ignores detached checkouts, so a concurrent `ready` no
  longer makes `workspace-open`, `batch-open`, and cleanup refuse the listing.
- `batch-admit` and `batch-continue` select checks over the commits added since
  the batch's last passing gate. The batch gate must cover the member shards that
  selection requires, the complete member gate without a provider, or the
  operation refuses before checks run. One admission of several members is one
  range, and batch shards receive its start as `SIGNETUM_ADMISSION_BASE`. A
  documentation-only admission that selects nothing still passes. Signetum's own
  batch gate is now its member gate.
- A failed member, batch, or final gate writes a failure receipt under the Git
  common directory's `signetum/failures`. It names the workspace, changes, tip,
  first-attempt failed nodes, and nodes that passed only on retry. Runners report
  nodes through `SIGNETUM_NODE_REPORT`; the packaged pytest runner does.
- Before running checks, the next gate in that workspace refuses and lists each
  remembered node that is neither selected again nor named with its root cause by
  a `change record --evidence <node-id>` observation. A reselected node must pass
  in that run. A retry success still never offsets a first failure.

## 0.3.1

Signetum's own Git commands use spellings available since Git 2.7. The release
is a candidate until published.

- Discover the primary worktree from blank-line `git worktree list --porcelain`
  and resolve relative Git paths without newer rev-parse or branch options.
- Signetum's own commands need Git 2.7 or newer. Worktrunk stays at 0.74.
  Cleanup through Worktrunk needs Git 2.17. Worktrunk 0.75 or newer needs Git 2.43.

## 0.3.0

Signetum is a standard Skill for reliable Agent development and delivery, from a
single Agent across sessions to parallel work in evolving repositories.

- Install one complete Skill with its own locked execution environment. Review
  project bindings while retaining application tools, dependencies and entry files.
- Keep approved outcomes, significant decision history and a concise derived
  decision set so later sessions can continue without repeating decisions.
- Develop in isolated worktrees, integrate named changes and explicitly deliver
  the exact checked source using readable branches and commit subjects.
- Run existing project checks, preserve first failures and settle owned processes.
  Optional selectors, weighted scheduling and CI partitions retain complete final checks.
- Start through the bilingual homepage and one installation/adoption guide.

### Updating from RepoSeal

This release replaces the template and copied runtime with the `signetum` Skill.
It uses manifest schema 5 and protocol 2; projects declare compatibility instead of an engine code hash. Existing projects require an explicit
reviewed adoption; installing the Skill does not update them automatically.
Historical tags remain unchanged. The release is a candidate until published.

## 0.1.0 - 2026-08-30

- Start the public Template version line without rewriting the historical v2
  and v3 architecture tags.
- Use self-contained TOML Review and Specification contracts.
- Enforce Review-to-Specification-to-Plan ownership in member and final gates.
- Align the copied repository's delivery branch with GitHub's `main` default.

## 3.0.0 - 2026-08-30

- Separate the RepoSeal engine branch from the rendered default-branch Template.
- Rename the distribution, import package, manifest identity, CLI, receipts,
  and profile authority to `reposeal` without compatibility aliases.
- Add a deterministic, minimal Template with equivalent English and Simplified
  Chinese entry points and no engine, editor, or maintainer residue.
- Package the eight lifecycle operations so cloned repositories pin one exact
  released RepoSeal version instead of vendoring engine code.

## 2.0.0 - 2026-08-30

- Launch RepoSeal as an Agent-native, standalone GitHub Template.
- Establish “Seal every change with evidence” as the public product position
  with one canonical seal-and-repository visual identity.
- Document the complete Review-to-acceptance lifecycle, Agent Team batch
  delivery, behavior-oriented testing, and customization boundaries.
- Introduced typed repository manifests, profiles, and the check-only CLI.
- Added Review, Specification, Plan, evidence, delivery, acceptance, and reopening traceability.
- Added isolated workspaces, named batch assembly, frozen final validation, and explicit delivery.
