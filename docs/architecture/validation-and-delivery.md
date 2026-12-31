# Validation and delivery

Qualified evidence observes clean exact source, declared inputs, tools, graph,
profiles and schema. Checks can write owned ignored output but cannot change
tracked source. Diagnostics can inspect dirty work and never issue readiness.

## Check execution

One dependency/verdict core serves diagnostics, member qualification and final.
Dependencies run in order, failed `requires` dependencies block descendants, independent
failures are collected, and a successful retry cannot clear a first failure.
A gate runs the shards it lists and the `requires` prerequisites whose output
they need. A shard's `after` prerequisites only order it among shards the gate
already runs and never add one; their failed verdict does not skip it, so one
round reports every failure. An infrastructure error in either kind still skips
dependents.
A shard command receives every engine value only through declared whole-argument
`{signetum.*}` placeholders; no engine value travels in the environment.
Configuration refuses unknown names, partial-argument use, placeholders in
findings commands, any but `{signetum.validation_workers}` in ratchet commands,
`{signetum.schedule_file}` without `[validation] schedule_file`, a declared
validation input, and `{signetum.prepared_environment}` without
`[validation.prepared_environment]` or in a shard that does not require its shard. `{signetum.recovery_report_file}` receives the runner's
retry-recovered nodes and `{signetum.validation_workers}` the allocated worker cap.
`{signetum.node_report_file}` receives first-attempt
`{"failed": [...], "passed": [...]}` with optional `"unreached": [...]` and
`"failed_checks": [...]`, the non-test checks that failed, reported only; the
packaged pytest runner takes these as `--node-report`, `--recovery-report`,
`--workers` and `--schedule-file`. The engine reads it after the
shard ends, including after its time bound. Unreached entries fail the shard and
the result states their count. `{signetum.priority_nodes_file}` remains an empty compatibility input. Failure
receipts retain only the current run's failed shards, checks, first-attempt
failures, retry-recovered nodes and unreached nodes. They never create debt for
a later gate; old ledgers are ignored. Unreached nodes and first failures fail
the current run. Final executes every repository-selected shard to completion
without failure or unreached nodes.
Same argv does not make distinct shards interchangeable. Only explicit successful
preparation can be reused within an operation, and across checkouts only through a
declared prepared environment.

A repository may declare one prepared environment in
`[validation.prepared_environment]`: the prepare shard that builds it (`shard`),
the paths it must produce (`outputs`), the committed paths that determine it
(`inputs`) and the declared tools that run it (`tools`). Its key is the sha256 of
a versioned document of the input blobs and every submodule gitlink in the
prepared checkout's Git index, the command digests of the shard and its `requires`
closure, the outputs, the tool identities observed as evidence observes them, and
the host system and machine. Entries live at
`<git-common-dir>/signetum/prepared/<key>/`. On a miss the shard runs once under a
per-key lock with `{signetum.prepared_environment}` naming the entry's fixed
`root`; tools record absolute paths in what they build, so the root is never
moved. After the outputs exist the root is made read-only and the entry is
published by atomically renaming its `entry.json`; a failure removes the
unpublished entry. Concurrent preparations of one key wait for that lock and reuse
the result. Wherever the shard would run, in preparation or a gate, a published
entry is reused instead; a shard taking the placeholder holds the entry shared
while it runs and refuses when none is published. Each use first compares the
entry with its recorded digest of names, types, permissions, sizes, modification
times and link targets and refuses on a mismatch, naming `maintenance cleanup
--prepared`; contents are not read, so a rewrite keeping size and time, or a
writer ignoring permissions, is not detected. Receipt shard details record the key
for the shard and every shard that took the placeholder. Undeclared inputs are the
project's responsibility; the detached checkout still exposes missing committed
files. A ratchet command cannot take the placeholder, so the declaration refuses
ratchet commands. Without the declaration preparation is unchanged.

Tree checks bind immutable source and tools. World checks observe mutable external
state, run fresh at final and never qualify reusable member evidence. A failing
finding-aware shard needs exact approved unexpired waivers for all findings;
empty/malformed reports, uncovered findings and expired waivers fail. Waived is
recorded separately from passed.

