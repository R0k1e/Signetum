# Work and validation

Use the registered member workspace and its immutable base. Ready checks a
temporary detached checkout of that committed tip, so an ignored file that is not
in the commit cannot satisfy preparation. The editing worktree stays. Ready first
resolves the selection and inheritance and prepares the checkout only when a shard
will execute. A failing prepare shard names the committed source and its declared
command; fix the cause, commit and run ready again, since the checkout is gone.
Use a short task branch that names what changes, such as `change/isolate-runtime`:
never an opaque identifier, a plan or version label, or a generic word such as
`fixes`, `misc` or `cleanup`.
Follow the project's commit convention. Subjects describe a durable outcome; keep
related changes together instead of committing each journal event separately.
Use concise specific change bullets when the project requires them, and explain
removed or replaced authorities. Keep decision rationale in its owning change,
not repeated in commit messages; omit transcripts and command logs. Commit human
approval before implementation and preserve commits already bound to evidence.
If ready refuses as plan stage, add an implementation commit after the named
approval commit, as its expected action and `status` say; changes inside that
commit do not count. Never amend, rebase or reorder history to fix it.
Workspace opening and every successful preparation install or verify the
`reference-transaction` commit check. Status reports the functionally probed
`active | inactive` chain and warns when inactive; see the
[adoption guide](adoption.md) for the project-owned hook snippet. Skill hooks
call the stable launcher rather than an interpreter in a replaceable cache.
The check judges each new implementation commit against its parent approval.
A recorded synchronization,
admission or publication commit must keep the exact message frozen for that
operation. Ready and final judge every own commit with the same check, so a commit
made where the hook did not run, or whose workspace registration is gone, passes
or is refused on its own content. Where the project declares no commit convention, use a lightweight
Conventional Commit subject without assigning a type from the lifecycle stage.
It also refuses added or modified Proposed decisions and rewritten delivered
commitments through the predicates final uses. These checks read committed
snapshots; the registered base identifies delivered packages. A new single-parent
commit must leave a valid change record for a package introduced in the workspace
once a valid approved version exists in its history. Invalid drafts can be
committed before approval. Records-only commits also undergo these checks.

Signetum runs its own pinned Worktrunk, so a project provides none. When another
declared tool is missing from the default Mise environment, Signetum runs it under
the one environment the project declares for it (`mise.<env>.toml`); otherwise
the refusal names the `MISE_ENV` to set.

Only `workspace-open` creates a registered worktree. Read history with read-only
commands (`git log/show/diff/blame`, `git show <commit>:<path>`). When a full older
tree is needed, extract it in a scratch directory with `git archive` or a throwaway
`git clone --shared`, never `git worktree add`. Inspect another worktree with
`git -C <path>` instead of `cd`. Never run the product or tests against the
owner's real instance, credentials, ports or personal browser.

Find and extend the existing implementation owner. Reproduce changed behavior
through its public boundary and validate the approved contract with the existing
runner. Without a selection provider, run the full declared member gate. An
explicit provider may select checks; this skill does not select an application
language or replace its test system.

Choose the cheapest layer that can expose each distinct risk. Pure rules and
input combinations belong in unit/property tests; integration traverses necessary
public boundaries. Use installed artifacts or a complete lifecycle only when that
boundary is at risk. Configuration/component matrices use supplied values and minimal materials;
repository acquisition and source binding have their own necessary real tests.
Do not create a Git repository, install an environment or copy the full product
for each pure rejection case. State the risk briefly in the existing execution plan, not
in another test inventory. A documentation rewrite alone needs link/static checks,
not a new behavior suite.

Before changing tests, classify existing affected evidence as retain, extend,
merge, replace, delete or new. Keep necessary real traversals for distinct public
contracts and put pure matrices in core tests. Generated/installed execution
checks their own boundaries; it does not mechanically repeat every shared case.
Tell the user the affected test files, reason and retained or replacement evidence
before modifying them. Explicitly disclose removed coverage, relaxed assertions,
new skips and threshold reductions; a green result does not justify weakening an
approved obligation. Summarize test changes and actual checks in the final user
review without creating a separate test report.

Add only functional tests that drive observable behavior through a real boundary.
Do not add implementation-shape, vocabulary-scan, key/catalog-presence or
mapping-table tests, and do not assert runtime-generated sentences verbatim.
Tests never read real credentials or the real home.