The repository owns uv preparation and build dependencies. Build clears stale
artifacts before installed tests. Static hooks do not duplicate the named Ruff,
format or ty owners. Member ratchets compare structured diagnostic multisets
against verified source, measured in a checkout of that source prepared by the
declared prepare gate and cached once measured. A baseline that cannot be measured
fails the shard with its cause and is never cached. Only a
`maintenance workspace-sync` merge with its structured operation record moves that
baseline. A failed ratchet lists unrecorded merges and names `workspace-sync` and
`workspace-sync --batch`. Member and batch gate shards may declare
`{signetum.base}`, `{signetum.ratchet_baseline}` and
`{signetum.contribution_paths_file}`, a file holding
`{"schema_version": 1, "paths": [...]}` of repository-relative paths owned by the
member, excluding synchronized upstream changes; in a batch gate the base is the
increment start. The opening base remains immutable. Each member shard's receipt
details record these values, and admission and test inheritance require their
current values. In final and diagnostic runs a declared range value is an explicit
empty argument, meaning no range.

Resource allocation bounds nested workers. A shard receives
`min(workers, observed CPUs, affordable by worker_memory_mb)` workers through
`{signetum.validation_workers}`; the host operator's
`SIGNETUM_VALIDATION_WORKER_LIMIT` caps every shard on a shared machine. Each
shard's `resource_allocation` records the limit and the one-minute load average,
which never change the verdict: a first failure under load stays failed. A runner
that picks its own parallelism should take the declared cap instead. Settlement confirms an empty inventory
with a fresh snapshot inside its existing deadline. The supervisor settles positively
owned processes and scratch only; leaked or unobservable owned children refuse
success. Test measurements report actual phases/allocation without permanent
count/time gates. Mutable fixtures are independent; reuse only successful
immutable preparation. Required host suites remain complete. Repository pytest waits for cheap static
prerequisites; failed prerequisites block it. A collection error ends that run
without another full precollection pass or a passing qualification.

## Selection and efficient feedback

`ready` is the development loop; `ready --explain` shows its selection without
checks. `test run` delegates explicit targets or
a declared gate to the same supervisor and verdict core, without qualification.
Native arguments apply only to a shard; full exact-source gates reject them and
verify clean source plus input identities before and after execution.

No provider means the full declared member gate. An explicit provider binds
source, exact contribution, targets, tools and explanation; unexplained inputs
fall back, changed tests run whole and final never narrows. Member test
inheritance is per shard, with or without a provider: the paths changed since
the nearest verified ancestor member receipt are resolved by the impact rules and
any provider coverage, and each `inherit = true` member shard none of them affects
reuses that receipt's passing evidence for its exact command and matching input
identities. A rule or coverage affects the shards and gates it names and their
`requires` prerequisites; a modified test file is an ordinary path; an unexplained
path reruns every shard; a path inside a change directory affects none. A shard
without such evidence reruns. Batch admission,
continuation and final never inherit.
Source admission still requires approved packages, intact journal ancestry and
committed journals at ready, admission, continuation and final. Observations never
block. Static checks still run.

A records-only range changes only paths inside change directories and keeps the
contract digest of every change record it changes: journal events, or approval
text that leaves the contract alone. Member evidence of a commit stands for each
descendant reached by a records-only first-parent range. `ready` there runs source
admission and no check and names the earlier receipt; admission, `status` and the
final review accept that receipt for the later tip. A contract change is not
records-only and needs a fresh ready, where inheritance still reuses every shard
the rest of the change leaves unaffected.
Weighted scheduling and CI partitions are optional diagnostics; complete partition
aggregation checks exact membership/source and creates no lifecycle authority.

Admission and continuation select over the commits added since the batch's last
passing gate, starting at its recorded base, not the cumulative batch. A
records-only increment runs source admission and no batch gate check. Otherwise they run
only the declared batch gate, resolved with any provider targets; it may run no
integration checks. Final stays complete, so cross-member failures surface there
rather than at admission. Only a passing batch gate advances that verified tip;
a refused or failed increment remains unverified. One admission of
several members is one increment. A batch shard declaring
`{signetum.admission_base}` receives its start commit, so a project selector can
use the same range; elsewhere it is an explicit empty argument. A provider
selects a staged conflict resolution from a temporary detached checkout of its merge.

## Seven lifecycle operations

| Operation | Responsibility |
| --- | --- |
| `workspace-open branch base` | Record an immutable exact base and role before preparation; retries cannot change them. A base naming another open member's branch records that parent and its tip. On a base whose manifest this engine cannot load, it opens with preparation `unavailable` and the cause, for the member that migrates it. |
| `ready [--explain]` | In a batch worktree, validate the exact batch tip as described under group validation below. In a member, qualify approved implemented changes by checking a temporary detached checkout of the clean exact member commit. Selection and inheritance are resolved first; the checkout is prepared only when a shard will execute, and the result's `preparation` says which. Ignored files absent from that commit are absent from the check. The editing worktree stays. The result names each carried approval. This is the development loop; `--explain` only shows the selection. |
| `batch-open --actor owner --source approval [--name slug] --member path ... --message-file path ...` | Capture owner authorization and fresh delivery base, then admit only named approved members, with or without their own ready. One message file is required for each member, in the same order. Only batch synchronization later advances that base. |
| `batch-admit --batch path --member path ... --message-file path ...` | Merge captured qualified tips, prepare and run the batch gate covering the admitted selection. One message file is required for each member. |
| `batch-continue --batch path [--message-file path]` | Check resolved conflict state and its selection before completing its merge, then admit the members a conflicted admission left pending. The message was frozen when the operation started; a supplied file must match it. A failed gate leaves the merge continuable and the batch base unadvanced; admission refuses while the batch tip is a synchronization whose merged base the record has not reached. |
| `final [--deliver --target path --actor owner --source authorization --message-file path]` | Reconcile and validate a frozen batch; emit source-bound receipt, review and versioned publication binding. Explicit delivery options publish through the same delivery owner only after success and require the publication message file. |
| `batch-deliver source target expected-base expected-tip --message-file path` | Verify the lightweight publication binding and publish the exact candidate. `source` and `target` are existing worktree directories; the base and tip are full commits. Confirm remote identity, advance the target and finish with workspace cleanup. |

Scope comes from actual committed paths and immutable registrations, never a
trailer inventing ownership. A member also owns each change package whose
`change.toml` its own first-parent non-merge commits wrote and its base lacks, so
a `workspace-sync --batch` that brings back the same record keeps it the member's.
When an admission stops at a conflict, the members named after it are recorded
under `signetum/pending-admissions`; the conflict result and `status` list them
and `batch-continue` admits them in order after committing the resolution. Qualification requires current approved contracts
and implementation for each carried package. Every own implementation commit
must have matching approval in its parent. Each package approved at the tip must
have covered implementation, including an exact accepted decision application
for authority-only work. Contract revisions after authorization are recorded only; final lists their
commits and changed fields per change, without requiring re-approval. Approval bundled with code remains
invalid even if later code follows it; history is never rewritten. Competing retired formats supply
no fallback. Previously delivered intent remains protected; new intent needs its
own change. Ordinary execution refinements cannot reduce approved outcomes.

Named admission binds exact member receipt bytes when the member's ready evidence
exists, input identities and provenance. Ready is optional: an approved, committed
and clean member whose own commits pass the commit check is admitted without it,
and its admission record names no receipt. Final review and publication skip the
missing receipt; the batch validation covers that member's source.
A member need not contain the batch base: its delivered base, the merge base of its
tip and the batch base, may be an earlier delivery tip on which its ready passed, so
it needs no synchronization or new ready. The admission record keeps the batch base
as its attested base and the delivered base as its operation base; a new record
requires the operation base to be an ancestor of the attested base and that an
ancestor of the batch tip it merges into. Patch identity and decision clause
comparison start at the delivered base. A conflict uses `batch-continue`, the
batch gate judges the merged increment and final checks the integrated batch. A
member sharing no history with the batch base is refused. The identity of the engine that ran `ready` is not a member input: an engine or
manifest-schema change admitted from a sibling does not strand a ready member,
whose tree, configuration, lockfiles and declared tools must still match exactly,
and the batch gate then checks the merged result with the admitting engine. Run
admission with the batch's engine, from the batch workspace when the repository
runs its own engine. An engine that cannot read a newer manifest names that path.
A delivered manifest older than the engine is migrated in a member: workspace-open
opens on it without preparing, and status, batch opening, admission and
synchronization read only its identity, repository and delivery tables, the batch gate loads the merged manifest, and a member that
keeps the old manifest is refused when its own manifest is loaded.
Real merge bodies carry the caller message. Titles remain readable and ordinary
merge hooks stay enabled. Batch names derive from member tasks or an explicit
`--name`; immutable registrations still own identity. Publication stores the
caller message. `commit-tree` publication and a fast-forward batch
synchronization run the project `commit-msg` hook and fail closed when it
rejects or rewrites the frozen bytes. Opening an empty integration workspace
creates no provenance-only commit.
World evidence cannot replace tree evidence. Preparation or batch-gate failure retains
integration state for ordinary repair; merge conflict uses `batch-continue`.
Member synchronization stores the operation before merging a verified source,
keeps the original base and distinguishes imported work from owned repairs. The
commit message is the caller file, frozen before any Git effect. A conflicted
member sync is committed with `git commit --no-edit` so that recorded message
stays intact. A different message fails closed. Retry binds the commit that
already matches the pending operation and does not create another merge. A
completed proof for the same source that is not on the branch fast-forwards only
while HEAD is still that proof's first parent; any other tip fails closed. A merge
without an operation record stays unverified. Records stay local to the
repository: each is validated completely when written, reads parse the stored
records, and a record is checked against its commit, parents and tree where it is
used. History before the first structured operation stays readable through the
old engine's exact merge text; once an operation is an ancestor, a later commit
cannot fall back to message proof, and a copied trailer is never proof.