Do not pin teaching prose or private call order. Keep mutable test resources
independent and reuse only successful immutable preparation. Independent consumer
fixtures isolate caller-only test/interpreter configuration while retaining
enclosing allocation and process-ownership markers.

Use `status` for the current workspace, findings, recorded evidence and next step;
it lists unresolved findings with counts, and `status --verbose` adds resolved ones.
`ready --explain` displays the check plan without executing it. Status does not
requalify tools or grant readiness. `ready` is the feedback loop: commit, run it,
fix, commit and rerun until it passes on the current tip.

For explicit development feedback, use the repository's configured diagnostic
utility: `test run --shard <declared-shard> -- <native-test-arguments>`. It appends
arguments to the existing command, preserves its declared targets and uses the
normal allocator and supervisor without registration or readiness evidence.
Prepare its environment and required build inputs first. Native runner options
are repository-specific; the skill does not guess a framework or rewrite argv.
Do not independently multiply worker counts inside an enclosing parallel run.
A runner bounds its parallelism by the shard's declared `workers` and
`worker_memory_mb` through `{signetum.validation_workers}`; on a shared machine the
operator caps every shard with `SIGNETUM_VALIDATION_WORKER_LIMIT`. A first failure
under load still fails; the receipt records the allocation and load average.
Use observed setup/call/teardown and phase cost to decide whether a wider shard
or grouping helps. Do not introduce a permanent timing/count gate or handwritten
test inventory. Stop repeating verification once relevant checks pass unless a
new change or unresolved concern requires another run.

When `maintenance workspace-sync --message-file <path>` stops on a conflict,
resolve the paths and commit with `git commit --no-edit`, which keeps the message
frozen when the operation started. The commit check refuses a different message
while that merge is in progress and names `git commit --no-edit`. In a batch,
follow it with `batch-continue` to validate and finish the recorded operation;
`batch-continue` can also commit a staged resolution with that same message.
Pass `--message-file` on `workspace-sync`, `batch-open`, `batch-admit`,
`batch-deliver` and `final --deliver`. One admission file is required for each
`--member`, in the same order. `batch-continue` uses the frozen message; a file
supplied then must match it. A merge an older engine started finishes with the
engine that opened its batch. History before the first structured operation stays
readable through the old engine's exact merge text; a copied trailer does not
become proof, and once an operation is an ancestor a later commit cannot fall
back to message proof. Retry the same operation after a crash; do not create a
second merge. A completed operation that is not on the branch does not authorize
another one. `maintenance record-decision-mapping` binds a human numbering
commit to its approved base. Records stay local to this repository and are
checked against Git where they are used.

## Significant records

Read this section when a finding needs a durable answer.

Use `change record` for a finding that changes implementation, authority, scope or the
delivery explanation. Use `change resolve`, `change retract`, `change reconcile` or `change retire` for its
standing answer and accepted decision changes. Ordinary writes take semantic
arguments; the tool binds the current approved change and history identity:

```text
change record --summary "What was found"
change resolve --target <observation-id> --reason "What resolves it"
change reconcile --id accepted-decisions --reason "Apply the approved proposals" --accept-decisions
```

Use the returned observation ID as the exact resolution target; the record's
`--id` also works. `change resolve --help` shows every form with examples. `--id` is a
stable retry identity: the same content is idempotent; changed content needs a
new identity. Omit `--id` to generate one. The current member infers its change;
use `--change <id>` when a batch has several possible changes. Requirements,
reason and evidence on record, and evidence on resolve, are optional. `--expected-history` can explicitly bind a previously reviewed
view; a stale write refuses. Evidence is optional descriptive context; it does
not qualify validation or block a gate. Resolve writes a pytest node ID as its file.
Writes in other worktrees never wait for each other. A writer in the same
worktree retries briefly before naming the retry command. `change why <clause-id>`
shows one decision clause's revisions, reasons, approval source and commits. A deferred resolution uses `--disposition deferred` with a
`--reason` that says who decided and what remains owed; an optional `--followup
change-id[#REQ-ID]` names an approved change on any local branch. The final
review lists every pending observation and deferral under `unfinished_work`.
Observations never block ready, admission, continuation or final. A commit that changes only
change records keeps the member's ready evidence: `ready` starts no check, and
re-admission runs no batch gate. In a batch, the same commands record, resolve or
defer findings of the changes it integrates; commit them there, and final checks them.
`change retract` takes the target and exact prior `--resolution` ID.