A stacked member's workspace record names its parent member branch, and its base
is that parent's tip; the record is the only source of the chain. Its contribution,
selection and ratchet run from that base, excluding paths a verified parent sync
brought. Without `--batch`, `maintenance workspace-sync --message-file` in a stacked member takes
its parent while the parent branch exists and is not in the fetched delivery
branch, otherwise the delivery branch; a parent sync requires the new parent tip to
descend from the one held. The held parent tip is the newest, by ancestry, of the
base, each verified parent sync source and the parent's latest admitted tip in each
verified `workspace-sync --batch` source, so a batch that already admitted the
parent advances it without another parent sync. Ready and admission refuse while
the open parent branch has moved past the held parent tip. Admission refuses a stacked member unless its
parent's latest admission in the batch, earlier in the same invocation or before,
is exactly that held tip or the tip is in the batch base. The final review's
`member_chain` names each member's own changes and, from its record, its parent.
The status next action names the needed sync or the admission order.

Batch synchronization is `maintenance workspace-sync` run in an open batch,
with `--message-file`. It merges the fresh delivery tip when that tip descends
from the recorded batch base, stores that operation, then advances the recorded
base to that tip. This is the only change to a recorded base. Admitted members
stay admitted: provenance accepts each admission bound to the base in effect when
it merged and each synchronization that advances it along delivered history,
ending at the recorded base. Decision text stays in the approved change; the
operation record maps the admission to the plans it carried. The batch gate then
runs over the commits the merge added. A conflict stays open for
`batch-continue`, which advances the base after committing the recorded message.
`--batch` from a batch, rewritten delivery history, an open merge or a dirty
batch refuse without change.

Admission and batch synchronization compare the decision clause identities that
change records write in their contract decisions since the relevant base. Two
different changes writing one identity refuse before merging, naming the clause,
both changes and their owning workspaces; renumbering stays with those changes.
A member's claims come only from change records in its own contribution, not from
delivered records a verified synchronization brought into it.

## Merge queue

`queue` composes the lifecycle and maintenance operations into the recommended
round-by-round cadence; the lifecycle still has seven operations. It runs each
operation as its own process with the engine that operation would use: an
installed Skill runs its own engine, and a self-hosting repository runs the engine
of the workspace the operation acts in. Receipts, operation records, publication
bindings, batch locks and authorization stay with those operations. The queue
acts only under the `--actor` and `--source` it is given and renders every commit
message it causes from the caller's `--message-template`.

A pass discovers clean, undelivered member workspaces that hold passing ready
evidence on their current tip, whatever earlier delivery tip they are based on, and
are not admitted, pending or initially named in another open batch. With none, or
while another process holds a batch lock, it waits. A resumed batch with admitted
members first merges a delivery that passed its base. Otherwise it opens a batch through `batch-open` with the first in
branch order, a stacked member after its parent, admits each other one through
`batch-admit`, and skips a member whose admission conflicts or is refused,
withdrawing a conflicting merge and naming the resolutions. It synchronizes a batch whose base the delivery
branch has passed, then runs `final --deliver`; while final runs it gathers members
that pass ready into a next batch on the same base. A passing final whose
publication fails is retried through `batch-deliver` with bounded doubling delays.
The queue finishes cleanup from the target after the batch process exits.
Remaining members keep their tips and ready evidence. The queue never runs ready.
A tip whose gate or final failed is not qualified again.

`signetum/queue/lock` admits one queue per repository. `signetum/queue/state.json`
names the queue's batch, written before `batch-open`, the next batch, members
skipped at their tip and the frozen publication message. A restarted queue resumes
that batch: it withdraws a pending admission an interruption left, reuses a passing
final for publication, and completes cleanup after a delivery
it already published.

`maintenance admission-withdraw --batch <batch> --tip <member-tip>` withdraws a
pending admission of that exact tip that produced no commit. Before any Git effect
it writes the pending operation's summary under
`signetum/retired/<batch>/withdrawn-operation-<id>.json`; it then aborts the open
merge, removes the pending operation and clears the batch's pending admissions,
leaving the batch clean at its earlier tip. It refuses another tip, a committed
admission and any other open merge.

## Final review and publication

Final rejects Proposed decisions added or modified within the declared decision
directory against its registered base; unchanged historical proposals remain
read-only context. Final reconciles selected source journals and affected standing answers. Uncommitted source journal suffixes refuse. Pending observations and optional
resolution evidence do not block qualification. A deferral carries its
reason and an optional follow-up change, judged only when written; the review lists
every pending observation and deferred item in its top-level `unfinished_work`. Historical statements retain original proof without another
active workflow. Exact retirements preserve earlier answers. Final does not
append its own success to source.

A defect that appears only when members combine may be fixed directly in the
batch under its immutable authorization. `batch-open` requires `--actor` and
`--source` citing the owner's authorization and records them with a timestamp
and the initial members in its schema-2 workspace record. It creates no draft.
Final lists each implementation commit under `combination_repairs`, with its
subject, diffstat and authorization. No separate change or journal entry is
required; the batch may still record findings in integrated member journals.
Member-owned defects are fixed in the member and admitted again; conflict
resolution stays with `batch-continue`. Status names both repair paths.

Schema-1 batches retain batch-owned change authority. Each implementation commit
is attributed using the approved contract in its parent, without requiring the contract to match the later scope. Authorization is recorded
once; final review derives contract revisions since approval from source history.
That history starts at the first `change.toml` that parses as an approved record.
An earlier `change.toml` that does not parse is not authority and does not qualify
implementation. Final keeps each such draft on that change as `invalid_drafts`,
with its commit and the source parse cause. `approval_commit` is that first parsed
approval. Final reports invalid postapproval revisions that a later valid record
replaces as `superseded_invalid`, with their commits and parse causes.
`contract_revisions` compares consecutive valid records across those revisions.
An invalid current record refuses with its path and cause. Current parsing does
not alias `approval.date` to `recorded_at` or drop the extra field. The review
includes the authority and contract digests at the parent, including superseded
contracts. Old excluded drafts remain unused unless approved and committed as
legacy authority. Records-only commits are attributed to the records they touch.

`workspace-open`, `batch-open` and every successful preparation install or
verify the commit check. The machine-local shim at
`$(git rev-parse --git-common-dir)/signetum/hooks/reference-transaction` calls the
installed Skill launcher for Skill engines, so cache replacement during update
does not strand a hook on a removed interpreter. An engine inside a worktree of
the repository, whichever worktree it prepares, is never written as an absolute
path: the shim runs the engine at the same relative path in the worktree Git
runs the hook in, then in the main checkout, which covers a worktree still being
created. An engine outside the repository is called at its absolute path. With
no engine the update is refused and names `maintenance worktree-prepare`.
`maintenance commit-check` reads the reference transaction on stdin.
The effective hooks directory honours `core.hooksPath`; Signetum preserves a
foreign hook and never writes into tracked source. A project-owned
`reference-transaction` chains the shim with this committable contract:

```sh
input=$(cat)
shim="$(git rev-parse --git-common-dir)/signetum/hooks/reference-transaction"
if [ -x "$shim" ]; then printf '%s\n' "$input" | "$shim" "$@" || exit $?; fi
```