### Conditional atomic edits

Read only for an atomic combination or exact evidence retirement.
The advanced structured `--request` plus `--expected-history` path remains for
atomic combinations and exact evidence retirement. Do not mix it with semantic
fields. Both paths use the same locked writer and committed approval. On refusal,
no write occurred: inspect the reason, commit changed authority bindings if
needed, and verify the returned applied transaction after retry. Never force a
replacement or edit JSONL. Ordinary command output stays in local logs.

Commit significant source events before validation freezes the source. Run the
repository's targeted checks during work and its member gate for ready. A first
failure remains failed even when a diagnostic retry passes; after fixing it,
run ordinary validation again. Failure receipts retain current-run failed shards,
checks, failed nodes, retry-recovered nodes and unreached nodes for diagnosis.
They create no owed-node ledger or later selection obligation. An unreached
selected node fails that run. Final runs every shard the repository selects to
completion without failure or unreached nodes. The compatibility
`{signetum.priority_nodes_file}` contains an empty node list. Repository
configuration and the operating model own scheduling, preparation, concurrency
and test selection; these are not protocol invariants.

Order work so each check runs once. Settle dependency and lockfile updates
once, since they change validation inputs and rerun every shard. Commit every
non-record deliverable, including acceptance documentation, before final; keep
acceptance conclusions in the change journal, where records-only commits keep
ready evidence. Any later commit outside change records needs a new ready and final, or a new
batch ready where the delivery target accepts it.

Preserve unrelated files and processes. Stop at a clean ready unless integration
or delivery is authorized. Validation never appends its own success to source.

When a ready reruns a slow shard after an unrelated change, `ready --explain`
shows why; the optional [validation speed](adoption.md#validation-speed) settings
describe impact rules, `inherit = true` and worker budgets. For explicitly
requested project selection, weighted pytest scheduling or CI splitting, read
[optional validation optimization](validation-optimization.md). Keep these
opt-in; do not expand every repository adoption to include them.

## Coordinating parallel members

Read only for multiple members or integration coordination.

Before delegating, the coordinating Agent names each member's outcome, worktree,
owned scope, dependencies and shared interfaces in the existing execution plan.
Resolve shared contract choices before dependent implementation; synchronize through
the declared owner instead of changing another member's worktree. Independent
members can proceed while an affected choice is pending.

Keep mutable dependencies, reports and scratch local. Bound concurrent gate runs
at the caller; per-operation and nested limits are not a host-wide scheduler.
A worker ends its work on a workspace only with every change committed; work in
progress may be committed and amended later. Heavy validation (ready, final and
the batch gate) is run by the coordinating Agent, one at a time, not by several
workers at once. When final fails, fix the whole failure list in one round and
rerun final once. Signetum does not schedule Agents; `status` lists member
workspaces that hold uncommitted changes without a recent commit and members
with no commit beyond their base, so the coordinator can find stalled work.
The named integration owner admits exact member tips, handles conflicts and runs
the batch validation the delivery target requires. Admission needs an approved,
committed and clean member, not its own ready, so members that build one feature
together can be admitted as a group without a complete member gate each and
validated once by `ready` in the batch, as [delivery and recovery](delivery-recovery.md#group-validation-and-delivery-levels)
describes. A later member change needs a new admission and a new batch validation.
A clean Git merge does not establish semantic compatibility; validate the integrated
behavior and reconcile conflicting decisions through the ordinary protocol.

### Stacked members

Split one large change into a chain of smaller changes, each with its own
approved change record. `workspace-open <branch> <parent-branch>`, naming another
open member's branch as base, records that parent and its exact tip as the
immutable base; approve the child against that base. The child's ready selects
only its own contribution and still checks its complete tree. When the parent
commits again, ready and admission in the child refuse until
`maintenance workspace-sync --message-file <path>` in the child merges the parent's new tip; a stacked
member syncs from its parent until the parent is delivered. Paths it brings are not
the child's contribution. Never rebase a member onto its parent. The `status` next
action names the needed sync or the admission order.