Installation probes a temporary `refs/signetum/probe/` ref through Git; the shim
touches the probe before filtering branch refs, and the ref is deleted.
Status reports `active` or `inactive`, its cause and the chaining snippet;
it re-probes when the effective hook path, hook file or shim changes. The shim
carries the version that wrote it and a digest of its content. Installation holds
a lock and replaces the shim unless a newer version wrote it; an older engine
leaves that one unchanged and says so on stderr and in status. Status reads the
shim itself on every call: a missing or damaged one makes the check inactive, and
one without a version, written by a release up to 0.12.1, counts as older.
Those releases still replace any shim; the gates below do not depend on it. An inactive
check warns and does not refuse workspace opening. Git older than 2.28 cannot
run this hook. The check records passing single-parent commits locally by object
ID, including amendments. Ready and final run the same check on every
single-parent commit beyond the registered base, from committed objects and the
registration of the workspace that made the commit: the current one, or a
registered, admitted or retired one it integrated. A record is never proof; it
only separates commits the hook judged from those listed as `judged_commits`,
which are recorded when they pass. Git replace references are ignored. A
violation refuses. A registration is local and can be pruned or absent in another
clone, so a commit of no known workspace is judged by its content: the same rules
from the gate's base, without comparing its approval with a registered base. It is
listed as `commits_without_workspace`. The gates exempt history at
the registered base and registered tips captured when tracking first activates. Merge provenance remains separately
checked. Before member sync,
batch sync, admission or publication changes Git, Signetum stores one pending
operation: frozen message, parents and, when already known, the tree. One branch
has one pending operation. During the
reference transaction, a candidate merge whose parents and pending MERGE_HEAD
match that operation must carry exactly that message. A different message
refuses before the branch moves, naming `git commit --no-edit` and, for a batch,
`batch-continue`. After a manual `--no-edit` commit, `batch-continue` accepts only the exact
recorded merge at HEAD, validates it and completes base advancement and pending
admissions; it also commits a staged resolution with the frozen message.

Decision numbering uses the same store. `maintenance record-decision-mapping`
binds the human commit, its parent, its tree and the approved base. Old
`Signetum-Decision-*` lines are read only for history before the first structured operation.
A copied modern message cannot create a mapping or change a baseline. The
numbering check still requires the committed rename.

Batch-open captures `engine = {version, implementation, source}` in its schema-2
workspace record. Updated installed Skill engines can continue installed Skill
batches. A self-hosted batch runs its repository engine from the batch worktree,
including initial admission. Foreign checkout engines cannot open or operate a
batch. Batch lifecycle results report the executing engine. Delivery requires a final or
batch ready credential from the current runtime identity.
Legacy records without an engine and member records remain unpinned. A void
validation names each changed input and its before/after identities.

Abandonment retires pending operations and leaves completed operations available
for immutable history. Admission reads the member's recorded synchronizations
to identify its contribution. Final reads the batch's first-parent admission
chain. Exact ready evidence remains usable when the member's checked
inputs are unchanged across engine versions.

The commit check also refuses added or modified Proposed decisions using final's
predicate on the commit and its parent, and rewritten delivered commitments
using `changed_commitments`. The registered workspace base identifies delivered
packages. For a package introduced in the workspace, a new single-parent commit
must leave a valid record once the parent or an earlier revision holds a valid
approval. These predicates also apply to records-only commits. Invalid drafts
remain committable before approval.


Final's review binds approvals, source journals, admitted receipts, batch commit
attribution, recovered defects and remaining work. Immutable object and ancestor
queries are reused only within that qualification's review lifetime. Final checks
the committed source and local evidence and authority fingerprints before and
after validation, then emits publication binding version 1. A receipt without
that versioned binding requires a new final. Delivery checks its exact commit,
base, target policy, review and evidence digests, and mutable local fingerprints;
it never reconstructs the semantic review or runs checks. Legacy discovery bytes
are fingerprinted without parsing their entries. Changes require fresh final.
The agent shows outcomes, scope, decision changes, test modifications and evidence
before requesting missing delivery authorization. Existing explicit authorization
remains valid within its agreed scope. `final --deliver` requires a target,
actor and authorization source and records that authority in the final binding.
Human
acceptance is a separate state. Final never allocates decision numbers or rewrites authority paths; stable
accepted filenames remain stable.

### Group validation and delivery levels

`ready` in a batch worktree validates the exact committed batch tip under the
batch lock. It applies final's source admission, proposal, numbering, delivered
commitment and commit checks and generates final's delivery review, then executes
the member gate selected by the impact of every path the batch changes since its
recorded base, with world shards deferred and no test inheritance. It writes a
`batch-ready-lifecycle-*.json` credential carrying that review and publication
binding version 1. The credential's evidence identity binds the commit, base,
configuration, lockfiles, toolchain and selection; it covers no later tip, so any
admission, repair or synchronization needs a new batch ready or final.

`[[delivery.targets]]` in `signetum.toml` maps a delivery branch to `requires =
"ready"` or `"final"`; a branch without an entry requires final. Delivery reads the
level from the committed configuration at the expected base and at the delivered
tip and applies the stricter, so a lowering only governs deliveries after its own.
No option lowers it. Delivery then takes the newest valid credential of an accepted
kind for the exact tip and base produced by the current engine and verifies its
publication binding exactly as for final; a final credential satisfies a `ready`
target. `status` in a batch reports the admitted members with `own_ready`, the
members admitted without their own ready, whether a batch ready credential is
current for the tip and the target's required level. The merge queue still admits
only members with ready evidence and delivers through `final --deliver`.

A historical records-only batch with no admitted members may still complete its
review, but has no publication provenance. Final reports publication unavailable
and emits no publication binding; admission is required before it can publish.

Publication recovery inspects exact local/remote holdings and resumes that same
operation. Never force-push, reset or substitute a direct merge. Structured result
statuses distinguish passed, invalid, failed, infrastructure error and conflict,
with retained diagnostics and the applicable recovery action.

Each push uses a temporary hook directory preserving all configured hooks. Its
pre-push guard requires the negotiated target old OID to equal the expected base
and the new OID to equal the delivery commit, then forwards the original hook's
arguments and input unchanged. Git receive-pack atomically compares that old OID.
No persistent hook or configuration is changed and no forced push is used.

## Workspaces and local maintenance

New linked trees live under the primary worktree's ignored `.worktrees`, with
explicit per-invocation paths independent of global defaults. Injective escaping
avoids percent signs that break ELF linkers. Refuse symlink escapes and occupied
paths before preparation; registrations identify branches, not machine paths.

Existing maintenance owns preparation, authorized synchronization, cleanup and
abandonment. `maintenance cleanup --prepared [--keep N]` removes prepared
environments that fail verification and the least recently used beyond `N`
(default 2); an environment whose lock a running preparation or check holds stays. An operation naming a workspace path, `workspace-abandon` and
`cleanup --worktree`, acts on that workspace's repository through its primary
checkout, whatever the caller's directory. A prepare shard may rebuild ignored or derived state; preparation
continues when it exits zero with the tracked source and index unchanged. A
failing prepare shard is refused with its name, full declared command and the
adapter's own `expected` when its last JSON output line carries one. In a
temporary checkout that ready or selection removes, the refusal names the
committed source instead of the removed path. Ready proves inheritance before
preparing, with tool identities observed in the unprepared checkout; when every
shard the member gate would run inherits it prepares nothing, and when an
identity cannot be observed or differs there it prepares and resolves again. A
temporary batch selection checkout is prepared only for a selection provider. Status reports content proof against the
last fetched delivery branch. An ancestor is delivered in Git history. A
workspace is contained when every non-merge commit outside that branch is
patch-equivalent to one inside it and no merge outside it adds content of its
own, or when each path it changed since the merge base has the same content
there. Cleanup requires the workspace's own delivery proof. It protects the
delivery checkout, user-selected and active checkouts, held batches, fresh
bases, dirty or staged state, open operations and advanced tips. Explicit
discard never removes a changed index and needs an explicit selector.
`workspace-abandon` removes work without delivery proof, including
a checkout created outside Signetum, and
`branch-abandon` a local branch without a checkout, each with the owner's actor,
confirmation source and reason bound to the exact confirmed tip; branch deletion
compares that tip atomically. An Agent may run either itself, citing in `--source`
where the owner confirmed that tip, such as the conversation; it never infers one. `leftovers` lists, read-only, unregistered checkouts
and uncontained branches without a checkout with their removal commands. It reads
Git's worktree listing, so it also lists every linked worktree in detached HEAD
state as `detached_checkout`, and the temporary checkouts of ready and batch
selection as `operation_checkout`. Each checkout row states whether a branch, tag
or remote-tracking ref other than its own branch reaches its HEAD, with a warning
when none does, and whether the tree is clean with
`--ignore-submodules=none` and no populated submodule holds commits on its HEAD,
branches or stash that its recorded commit, remote-tracking refs and tags do not
reach. `workspace-abandon` removes a detached checkout under the same confirmed
exact HEAD without a delivered or contained proof, since it deletes no branch. It
refuses the primary, locked, active-runtime and operation-in-progress checkouts,
uncommitted work without `--discard`, staged work in the checkout or a submodule
and unkept submodule commits; only after those checks does it run
`git worktree remove`, forcing only for submodules or a confirmed discard. Each removal retires the registration and writes a
retirement record with tip, outcome and proof under `signetum/retired`; a
detached checkout's record, under `signetum/retired/.detached`, keeps its path,
HEAD and reachability. Cleanup protects checkouts containing a visible process
working directory. Status reads the last fetched delivery branch; cleanup fetches
again before it removes anything.

Status also derives `stalled_workspaces` offline from Git and the workspace
records (`stalled_workspaces`): a registered member holding uncommitted changes
while neither its tip commit nor its opening is older than `--stalled-after`
minutes (default 30), and a member whose tip is still its base `--idle-after`
minutes (default 60) after opening. The report is advisory, stores nothing and
never blocks; batches and the delivery branch are not listed. `leftovers` stays
the view of checkouts created outside Signetum.

The completed publication proof and the advanced local target precede the
foreground `--all-delivered` sweep. Delivery reports the maintenance result
under `cleanup`, including confirmed removals, retained work and any failure
cause. An interrupted sweep can be repeated independently.

Cleanup reads Git's porcelain inventory and checks each checkout independently.
It requires a completed publication on the fetched delivery branch, with the
exact batch branch and tip or a completed admission of the exact member branch
and tip on that batch's first-parent history. Older publications can identify
the batch through its admissions. Git verifies the recorded commits, trees,
parents and messages. Synchronization, patch equivalence and ancestry alone
leave the checkout in place. The same proof applies to loose `change/*` and
`batch/*` branches. Git can refuse non-forced branch deletion.

Git status requests all untracked files. A temporary index checks entries
marked assume-unchanged or skip-worktree without editing the user's index.
The sweep respects `git worktree lock` and reports missing paths with
`git worktree prune --dry-run`. Local failures retain their own diagnostics.

The delivered checkout's manifest declares reproducible ignored paths in
`repository.reproducible`. Git matches this list separately from ordinary
ignores. Preparation records no file inventory. Cleanup skips declared
directories during file preservation and uses Git's directory inventory to
detect nested repositories. Outside those directories and tagged caches, the
walk checks for sockets and pipes that Git omits at the root and beside
tracked files. A nested repository with its own work blocks removal. Tagged
caches and source-backed Python bytecode may expire too.
Other ignored files move by relative path to `signetum/saved` under the Git
common directory. Results and retirement records report the paths and
regular file sizes. Storage has no automatic expiry. A failed move keeps the
checkout. A newer delivered tip can supersede an incomplete intent while
preserving earlier saved locations. A Git lock file is reported for manual
inspection.

One sweep holds a repository lock. Its local intent precedes the first move.
An atomic rename releases the checkout path. The sweep checks the isolated
checkout for newly ignored data and moves it before Git removes
the registration, then the sweep disposes of the private staging tree and
deletes the branch. A retry can finish any of these steps and retire the
workspace even after its branch disappears. The queue records its delivery
before requesting the same maintenance operation from the target.

## Hosted checks and releases

CI and release share one reusable workflow and run the declared complete gate
against clean exact source without private workspace/approval/receipt setup.
Linux Python 3.12/3.13 and macOS Python 3.13 must all pass. Require every expected
coverage fragment from the current source/run before enforcing 90% project
coverage; a local or selected fragment is not that verdict. Only the final gate's
`engine:coverage` shard measures coverage; member and batch gates run the same
tests in `engine:pytest` without it.
Installed Skill source aliases resolve measured launcher and
installation paths to their maintained repository files before reporting; these
measurements remain in the coverage denominator. Retain failed output
for seven days with a bounded terminal preview.

Require passing hosted checks for the exact candidate before delivery. Tags,
package publication and external publishing settings require their own authority.
See [releasing](../maintainers/releasing.md) for that procedure.
