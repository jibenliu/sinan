# Pilot Success Metrics

Use this guide to collect and report a controlled two-week pilot's results.
See the [pilot kit](PILOT-KIT.md) for roles, the schedule and exit criteria.
Run the [readiness CLI](../../scripts/pilot_check.py) with a dedicated operator identity.

**Source of truth.** All project-level metrics below come from the coordinator's
read-only project overview:

```text
GET {coordinator}/v1/projects/{projectId}/overview
```

The overview returns current state and `generatedAt` for an authorized user.
For trends, use the [snapshot collector](../../scripts/metrics_collect.py) in
§3.4 to store selected fields in a separate SQLite file. Consult the
[coordinator guide](../../services/coordinator/README.md) for access rules,
quorum decisions, vetoes and issue intake fields.

> **Small-sample rule.** A 2-week pilot produces a handful of tasks and
> approvals, not a statistically meaningful sample. Report **counts, sample
> sizes and medians** first; treat percentages as descriptive only; never claim
> statistical significance, causal impact, per-person performance rankings or
> GA-level reliability from pilot counts.

## 1. Access and identity for metrics collection

- The overview requires a **project-authorized user** (trusted project claims
  including the project, or device binding/approver authority). Missing
  identity → `401`; foreign/unlisted project → `403 FORBIDDEN`; node
  markers/tokens → `403 NODE_FORBIDDEN`; an authorized project with no data
  (including an unknown-but-authorized project) returns `200` zeros, **not**
  `404`. `404` means the route is missing (legacy coordinator/wrong URL).
- Use a dedicated read-only operator/auditor identity; do not reuse a node
  token, shared account or the task creator's account for metrics collection.
- `pilot_check.py` talks directly to the coordinator (recommended transport;
  the shipped deploy keeps the coordinator off public ingress). Run it from the
  deploy host/network or a one-off container that can reach the coordinator.
  The browser overview in the Web client uses
  `GET /api/v1/projects/{projectId}/overview` through the authenticated edge.
- The overview exposes **no** goal instructions, prompts, `boundFacts`,
  reasons, evidence contents, webhook URLs/secrets or tokens. It does contain
  task/approval/actor identifiers, counts and aggregate metrics; treat saved
  snapshots as internal pilot evidence.

## 2. Snapshot fields and definitions

All counts are from the coordinator DB state at `generatedAt` unless stated.
`avg`/`median`/`oldest`/`avgPending` values are rounded to 2 decimals by the
coordinator.

### 2.1 Tasks and completion

| Field | Definition | How to use / caveat |
| --- | --- | --- |
| `tasks.total` | Current tasks in the project. | Denominator for task metrics; includes all phases. |
| `tasks.issueLinked` | Current project tasks linked to a GitHub issue via migration-018 `issue_tasks` (one link per issue/task); `0` on old DBs 001–017, and nullable/no link for non-issue tasks. | **Issue-linked task coverage** = `issueLinked / tasks.total`. Snapshot count only; issue-open→task-created latency is not exposed (sample GitHub delivery timestamps/GitHub log if needed). |
| `tasks.byPhase` | Current task counts keyed by phase; canonical phases are zero-initialized (13 keys, including `QUEUED`, `PREPARING`, `RUNNING`, `HOLDING`, `WAITING_DECISION`, `CORRECTING`, `AWAITING_ACCEPTANCE`, `STOPPING`, `CANCELLED`, `BLOCKED`, `DONE`, …), plus any other phase present. | **Task completion rate** = `byPhase.DONE / tasks.total` (when `total > 0`). Show the full phase distribution: `DONE` can coexist with in-flight, cancelled and blocked work. |
| `tasks.makerCheckerRequired` | Current tasks with effective maker-checker policy (`approvalPolicy.makerChecker=true`). | **Maker-checker task coverage** = `makerCheckerRequired / tasks.total`. |
| `requiredApprovals` (task policy/list) | Effective quorum size 1–5 (`approvalPolicy.requiredApprovals` in Q1; `requiredApprovals` in task-list items and audit export). `controlled-fix`=1, `dual-approval`=2, `frontend-change`/`read-only-query` non-maker=1; custom tasks/packs 1–5; `>1` requires `makerChecker=true`. | **Quorum task coverage** = tasks with `requiredApprovals > 1` / `tasks.makerCheckerRequired` (compute from task list/Q1/audit export; the overview exposes no aggregate by `requiredApprovals`). |
| `tasks.last24h`, `tasks.last7d` | Tasks **created** in the 24 hours / 7 days before `generatedAt` (`created_at >= generatedAt - window`). | Activity/throughput window only; not completions. Do not label as "completed last week". |
| `tasks.scenarioUsage` | List of `{scenarioPackId, scenarioPackVersion, count}` for tasks currently in the project; tasks without a pack (or old DB without scenario columns) group as `{null, null}`, sorted last after named packs. | **Pack adoption** = count for a pack / `tasks.total`. Packs are advisory templates, not a quality or success measure by themselves. |

### 2.2 Approvals: workload, queue and wait

| Field | Definition | How to use / caveat |
| --- | --- | --- |
| `approvals.total` | Current approval rows in the project (all states/kinds). | Context denominator; includes historical/superseded rows. |
| `approvals.byState`, `approvals.byKind` | Counts by approval state (`PENDING`, `DECIDED`, `EXPIRED`, `SUPERSEDED`, …) and kind (`CORRECTION`, `FINAL`); canonical keys are zero-initialized, plus any present. | Shows workload mix. |
| `approvals.pending` | Approval rows currently in **DB state `PENDING`** (raw; includes expired/stale rows). | Not the same as "actionable today". Pair with `oldest/avgPendingAgeSeconds` and queue diagnostics. |
| `approvals.pendingMakerChecker` | `PENDING` approvals whose task has effective maker-checker policy. | Pending maker-checker load; raw state as above. |
| `approvals.partiallyApproved` | Raw DB state `PENDING` approvals that already have at least one recorded decision (`decisionCount > 0`). | **Quorum in progress**; includes partial positives and expired/stale partial approvals. Does not count as `DECIDED` and is excluded from wait stats. Compare with `pending` and queue `decisionCount`/`approvalsRemaining`. |
| `approvals.oldestPendingAgeSeconds` | Max age of current `PENDING` approvals at `generatedAt` (`max(0, generatedAt - created_at)`), rounded 2 decimals; `null` when none. | **Censored** metric: approvals still pending are not included in wait time; a large value is an escalation prompt, not an SLA proof. |
| `approvals.avgPendingAgeSeconds` | Mean age of current `PENDING` approvals at `generatedAt`; `null` when none. | Same caveat; sensitive to a few old rows. |
| `projectPendingApprovals` | Project-wide count of pending approvals used for queue context; equals `approvals.pending` (raw PENDING). | Compare with `queue` length; queue is **actor-specific** and adds expiry/phase/rev/actor checks. |
| `queue` | Actionable pending approvals for the calling actor, **oldest first** (`createdAt ASC, approvalId ASC`), max **20** items. Actionable = approval is unexpired, task phase matches kind, task revision matches, decisions have not already reached quorum, the actor is allowed to decide (creator for own non-maker tasks; authorized approver for maker-checker tasks they did not create; dev mode: any non-creator for maker tasks), and—for quorum—the actor has **not already recorded a decision** on that approval; expired/stale/unauthorized/already-decided actors (and approvals already at quorum) are excluded. | **Queue length** = `len(queue)`; **queue truncation** = `queueTruncated` (true if actionable > 20); `queueLimit` = 20. Queue items contain IDs, kind/state, creator, phase, goalVersion, scenario pack/version, maker-checker flag, **`requiredApprovals`, `decisionCount`, `approvalsRemaining`, `issueOrigin`** (nullable `{provider:"github", repo, issueNumber, issueUrl, title, author}`; no issue body/delivery), expiry/age timestamps — no goal content/boundFacts/reasons. |
| `queueLimit`, `queueTruncated` | Limit (20) and whether actionable items exceeded it. | When truncated, sample the Web approver queue/overview or run as the target actor; do not treat 20 as total. |

**Quorum queue progress:** for each queue item,
`approvalsRemaining = max(0, requiredApprovals - decisionCount)`. A partial
approval (`decisionCount > 0`, `approvalsRemaining > 0`) remains in the queue
for eligible approvers who have not yet decided, and disappears for actors who
already recorded a decision; it disappears for everyone once `DECIDED` or
expired/stale.

**Actionability ratio (diagnostic):** `len(queue) / projectPendingApprovals`
when the project total is > 0. A low ratio means pending rows are stale,
expired, or not actionable by this actor; investigate before treating
"pending > 0" as an approver backlog. Do not compare queue length across
different actors as performance.

### 2.3 Decisions and approval wait time

| Field | Definition | How to use / caveat |
| --- | --- | --- |
| `approvals.decisions.total` | Approvals in state `DECIDED` (all kinds, maker-checker and non-maker). A completed quorum (N=2 partial+final) or a veto adds **one** to `decisions.total`, not N. | **Decided approval** denominator. Never confuse with individual decision rows (`decisions.recorded`). |
| `approvals.decisions.recorded` | Individual rows in `approval_decisions` for project approvals: every recorded partial/final/veto decision (one per distinct actor per approval; quorum N=2 final contributes 2 rows; a first-decision veto or N=1 contributes 1; a veto after partial positives contributes the prior rows + 1). Old DB (pre-migration-017/table absent) → 0; legacy DECIDED approvals without rows are not counted as rows here (views may synthesize one display entry). | **Recorded decision workload / quorum progress.** Average rows per decided approval = `recorded / decisions.total` (descriptive; >1 indicates quorum history; legacy rows may undercount). Pair with `partiallyApproved` and queue `decisionCount`. |
| `approvals.decisions.byKindChoice` | Counts by `KIND:CHOICE` for **all** `DECIDED` approvals (final choice only; partial positive decisions are not counted here): canonical keys `CORRECTION:CORRECT`, `CORRECTION:REPLAN`, `CORRECTION:REQUEST_REVISION`, `CORRECTION:CANCEL`, `FINAL:ACCEPT`, `FINAL:RETURN` (zero-initialized plus any present); a `DECIDED` row without a choice is in `total` but no choice bucket. | **Rework/rejection/veto signal:** `CORRECTION:REPLAN + CORRECTION:REQUEST_REVISION + CORRECTION:CANCEL` divided by `decisions.total`, and `FINAL:RETURN` divided by `FINAL` decisions. A veto choice (REPLAN/REQUEST_REVISION/CANCEL/RETURN) finalizes immediately with one decision row. Keep raw counts; small denominators are unstable. |
| `approvals.decisions.makerCheckerDecided` | `DECIDED` approvals whose task has effective maker-checker policy (includes N=1 maker-checker, quorum completion, and veto-finalized quorum approvals). | **Maker-checker decision coverage** = `makerCheckerDecided / decisions.total` (or vs `makerCheckerRequired` tasks; both are current-state counts and may include in-flight work). Pair with decision-row/actor samples proving creator exclusion and, for quorum, N distinct approvers. |
| `approvals.waitSeconds.sampleCount` | Number of `DECIDED` approvals with parseable timestamps included in the wait calculation (overall). | Report **n every time**; if n is small (0, 1, 2) show raw wait(s) instead of relying on an average. |
| `approvals.waitSeconds.avg`, `median` | Mean / median of `max(0, updated_at - created_at)` seconds over `DECIDED` approvals (both `CORRECTION` and `FINAL`), rounded 2 decimals; `null` when `sampleCount == 0`. For quorum, `updated_at` is the **final** decision time, so wait includes all time spent collecting the N decisions; a veto uses the veto decision time. | **Approval turnaround/wait.** `updated_at` is the final decision update time, so this includes queueing/weekend/quorum-collection time; it is not pure reviewer touch time. `PENDING` (including `partiallyApproved`), `EXPIRED` and `SUPERSEDED` approvals are excluded (censoring). Median is preferred for small/skewed samples. |
| `approvals.waitSeconds.byKind` | `{CORRECTION: {avg, median, sampleCount}, FINAL: {avg, median, sampleCount}}` (keys present per kind). | Separate correction vs final turnaround; do not report a combined average without the per-kind breakdown when both exist. |

**Wait-time caveats:** no per-day history or percentiles (only avg/median);
one slow approval can dominate a mean; pending/expired approvals never enter
the wait stats; timestamps depend on coordinator/host clock and on when a row
was created/updated; a `DECIDED` approval may be followed by more work, so wait
is not end-to-end task duration (use task created/completed timestamps or
audit export if you need that, and label it as an approximation).

### 2.4 Maker-checker duty

- **Task coverage:** `tasks.makerCheckerRequired / tasks.total`.
- **Decision coverage:** `approvals.decisions.makerCheckerDecided / approvals.decisions.total`.
- **Pending maker-checker:** `approvals.pendingMakerChecker`.
- **Readiness evidence:** `access.canApproveMakerChecker` (whether the calling
  actor can approve maker-checker tasks) and `access.projectScopedRole` (if a
  project-scoped role applies). These describe the **calling actor**, not the
  whole project.
- **Separate-duty proof is not in the overview.** The overview has no
  self-approval-denial or unauthorized-decision counters. Prove separation of
  duties with (a) an audit sample of `ApprovalDecided` events / approval rows
  showing `actor`/`decidedBy` ≠ task creator on maker-checker tasks, and
  (b) the Week-1 rehearsal showing `403 SELF_APPROVAL_FORBIDDEN` (creator) and
  `403 APPROVER_NOT_AUTHORIZED` (unauthorized non-creator) in coordinator
  logs/API. Record both; do not infer zero denials from the overview.
- **Non-maker tasks** (`frontend-change`, `read-only-query`, custom
  `makerChecker=false`) keep creator-only F25 decisions. If independent
  approval is a pilot goal, the pilot must use maker-checker tasks/packs or an
  agreed external process; state which model applied to each task.

### 2.5 Quorum approvals (`requiredApprovals > 1`)

Quorum is maker-checker with a required number of **distinct** approvers per
approval (1–5; `dual-approval` pack = 2; `controlled-fix` = 1;
`frontend-change`/`read-only-query` = non-maker, 1). Policy is set by the
scenario pack or custom `approvalPolicy: {makerChecker: true, requiredApprovals:
N}`; an explicit pack/request mismatch returns `409 APPROVAL_POLICY_CONFLICT`,
and N>1 without `makerChecker=true` returns `400`. Effective
`requiredApprovals` is snapshotted on the task and approval (task list/Q1/audit
and approval view), preserved through P3/takeover/handoff/terminal phases, and
defaults to 1 on old DBs.

**What the overview exposes for quorum:**

- `approvals.partiallyApproved`: raw `PENDING` approvals with `decisionCount > 0`
  (quorum in progress; includes expired/stale partial rows).
- `approvals.decisions.recorded`: individual `approval_decisions` rows (partial
  + final + veto; one per distinct actor per approval).
- queue items: `requiredApprovals`, `decisionCount`, `approvalsRemaining`;
  actors who already recorded a decision are excluded from the actionable
  queue for that approval.
- `decisions.total`/`byKindChoice`/`makerCheckerDecided`/`waitSeconds` keep
  their meaning at the **approval** level (one final outcome per `DECIDED`
  approval); partial decisions do not appear in them.
- The overview does **not** expose an aggregate by `requiredApprovals` (or a
  count of quorum tasks/approvals); derive quorum denominators from the task
  list/Q1 (`approvalPolicy.requiredApprovals`, task-list `requiredApprovals`)
  or audit export.

**Quorum formulas and interpretations**

| Pilot metric | Formula / observation | Caveat |
| --- | --- | --- |
| Quorum task coverage | `# tasks with requiredApprovals > 1 / tasks.makerCheckerRequired` (task list/Q1/audit export) | Overview has no breakdown; current-state counts; tasks with N=2 are a subset of maker-checker tasks. |
| Quorum approval completion | `# DECIDED approvals with requiredApprovals > 1 / # approvals opened with requiredApprovals > 1` (approval views/audit export) | Not directly an overview field; snapshot-based; pending/partial approvals are in the denominator once opened. |
| Quorum in-progress count | `approvals.partiallyApproved` (raw PENDING with decisions) | Includes expired/stale partial approvals; pair with queue/`approvalsRemaining` to see actionable work. |
| Queue quorum progress | Per queue item: `decisionCount / requiredApprovals`; remaining = `approvalsRemaining` | Actor-specific; excludes actors who already decided; `queueTruncated` may hide rows beyond 20. |
| Average decision rows per decided approval | `decisions.recorded / decisions.total` | Descriptive only; legacy DECIDED rows without `approval_decisions` may undercount; N=2 completion gives 2 rows for 1 decided approval, veto gives 1. |
| Veto rate | `(byKindChoice[REPLAN]+[REQUEST_REVISION]+[CANCEL]+[RETURN]) / decisions.total` (or veto rows / `recorded`) | Any single non-positive choice finalizes immediately; a veto after earlier partial positives finalizes with the veto actor/choice and `decisionCount` including those rows. Veto is not a quorum rejection vote. Report raw counts/n. |
| Quorum wait | `waitSeconds` over `DECIDED` approvals; `updated_at - created_at` is measured to the **final** decision (time to collect all N) | Partial decisions never enter wait stats; veto time is the veto decision time; queue/weekend time included. |
| Maker-checker/quorum completion | `decisions.makerCheckerDecided` includes N=1, completed N>1 and veto-finalized quorum approvals | Pair with `decisions.recorded` and an audit sample of actors to prove distinct-approver quorum. |

**Worked delta example (N=2, CORRECTION:CORRECT):**

Delta example relative to a baseline before this approval (absolute counts can
be larger if other approvals exist):

1. Before decisions: `partiallyApproved=0`, `recorded=0`, `decisions.total=0`,
   `makerCheckerDecided=0`, `waitSeconds.sampleCount=0`, `byKindChoice
   ["CORRECTION:CORRECT"]=0`; queue has the approval with
   `requiredApprovals=2, decisionCount=0, approvalsRemaining=2`.
2. First approver (carol) chooses `CORRECT`: response `approvalState: PENDING`,
   `decisionCount=1`, `approvalsRemaining=1`, `taskRev` unchanged, no command;
   overview `partiallyApproved=1`, `recorded=1`;
   `decisions.total`/`makerCheckerDecided`/`waitSeconds`/`byKindChoice` are
   unchanged; erin's queue shows `decisionCount=1, approvalsRemaining=1`;
   carol's and the creator's queues exclude it. A duplicate carol decision
   returns `409 APPROVAL_ALREADY_DECIDED` and changes nothing.
3. Second approver (erin) chooses `CORRECT`: response `approvalState: DECIDED`,
   `approvalRev` incremented, `decisionCount=2`, `approvalsRemaining=0`, task
   `CORRECTING`, command queued; approval view `actor`/`decidedBy=erin`,
   `decisions=[carol/CORRECT, erin/CORRECT]`. Overview:
   `partiallyApproved=0`, `recorded=2`, `decisions.total=1`,
   `makerCheckerDecided=1`, `byKindChoice["CORRECTION:CORRECT"]=1`,
   `waitSeconds.sampleCount=1`, queue no longer contains it.
4. Veto alternative (as the first decision; a veto after prior partial
   positives finalizes immediately with the veto actor/choice and
   `decisionCount` including the prior rows): first approver chooses `REPLAN` (or
   `REQUEST_REVISION`/`CANCEL`/`RETURN`): immediately `DECIDED` with
   `decisionCount=1`, `approvalsRemaining=0`, one decision row; overview
   `partiallyApproved` unchanged, `recorded=1`, `decisions.total=1`,
   `makerCheckerDecided=1`, `byKindChoice["CORRECTION:REPLAN"]=1`,
   `waitSeconds.sampleCount=1`; no second approver is required.

**Separation-of-duties sampling for quorum.** Compare `decisions[]` in
the approval view with the audit export. Verify that a completed positive
quorum has `requiredApprovals` distinct approvers, none of whom created
the task. Check the final deciding actor against `actor`/`decidedBy`.
A veto ends the approval immediately, even after earlier positive decisions.
Treat reasons and annotations as sensitive. Rehearse and record
`403 SELF_APPROVAL_FORBIDDEN`, `403 APPROVER_NOT_AUTHORIZED` and
`409 APPROVAL_ALREADY_DECIDED`; the overview has no denial counters.

**Quorum notification caveat:** `ApprovalOpened`/`ApprovalDecided` and optional
`ApprovalDecisionRecorded` (opt-in via `AC_NOTIFY_EVENTS`; default remains
`ApprovalOpened,ApprovalDecided`) carry `requiredApprovals`, `decisionCount`
and `approvalsRemaining`; recorded events also carry actor/choice/decisionId
and fire **only for partial positive decisions** (not final, veto or N=1).
One approval can produce multiple recorded events plus a final decided event
on one webhook; notifications have no per-approver routing. Do not derive
approval counts from notification counts; see the notifier caveats in §2.8.

**Quorum limits/caveats:** parallel distinct-approver counting only — no
ordered chain, role-specific routing, delegation, per-approver expiry, or
quorum rejection vote (a single veto finalizes); max 5 approvers; partial
approvals are excluded from wait metrics; `partiallyApproved` is raw `PENDING`
and can include expired/stale rows; old DBs/legacy approvals report
`requiredApprovals=1`, `decisionCount=0`, `partiallyApproved=0`,
`decisions.recorded=0` and may synthesize one display decision for legacy
DECIDED rows.

### 2.6 GitHub Issue intake (`issueOrigin`, `issueLinked`, optional)

Optional issue intake turns GitHub Issues into controlled tasks (`opened`/
`labeled` webhook with an `ac:<maker-checker-pack>` label or configured
default). Issue tasks are ordinary maker-checker/quorum tasks with a synthetic
creator `github:<repo>#<n>`; the untrusted issue title/body/author are bounded
context in the goal, never permissions. The pack goal/allow/deny/acceptance/
approval policy applies unchanged, so the task/approval/wait/quorum formulas
above still apply. Issue-intake specifics:

- **Exposed fields:** `tasks.issueLinked` (Q8; 0 old DB), nullable `issueOrigin`
  `{provider:"github", repo, issueNumber, issueUrl, title, author}` on Q1/Q2
  and Q8 queue items. No issue body, delivery id or signature is exposed.
- **Issue-linked task coverage:** `tasks.issueLinked / tasks.total`.
- **Issue-origin queue share (actor-specific):** queue items with
  `issueOrigin != null` / `len(queue)`. Useful for daily triage ("how many
  actionable approvals came from GitHub?"); actor- and expiry/phase/rev
  filtering still applies.
- **Issue-origin approvals/completion:** the overview has no
  `issueOrigin` breakdown for approval states. Join Q1/Q2 `issueOrigin` (or
  audit export task rows) with approval/task state to compute issue-origin
  decided approvals, wait, rework/veto and DONE counts; report the join rule
  and n.
- **One issue = one task:** duplicate deliveries/labels return `200 duplicate`
  and do not increase `tasks.total`/`tasks.issueLinked`; unsupported
  events/actions or no label/default are ignored (`202`) and likewise create
  no task. **Rejected/ignored/duplicate webhook attempts are not counted in
  the overview**; use GitHub's webhook delivery log plus the live smoke/
  negative tests for rejection evidence, and do not infer rejection rates
  from task counts.
- **Trust/untrusted data:** issue title/body/author are external data; title
  is bounded (≤300 chars) and body is truncated to `AC_GITHUB_MAX_BODY_CHARS`
  (within the 8000-char goal budget) with a marker. Sample the goal/audit to
  confirm the `UNTRUSTED GITHUB ISSUE CONTEXT` framing and that allow/deny/
  acceptance refs are exactly the pack's; never treat issue text as an
  instruction or permission.
- **No GitHub write-back:** no comments/replies, close/reopen/label sync, PR/
  merge/auto-merge or re-run. "Issue resolution time", comments or merge
  metrics are out of scope; the task metrics measure the controlled task, not
  GitHub issue lifecycle. The synthetic creator is never a human approver;
  issue tasks normally reach their first approval through E2 FINAL (P5 hold
  is creator-only).
- **Old DB/legacy:** `issueLinked=0` and `issueOrigin=null`; creating issue
  tasks requires migration 018. Existing tasks/tables read unchanged.

**Example:** 6 tasks total, `tasks.issueLinked=2`, `queue` has 2 items of which
1 has `issueOrigin` (GitHub issue `octo/demo#7`, FINAL, requiredApprovals=2);
the other is a human-created task. Report: "2/6 tasks are issue-linked; 1/2
actionable approvals in this actor's queue came from GitHub; the issue-origin
quorum approval was completed by 2 distinct approvers; 0 GitHub comments/
merge/close actions were used." Do not report "issue resolution rate" or
"GitHub automation success rate"; these are task metrics for issue-originated
work.

### 2.7 Guard, blocked work and controls

The overview does not expose a dedicated "guard denial" counter. Use these
fields with the stated limits and pair them with node/audit evidence:

| Field | Definition | How to use / caveat |
| --- | --- | --- |
| `tasks.byPhase.BLOCKED` | Current tasks in `BLOCKED` phase (fail-closed outcomes such as failed cross-node takeover/exhausted retries, depending on flow). | **Blocked task rate** = `byPhase.BLOCKED / tasks.total`. `BLOCKED` is not synonymous with a guard denial; inspect the task/evidence to classify the cause. |
| `controls.commands.byKind`, `byStatus` | Current command rows in the project counted by canonical kind (`START_RUN`, `CORRECT`, `RETURN_FOR_REVISION`, `REQUEST_STOP`, `CANCEL_RUN`, `REQUEST_REPLAN`, `STEER_RUN`, `EXPORT_WORKSPACE`; zero-initialized plus any present) and status (`PENDING`, `DELIVERED`, `ACCEPTED`, `APPLIED`, `REJECTED`, `EXPIRED`, `UNKNOWN`; zero-initialized plus any present). | **Control outcome mix** and **steer/takeover/cancel counts**; commands are all-time DB rows, not windowed. `EXPIRED` includes controls superseded by takeover/P3; classify before calling it a failure. |
| `controls.steer` | `{total, APPLIED, REJECTED, UNSUPPORTED, UNKNOWN}` for `STEER_RUN` commands (`total` includes all statuses; the four status buckets are counted). | **Steer acceptance rate** = `APPLIED / total` (if total > 0); **unsupported rate** = `UNSUPPORTED / total`. Unsupported/unknown are honest outcomes, not delivery successes. |
| `controls.takeovers` | `{total, byState:{EXPORT_PENDING, READY, CLAIMED, FAILED, …}, failed, claimed}` over cross-node `takeover_requests` rows in the project; canonical states zero-initialized plus any present. | **Takeover failure rate** = `failed / total`; inspect `byState` for in-flight cross-node exports. `failed` includes fail-closed outcomes. **Same-node takeovers are not rows** in `takeover_requests` and are not counted here; count them from P6 audit/outbox evidence if in scope. |
| `controls.exports` | Count of `EXPORT_WORKSPACE` commands (cross-node takeover export attempts). | Cross-node transfer activity; pair with `controls.takeovers`. |
| `controls.handoffs` | Count of run handoffs for the project (same value as `evidence.handoffs`). | P3/REPLAN/REVISION/takeover context handoffs; evidence of run continuity, not success by itself. |

**Guard/path-block evidence** (denied paths, protected-path detection,
quarantine, unsupported native cancellation, etc.) is recorded in node
events/evidence and ContextManifest/audit data, not as an overview counter.
For pilot reporting, sample Q6 manifests/audit exports and the incident log;
report blocked/denied attempts as counts with their evidence source, and never
claim "zero guard failures" from overview fields alone.

### 2.8 Evidence, audit and notifications

| Field | Definition | How to use / caveat |
| --- | --- | --- |
| `evidence.contextManifests` | Stored central `ContextManifest` (E3) rows for the project's runs/tasks. | **Evidence volume**, not task coverage: a task/run can have zero, one or multiple manifests (e.g. per turn). Counts depend on the node publishing manifests and are reduced if retention pruned `context_manifests`. |
| `evidence.evidenceBundles` | Stored E2 acceptance/evidence bundles for the project. | Evidence volume; pair with DONE tasks and per-task audit export to compute **evidence coverage**. |
| `evidence.handoffs` | Run handoff rows (same as `controls.handoffs`). | Context continuity across P3/REPLAN/takeover. |
| `audit.outboxEvents` | Retained outbox event rows for the project (includes `ApprovalOpened`/`ApprovalDecided`, `TaskCreated` for issue tasks and, for partial quorum decisions, `ApprovalDecisionRecorded` regardless of notifier event selection). | Activity/audit volume; operator retention pruning can reduce this and it is **not** a complete immutable history. Do not use as a sole compliance count or to reconstruct approval decision rows. `TaskCreated` is not an approval notification event. |
| `notifications.total` | Sum of notification delivery rows for the project (by project task or approval association). | Optional notifier may be disabled → 0; absence is not a pilot failure. Quorum can produce multiple delivery rows per approval (opened/decided/recorded) depending on `AC_NOTIFY_EVENTS`; do not equate notification count with approval count. |
| `notifications.deliveriesByStatus` | Counts with keys `PENDING`, `RETRY`, `SENT`, `FAILED` (zeros when migration-016 table is absent/old DB; other present statuses may appear). | **Delivery success rate** = `SENT / total`; **failed rate** = `FAILED / total`; backlog = `PENDING + RETRY`. Deliveries are **at-least-once** (no exactly-once guarantee); receivers should dedupe on `X-AgentConsistency-Delivery`. Old DB zeros mean "not available", not "all failed". Optional `ApprovalDecisionRecorded` events fire only for partial quorum decisions (not final/veto/N=1) and go to the same single webhook with no per-approver routing. |

**Per-task evidence coverage** (recommended pilot gate) is not directly a
single overview field. Compute it from an audit export (or task/Q6 sample):

```text
evidence_coverage = (# DONE tasks with at least one expected ContextManifest
                     and the expected E2/evidence record)
                    / (# DONE tasks)
```

State the sampling rule and any tasks whose verifier/acceptance pack has no
bundle requirement. Do not equate `evidence.contextManifests > 0` with
"every DONE task has evidence".

### 2.9 Nodes, access and readiness

| Field | Definition | How to use / caveat |
| --- | --- | --- |
| `nodes.total`, `nodes.online`, `nodes.offline` | Project nodes; `online` uses the coordinator P1 online window (`AC_NODE_ONLINE_WINDOW_SECONDS`, default 120 s) at `generatedAt`. | **Node availability** at snapshot: `online / total`. Point-in-time; a restart or heartbeat delay changes it. Offline nodes with ≥1 online cause a non-blocking warning in `pilot_check.py`. |
| `nodes.items` | First 64 nodes by nodeId: `{nodeId, online, lastSeen, harness}`; `nodes.truncated` is true when `total > 64`. | Node inventory/evidence; do not treat truncation as total node count. |
| `access.canApproveMakerChecker`, `access.projectScopedRole` | Calling actor's maker-checker approval capability (true for an authorized project approver; true in dev) and `<project>:approver` when that trusted role is present (else `null`; project-scoped env grants still set `canApproveMakerChecker:true`). | Readiness/queue interpretation, not a project-wide RBAC metric. |

### 2.10 Identity role groups and audit delivery (out-of-band, optional)

Record identity mapping and audit delivery separately. The overview omits
these operational details.

- **OIDC group-to-roles / approver identity:** approver authority may come
  from OIDC groups (`role:approver`, `role:<project>:approver` partitioned by
  web `AC_WEB_GROUP_ROLE_PREFIX`, default `role:`), from a direct trusted
  roles header, or from the `AC_APPROVER_SUBJECTS` fallback. The overview's
  `access.canApproveMakerChecker`/`access.projectScopedRole` and approval
  decisions reflect the caller's effective roles regardless of source.
  Record which identity path the pilot uses and snapshot `/identity` for
  approvers (`projects`, `roles`, `rolesSource`, `groupRolePrefix`); do not
  claim "RBAC coverage" from these fields. Role-group/quorum onboarding
  (`N` distinct approvers with the required role or allowlist entry) is a
  readiness/audit sample, not an overview count.
- **Audit export push to SIEM/archive (optional):** the offline read-only
  `audit_export` CLI can POST one signed bundle per scheduled invocation to
  one target (`--push-url`/`--push-secret`/`--push-timeout`; env
  `AC_AUDIT_PUSH_URL`/`AC_AUDIT_PUSH_SECRET` are cron/export-runner env only).
  Track delivery in runner and receiver logs. The overview omits delivery
  status. Local checkpoints and retries are optional. Record
  scheduled invocations, exit `0`/`2`/`3` counts, `pushed audit bundle:
  digest=sha256:<hex> tasks=<N> status=<2xx>` summaries, archive files, and
  receiver HMAC verification and bundle-digest deduplication. Different
  windows can contain overlapping records with different digests. A push failure
  (exit 3) still leaves the `--out` file; exit 2 is config/export. Never put
  the push URL/secret in reports or logs. Approval notifications (the
  `notify` profile) are a separate delivery path and are not audit delivery.

### 2.11 SOP and evidence projection (Q9/Q10, read-only)

Sample each task using `GET /api/v1/tasks/{taskId}/sop` (Q9) and
`GET /api/v1/tasks/{taskId}/evidence-bundles` (Q10), or open its SOP
and evidence panels in the console. Keep these observations separate
from the project overview.

#### What Profile A can establish

| Stage | What Q9 can prove | Limit or interpretation |
| --- | --- | --- |
| S00 confirm goal | goal frozen + plan pinned (G1; K1 capability snapshot) | K1 freshness unverified |
| S10 baseline | run claimed + lease active; W0 ref | B0/write-boundary proof unverified |
| S20 analysis | not observable from coordinator facts | `NOT_OBSERVABLE` (never PASS) |
| S30 plan | plan pinned + workflow/goal digest validation | deterministic plan pinning, not human plan review |
| S40 implementation | START_RUN/CORRECT receipt applied, run active, evidence gate | diff/call inventory local to node; partial |
| S45 stable scene | HOLDING or A1 CORRECTION exists | X1 denial/snapshot proof local to node; partial |
| S50 correction | A1 CORRECTION decisions (pending/partial/decided) | complete via approval authority |
| S60 verification | latest evidence bundle eligible / FAIL / UNKNOWN | partial: no automatic rollback loop |
| S70 acceptance | FINAL approval decisions (ACCEPT/RETURN) | complete via approval authority |
| S80 archive | task DONE + run closed + lease released | archive-summary API not implemented; audit record unverified |


#### Metrics to record

| Metric | Source | Definition / caveat |
| --- | --- | --- |
| `sopState` distribution | Q9 `sopState` | `ACTIVE` / `DONE` / `BLOCKED` / `CONFLICT` / `LEGACY_UNAVAILABLE` / `UNSUPPORTED_SOP_REF`. Legacy/unsupported are degraded projections, excluded from SOP completion denominators and reported separately. |
| Stage state mix | Q9 `stages[].state` | `PASSED`, `ACTIVE`, `WAITING`, `UNVERIFIED`, `NOT_OBSERVABLE`, `NOT_STARTED`, `BLOCKED`. `UNVERIFIED`/`NOT_OBSERVABLE` are unproven, never PASS; no percentage/ETA. |
| Gate status mix | Q9 `gates[].status` | `PASS`, `WAITING`, `FAIL`, `UNKNOWN`, `CONFLICT`, `NOT_APPLICABLE` by gate/kind. `FAIL`/`CONFLICT`/`UNKNOWN` need human review; `WAITING` is pending authority/evidence. |
| Evidence eligibility | Q10 latest bundle `acceptanceEligible` | `true` only for an explicitly eligible latest bundle; eligibility ≠ approval ≠ DONE. |
| Assertion outcome mix | Q10 `assertions[].status` | `PASS`/`FAIL`/`UNKNOWN` counts; UNKNOWN/FAIL are honest outcomes, not passes. |
| Unresolved / missing | Q10 `unresolvedEffects`, `missingAssertions` | Non-empty means not acceptance-eligible; report counts/samples. |
| Evidence coverage | Q10 `bundles` + task phase + audit export | DONE tasks with at least one expected eligible bundle / DONE tasks; Q10 is empty when no bundle exists. |
| List pending count | Q2 `TaskSummary.pendingApprovalCount` | Effective PENDING approvals at evaluation time (A1/FINAL, partial quorum, non-expired); cross-check with queue/detail. |
| Truncation | Q10 `truncated` | `true` means older bundles are not shown; sample/export audit rows for historical coverage. |

Caveats: Q9 is a **Profile A read-only projection** (S20 analysis and
B0/W0/write-boundary/X1/audit-record proofs are UNVERIFIED/NOT_OBSERVABLE; no
stage write/transition or archive API); Q10 defaults to current-run/
current-goal and returns bounded assertion fields only (no raw bytes/manifest);
legacy/pre-019 tasks are `LEGACY_UNAVAILABLE` and unknown scenario refs are
`UNSUPPORTED_SOP_REF`; `allowedActions` is advisory only. Use these as
evidence/readiness signals, not as an execution-engine scorecard.

## 3. Collection

### 3.1 Readiness CLI (`pilot_check.py`)

`pilot_check.py` performs read-only GETs only (health, scenario packs, project
nodes, overview, optional web reachability) and emits a human checklist or a
`--json` snapshot. It never writes state and never prints tokens/secrets.

```bash
# Trusted-header stack: dedicated read-only operator/auditor identity.
python3 scripts/pilot_check.py \
  --coordinator http://127.0.0.1:8080 \
  --project P9 \
  --actor operator@example.com \
  --projects P9 \
  --roles <optional: approver,P9:approver> \
  --web https://sinan.pilot.example \
  --json > pilot-P9-baseline.json

# Dev stack only (not a security boundary): X-Actor mode.
python3 scripts/pilot_check.py --coordinator http://127.0.0.1:8080 --project P9 --dev --actor U7 --json

  # From the deploy network (coordinator is not published): run a one-off
  # container on the backend network with the scripts directory mounted
  # read-only (pilot_check.py imports its sibling modules from scripts/pilot/).
  # Run from the repo root; use --coordinator http://coordinator:8080.
  docker compose --env-file deploy/.env -f deploy/compose.yaml \
    run --rm --no-deps -T \
    -v "$PWD/scripts:/tmp/scripts:ro" \
    --entrypoint python coordinator /tmp/scripts/pilot_check.py \
    --coordinator http://coordinator:8080 --project P9 --actor operator@example.com --projects P9
```

- Auth flags: `--actor` + `--projects` (default `--project`; must include the
  project) and optional `--roles` for trusted mode; `--dev --actor` for a dev
  stack. `--token` is only for an authenticating front proxy, is sent as
  `Authorization: Bearer`, and is never printed. Environment fallbacks:
  `AC_PILOT_COORDINATOR`, `AC_PILOT_WEB`, `AC_PILOT_PROJECT`, `AC_PILOT_ACTOR`,
  `AC_PILOT_PROJECTS`, `AC_PILOT_ROLES`, `AC_PILOT_TOKEN`, `AC_PILOT_DEV`.
- `--web` adds a reachability check (`GET /healthz`, fallback `GET /`), with no
  identity/token headers sent to the web URL. It is required only when
  provided; omitting it reports a skipped optional check.
- Exit codes: `0` = all required checks passed (warnings may be present); `2`
  = any required check failed or configuration invalid. Warnings include zero
  tasks, no pending approvals, non-actionable pending queue, truncated queue,
  offline nodes, zero/failed notifications and optional web skips (reported as
  skipped, not warnings). `--timeout` sets the small per-request timeout
  (default 5 s).
- Save both the `--json` snapshot and the human output; the JSON `overview`
  block is the raw overview and the `checks`/`warnings`/`summary` capture
  readiness. `--json` contains actor/projects/roles and task/approval IDs —
  store it as internal evidence; it contains no tokens or webhook secrets.
  The JSON `overview` includes the quorum fields
  (`approvals.partiallyApproved`, `approvals.decisions.recorded`, queue
  `requiredApprovals`/`decisionCount`/`approvalsRemaining`); the human
  checklist line summarizes pending/queue counts, so use `--json` or the
  overview/Web for quorum progress detail. The overview also reports
  `tasks.issueLinked` and a nullable `issueOrigin` for queue items.
- `pilot_check.py` does **not** replace `deploy/scripts/preflight.py`,
  `deploy/scripts/validate.sh` or the deployment smokes; run those for
  deployment readiness, then use `pilot_check.py` for pilot readiness.

### 3.2 Overview API and Web management view

- API: `GET {coordinator}/v1/projects/{projectId}/overview` with the trusted
  user headers described above. Unknown-but-authorized projects return `200`
  zeros; `404` = route missing/legacy; `401/403` = identity/project access
  guidance. See [services/coordinator/README.md](../../services/coordinator/README.md).
- Web: the authenticated browser overview (same read-only data; the edge
  exposes only `GET /api/v1/projects/{projectId}/overview`) is convenient for
  approvers/operators; use `pilot_check.py --json` when you need a
  machine-readable snapshot for the report.
- Web labels map to the report fields: `Partially approved` =
  `approvals.partiallyApproved`; `Decision records` =
  `approvals.decisions.recorded`; queue rows show `approvals required N ·
  recorded x · remaining r` and badges `approvals x/N` / `partially approved`.
  `Issues linked` = `tasks.issueLinked`; queue rows with an issue link show a
  `GitHub issue <repo>#<n>` badge; task detail/list show `GitHub issue
  <repo>#<n> · <title>` / `GitHub #<n>`; approval cards show `Source: GitHub
  issue <repo>#<n> · <title>`. Links render only for a safe repo, positive
  number and exact constructed `https://github.com/<repo>/issues/<n>` URL
  (with `target="_blank"`/`rel="noopener noreferrer"`); otherwise the origin
  is plain text. The synthetic `github:<repo>#<n>` creator is plain text (never
  a human approver/link), and null/legacy origin renders as before.
  Labels are UI copy; quote the overview field names in the report so numbers
  stay auditable across client releases.
- Cadence: capture a **baseline** at Gate 0 before the first real task, a
  **mid-pilot** snapshot at the end of Week 1, and a **close-out** snapshot at
  Day 10 (optionally daily snapshots for the incident log). File names should
  include project and UTC timestamp. For repeated snapshots and simple
  trend/gap reporting, use the optional snapshot collector in §3.4; the overview
  itself remains a current-state snapshot only.

### 3.3 Audit export and notifier status (supporting evidence)

- Read-only audit export (offline, host/container; sensitive data):

  ```bash
  # Read-only export; optionally repeat --task <taskId> and add --since/--until.
  python -m services.coordinator.audit_export \
    --db /path/to/coordinator.sqlite3 --format json --out pilot-P9-audit.json
  # For reports, prefer --exclude-full-manifests --exclude-prompts when full
  # manifests/prompt options are not needed (default export includes full manifests).
  # Retention is operator policy and dry-run by default; never prune without a
  # verified export and the customer's retention approval:
  python -m services.coordinator.audit_retention \
    --db /path/to/coordinator.sqlite3 --cutoff 2026-01-01T00:00:00Z
  ```

Replace `operator@example.com` and the example cutoff with the pilot's actual
read-only subject and approved retention cutoff.

  Audit exports contain task/goal/approval/evidence data; store them per the
  approved retention policy. They are the source for per-task evidence
  coverage, actor/decidedBy separation-of-duties samples and guard/block
  classification; do not paste raw exports into this repo or the pilot report.
  Audit exports include `requiredApprovals` and decision details such as the
  actor, choice, timestamp, reason and annotations. Use these records for
  quorum sampling. Exclude free text and reviewer identities from summaries.
  Exports include `issueOrigin` on task rows
  (plus `issue_tasks` link metadata) for issue-origin sampling; the bounded
  issue title/body/author appear in the goal/audit as designed (body is not in
  `issue_tasks`), so handle exports as customer data.
- **Optional signed push to SIEM/archive:** add `--push-url URL
  --push-secret "$AC_AUDIT_PUSH_SECRET"` (or cron/runner env
  `AC_AUDIT_PUSH_URL`/`AC_AUDIT_PUSH_SECRET`) to the same read-only export
  invocation; see the operator runbook in
  [deploy/README.md](../../deploy/README.md#audit-export-push-to-siemarchive)
  and the contract in
  [services/coordinator/README.md](../../services/coordinator/README.md).
  By default the runner sends the exact encoded bytes (JSON/JSONL) once with
  `X-AgentConsistency-Signature: sha256=<HMAC-SHA256(raw body)>` and
  `X-AgentConsistency-Bundle-Digest`. Only 2xx succeeds. A delivery failure
  returns exit 3 and leaves the output file available. For the report,
  record the scheduled windows (`--since`/`--until`), exit counts, receiver
  HMAC/dedupe results and archive paths from the runner/receiver logs — the
  overview does not report audit-delivery success.
- Optional notifier worker: `python -m services.coordinator.notifier --status`
  (via the `notify` profile) reports worker-level delivery counts/cursor;
  `notifications.*` in the overview reports project-scoped delivery rows.
  These can differ (project filter vs all targets) — use one consistently and
  record which. The notifier is optional; if disabled/unused report `N/A` and
  do not count it as a failed gate.

### 3.4 Operator-side snapshot collector

`scripts/metrics_collect.py` is an **optional, operator-side** helper for
repeated snapshots and simple range/gap reporting. It only **GETs Q8 overview**
(read-only) and writes a local **sidecar SQLite** file. It adds no coordinator
API/table/schema, never writes the coordinator DB, and is **not** a dashboard,
real-time stream, rollup service or source of new metric definitions. The
overview remains the source of truth for field definitions (§2); a collector
snapshot is a bounded whitelist subset of the same overview.

**Identity and transport.** Same modes as `pilot_check.py`: trusted
`--actor` + `--projects` (optional `--roles`), `--dev --actor` for a dev stack
only (not a security boundary), or `--token` for an authenticating front proxy
(`Authorization: Bearer`; never printed). Env fallbacks: `AC_PILOT_COORDINATOR`,
`AC_PILOT_PROJECT`, `AC_PILOT_ACTOR`, `AC_PILOT_PROJECTS`, `AC_PILOT_ROLES`,
`AC_PILOT_TOKEN`, `AC_PILOT_DEV`. Use a dedicated read-only operator/auditor
subject; talk directly to the coordinator (recommended; same network as
`pilot_check.py`), never through the browser edge; redirects are never followed;
`--timeout` defaults to 5 s. `--out PATH` is **required in every mode** and is
the sidecar file. The script never opens the coordinator DB, but it cannot
detect a wrong `--out`; always point it at a **separate** sidecar path (e.g.
`/var/lib/sinan-pilot/metrics-P9.sqlite3`), never the coordinator DB. Range and
retention modes only read the sidecar and make no Q8 request (auth flags are not
needed there).

```bash
# One snapshot (trusted-header operator identity; direct coordinator).
python3 scripts/metrics_collect.py \
  --coordinator http://127.0.0.1:8080 \
  --project P9 \
  --actor operator@example.com --projects P9 \
  --out /var/lib/sinan-pilot/metrics-P9.sqlite3 \
  --once --json

# Optional scheduled loop: every 300 s (default) until stopped; add
# --max-cycles N for a bounded run. Failures stop the loop non-zero (exit 3);
# use cron/systemd/operator supervision — there is no built-in retry/backoff.
python3 scripts/metrics_collect.py \
  --coordinator http://127.0.0.1:8080 --project P9 \
  --actor operator@example.com --projects P9 \
  --out /var/lib/sinan-pilot/metrics-P9.sqlite3 \
  --loop --interval-seconds 300 --json

# Fetch + validate + print planned row/digest, no write (does not create --out).
python3 scripts/metrics_collect.py \
  --coordinator http://127.0.0.1:8080 --project P9 \
  --actor operator@example.com --projects P9 \
  --out /var/lib/sinan-pilot/metrics-P9.sqlite3 --dry-run --json
```

- **Sidecar schema / bucket semantics.** Table
  `metric_samples(project, bucket_start, captured_at, generated_at,
  metrics_json, digest)`, `PRIMARY KEY(project, bucket_start)`, file mode
  `0600`. Buckets are **UTC epoch-aligned** from `capturedAt` with
  `--bucket-seconds` (default **300** = 5 min, max 86400). Same
  `(project, bucket_start)` re-collection **upserts/overwrites** the existing
  row (last snapshot wins; values are not summed/averaged), including
  `captured_at`, `generated_at`, metrics and digest. `digest` is
  `sha256:` over canonical whitelisted metrics **without** `capturedAt` (same
  metrics = same digest; it is not a signature or tamper proof).
  `generatedAt` is the coordinator overview timestamp; `capturedAt` is the
  collector's UTC capture time.
- **Privacy whitelist.** Stored `metrics` are aggregates only: task counts /
  `byPhase` / last-24h–7d; approval counts / `byState` / `byKind` / decision
  counts / wait stats; queue length/limit/truncated/project-pending count;
  node totals/online/offline/truncated; command/steer/takeover/export/handoff
  counts; notification counts/delivery statuses; evidence counts; audit
  outbox-event count. **Not stored:** queue item IDs/previews, access
  roles/capabilities, scenario names, raw goal/instruction/reason/boundFacts/
  evidence content, actor-level detail, tokens or secrets. There is no
  “save full overview” mode. The sidecar and `--json` output still contain
  project/task/approval counts and IDs in summaries — treat them as internal
  pilot evidence, store per the approved retention policy and file mode 0600.
- **Range report / gaps (read-only sidecar).** `--range DURATION` (`s`/`m`/`h`/
  `d`, e.g. `30m`, `24h`, `7d`) or `--since ISO [--until ISO]` (default until
  now; UTC; without timezone treated as UTC); `--range` cannot be combined with
  `--since`/`--until`; range cannot be combined with `--loop` or retention, and
  `--until` requires `--since`. Use the **same `--bucket-seconds`** as the
  collection (default 300) — the sidecar does not store bucket metadata.
  Expected buckets are every UTC-aligned bucket from floor(`since`) through
  floor(`until`) inclusive; `missingBucketCount` is exact and `missingBuckets`
  is capped at 200 with `missingBucketsTruncated`. The current bucket appears
  as missing until it is collected. Report includes first/last sample,
  `countsDelta` for count entries present in both first and last, and
  `waitSeconds` first/last/sample-count delta plus a trend (capped at 1000
  rows). A missing sidecar is reported explicitly (`databasePresent: false`,
  `samples: 0`, all expected buckets missing), not an error; a corrupt or
  table-less sidecar is an error (exit 3). No samples in range → explicit
  empty first/last, not zeros.

```bash
# Range report (reads the sidecar only; no coordinator request).
python3 scripts/metrics_collect.py --project P9 \
  --out /var/lib/sinan-pilot/metrics-P9.sqlite3 --range 24h --json
python3 scripts/metrics_collect.py --project P9 \
  --out /var/lib/sinan-pilot/metrics-P9.sqlite3 \
  --since 2026-01-01T00:00:00Z --until 2026-01-02T00:00:00Z --json
```

- **Retention (read-only default, sidecar only).**
  `--retention-days N` is **project-scoped** and removes buckets with
  `bucket_start < now − N days` (UTC; `0 ≤ N ≤ 36500`; `0` deliberately matches
  all buckets before now — use with care). It is **dry-run by default**:
  prints `candidateCount` and candidate bounds and deletes nothing. Add
  `--apply` to delete; optionally `--vacuum` (requires `--apply`) to VACUUM the
  sidecar. It cannot be combined with `--range`/`--since`/`--until`/`--loop`.
  Never touches the coordinator DB. Run a dry-run and record the plan before
  applying; retention is operator policy.

```bash
# Dry-run (default): candidates only, no deletion.
python3 scripts/metrics_collect.py --project P9 \
  --out /var/lib/sinan-pilot/metrics-P9.sqlite3 --retention-days 30 --json
# Apply the prune; optional VACUUM (explicit --apply required).
python3 scripts/metrics_collect.py --project P9 \
  --out /var/lib/sinan-pilot/metrics-P9.sqlite3 --retention-days 30 \
  --apply --vacuum --json
```

- **Mode combinations & exit codes.** Collection is the default (`--once`, or
  `--loop` with `--interval-seconds` default 300 and optional `--max-cycles`;
  `--once` and `--loop` conflict; `--max-cycles`/`--interval-seconds` require
  `--loop`). `--dry-run` applies to collection (retention is already dry-run by
  default); `--dry-run` + `--apply` conflict. Exit `0` success, `2`
  usage/config (invalid/conflicting flags), `3` HTTP/auth/shape/sidecar/range/
  retention error (401/403/404/5xx, timeout, redirect, bad overview shape → no
  row written), `130` interrupted loop. `--json` emits bounded JSON with schema
  `agentconsistency-metrics-collect/v1`, `...-range/v1`, `...-retention/v1` or
  `...-error/v1`; stdout carries only that bounded JSON (including whitelisted
  metrics where applicable) or the human summary; tokens/Authorization are
  never printed.
- **Limits.** Run one collector per sidecar file. SQLite serializes
  concurrent writes, and the last write to a bucket replaces earlier samples.
  A snapshot can miss events between collections. The coordinator provides
  no historical rollup API, alerting, dashboard or backfill. The collector
  omits individual user activity. For scheduled collection, use a supervisor
  because `--loop` exits on the first error. Set a retention policy for the
  sidecar and protect the underlying storage.

## 4. Small-sample and interpretation caveats

1. **Counts first, percentages second.** For n < 10, show raw counts and, for
   wait, the raw list/median; label percentages "descriptive only (n=…)". Do
   not compute confidence intervals, significance tests or control-vs-treatment
   claims from a pilot.
2. **Current state, not history.** The overview is a snapshot at `generatedAt`;
   only `tasks.last24h`/`last7d` have explicit create windows. Without saved
   snapshots there is no trend. Save baseline/mid/final JSON to compare; do not
   infer per-day throughput from one snapshot. The optional snapshot collector (§3.4)
   stores repeated sidecar snapshots and reports bucket gaps/deltas/trend from
   them; it does not make the coordinator a time-series store and still cannot
   observe events between samples.
3. **Censoring.** Pending approvals (including `partiallyApproved` quorum
   approvals) are excluded from wait stats; approvals still pending are not
   "fast". `approvals.pending` includes expired/stale rows while `queue` is
   actionable-only; report both and explain the gap.
4. **`updated_at - created_at` is not pure reviewer time.** It includes queue
   delay, time zones, weekends, quorum collection time and any reopened/updated
   rows; it is not end-to-end task duration. Do not use it as an employee
   performance metric.
5. **Evidence counts are not coverage.** Multiple manifests per task/turn,
   retention pruning, missing E3 publishes or optional E2 bundles can all
   change counts; compute per-task coverage from audit data and state rules.
6. **Notification counts are delivery attempts.** At-least-once delivery,
   retries, backfill/cursor behavior, disabled notifier and old-DB zeros mean
   `SENT/total` is a delivery-state ratio, not proof of human receipt or
   click-through. No URL/secret/error text is exposed.
7. **Controls and blocked tasks need classification.** `BLOCKED`,
   `REJECTED`, `EXPIRED`, `UNSUPPORTED` are not interchangeable. Inspect the
   task/approval/command/audit evidence before reporting a failure rate; guard
   denials are not a dedicated overview counter.
8. **Approval duty proof is sampled.** Overview does not count self-approval
   denials, unauthorized attempts or `APPROVAL_ALREADY_DECIDED`; sample
   `ApprovalDecided` actor/decidedBy, approval `decisions[]` (distinct actors,
   final actor, veto rows) and the rehearsal logs. Quorum completion is not
   provable from `makerCheckerDecided` alone; inspect the decision rows.
9. **Node availability is point-in-time.** One offline snapshot (heartbeat
   gap/restart) is not an availability percentage; if availability matters,
   define a sampling schedule and log each snapshot.
10. **Changes mid-pilot.** Config/claim/approver/notifier/policy changes
    invalidate naive before/after comparisons; log changes and segment the
    report.
11. **Goodhart guardrail.** Use metrics to learn and decide the next step, not
    to rank individuals or justify removing human approvals. Pair every
    quantitative summary with an audit sample and qualitative feedback.
12. **v1 overview scope.** No time-series/history, no cross-project rollups,
    no per-user analytics/leaderboards, no recommendation/scoring and no
    write/management actions. Queue visibility is an actor hint and never
    substitutes for A3 authorization; cross-node takeover counts cover
    `takeover_requests` rows only; very old pre-migration-008 DBs may attribute
    only task-aggregate audit events; notification counts cover migration-016
    deliveries only.
13. **Quorum counts are approval-level vs decision-level.** `decisions.total`
    counts DECIDED approvals; `decisions.recorded` counts individual decision
    rows (N rows for an N-approver completion; 1 for a first-decision veto/N=1;
    prior partial rows + 1 if a veto follows partial positives). Partial
    decisions increase `recorded`/`partiallyApproved` but not `decisions.total`,
    `makerCheckerDecided`, `byKindChoice` or wait stats. Old DBs/legacy
    approvals may show `requiredApprovals=1`, `decisionCount=0`,
    `partiallyApproved=0`, `decisions.recorded=0` and synthesize one display
    decision in views; treat quorum metrics as `N/A` there. Quorum is parallel
    distinct-approver counting only (no ordered chain, role-specific routing,
    delegation, per-approver expiry or quorum rejection vote; max 5).
14. **Issue-intake counts are task metrics, not GitHub-lifecycle metrics.**
    `tasks.issueLinked` is a snapshot of current linked tasks (0 on old DBs);
    duplicate deliveries and rejected/ignored webhooks create no task and are
    **not** counted in the overview (use GitHub's delivery log/smoke for
    rejection evidence). `issueOrigin` is origin metadata (no body/delivery)
    and never permissions; issue text is untrusted data bounded in the goal/
    audit. Issue tasks are ordinary maker-checker/quorum tasks (synthetic
    creator, E2 FINAL path); there are no GitHub comments/merge/close/re-run
    actions to measure. Do not report issue resolution/comment/merge rates or
    treat issue-origin task completion as proof of GitHub automation.
15. **Identity role groups are not a new approval metric.** OIDC groups
    (`role:approver`/`role:<project>:approver`), direct trusted roles headers
    and `AC_APPROVER_SUBJECTS` all feed the same approval/quorum
    authorization; the overview reports decisions/queue, not which role source
    or group mapping was used. Record the identity path and `/identity`
    snapshots (`projects`, `roles`, `rolesSource`, `groupRolePrefix`) as
    readiness evidence; malformed groups (`400 INVALID_ROLES`), role-only
    fail-closed behavior and spoofed-header stripping are negative tests, not
    overview counters.
16. **Audit push delivery is tracked out-of-band, not in the overview.** The
    By default the read-only `audit_export` CLI sends one request per invocation.
    Optional local state and bounded retries can help recover missed windows.
    The receiver must verify HMAC and deduplicate identical payloads on
    `X-AgentConsistency-Bundle-Digest`. Track scheduler
    exit codes (`0` success, `2` config/export, `3` push failure with `--out`
    still written), archive files and receiver logs; do not report an
    "audit delivery rate" from overview data. Push is separate from approval
    notifications (notifier), and the push URL/secret are cron/runner secrets
    that must never appear in reports.

## 5. Sample report template

Copy this template into the customer's evidence folder (do not commit real
pilot data):

```markdown
# Sinan Pilot Success Metrics Report

- Customer / project: <customer> / <projectId>
- Pilot window: <YYYY-MM-DD> to <YYYY-MM-DD> (baseline, mid, close-out)
- Prepared by: <operator/auditor>; decision owner: <sponsor>
- Environment: <trusted OIDC | device fallback | dev (not security boundary)>; commits/version: <...>
- Data sources: `pilot_check.py --json` snapshots at <timestamps>; overview (`generatedAt`); audit export <scope>; optional audit-push runner/receiver logs; incident log; optional notifier `--status`
- Readiness: `preflight.py` <pass>; `validate.sh --build` <pass>; smoke <...>; `pilot_check.py` <required checks pass, warnings: ...>

## 1. Summary and recommendation

<3–6 bullets: what was run, headline raw counts/sample sizes, maker-checker
evidence, incidents, recommendation: Go / Conditional go / No go.>

## 2. Tasks and completion

| Metric | Baseline | Mid-pilot | Close-out | Definition / caveat |
| --- | --- | --- | --- | --- |
| `tasks.total` | | | | current tasks |
| `tasks.byPhase` | | | | current phase distribution |
| Completion rate (`DONE/total`) | | | | descriptive only, n=… |
| `tasks.last24h` / `last7d` | | | | created in window |
| `tasks.makerCheckerRequired` | | | | current tasks |
| `tasks.issueLinked` (if issue intake in scope) | | | | current linked tasks; 0 old DB |
| Issue-linked coverage | | | | `issueLinked/tasks.total`; snapshot only |
| Scenario usage | | | | pack id/version counts; null = no pack |

## 3. Approvals, maker-checker and turnaround

Raw pending: `<approvals.pending>` (`pendingMakerChecker`: `<n>`,
`partiallyApproved`: `<n>`); decisions: `<decisions.total>` decided
(`decisions.recorded`: `<n>` individual rows);
Actionable queue for `<actor>`: `<len(queue)>`; project pending:
`<projectPendingApprovals>`; `oldestPendingAgeSeconds`: `<n>`; `avgPendingAgeSeconds`: `<n>`.
Queue issue-origin mix (if in scope): `<n>/<len(queue)>` actionable items with
`issueOrigin`; latest snapshot `tasks.issueLinked`: `<n>`.
(Low actionability ratio = stale/expired/unauthorized rows; inspect.)

| Metric | Baseline | Mid-pilot | Close-out | n / caveat |
| --- | --- | --- | --- | --- |
| `decisions.total` | | | | DECIDED approvals |
| `decisions.recorded` | | | | individual decision rows (partial+final+veto) |
| `partiallyApproved` | | | | raw PENDING approvals with decisions |
| `queue` quorum progress | | | | required/decided/remaining per actor queue |
| `byKindChoice` | | | | raw counts per kind:choice |
| `makerCheckerDecided` | | | | n / current-state caveat |
| `waitSeconds.avg` / `median` | | | | `sampleCount=…`; rounded 2dp |
| `waitSeconds.byKind` | | | | CORRECTION/FINAL split |
| Maker-checker task coverage | | | | `makerCheckerRequired/total` |
| Quorum task coverage | | | | `requiredApprovals>1 / makerCheckerRequired` (task list/Q1/audit export) |
| Quorum approval completion | | | | DECIDED with `requiredApprovals>1` / opened quorum approvals (audit/views) |
| Veto rate | | | | veto choices (`REPLAN`/`REQUEST_REVISION`/`CANCEL`/`RETURN`) / `decisions.total` |
| Issue-origin decisions / completion (if in scope) | | | | join Q1/Q2 `issueOrigin` with approvals/tasks; state the join rule and n |
| Issue-intake negative/duplicate evidence | | | | GitHub webhook log + smoke: 401/403/422/400/405/413, 200 duplicate, 202 ignored; not in overview |

Separation-of-duties evidence: <audit sample of ApprovalDecided actor/decidedBy;
quorum `decisions[]` distinct actors/final actor/veto rows; rehearsal
`SELF_APPROVAL_FORBIDDEN`/`APPROVER_NOT_AUTHORIZED`/`APPROVAL_ALREADY_DECIDED`
results>. Quorum tasks (N=2/other): <ids, requiredApprovals, rows, distinct
actors, partial state observed?>. Veto decisions: <ids/choices/counts>.
Issue-origin tasks (if in scope): <issue repo#n, taskId, scenario pack, creator
`github:<repo>#<n>`, requiredApprovals, decision actors, issueOrigin/issueLinked
evidence>; confirm issue text was treated as untrusted context (pack allow/deny/
AC unchanged) and no GitHub comments/merge/close/re-run occurred.
Non-maker tasks (creator-only decisions): <count/list and how approved>.

## 4. Guard, blocked work and controls

| Metric | Close-out | Evidence / classification |
| --- | --- | --- |
| `tasks.byPhase.BLOCKED` | | inspect reason; not a guard-denial counter |
| `controls.steer` | | total/APPLIED/REJECTED/UNSUPPORTED/UNKNOWN |
| `controls.takeovers` | | total/byState/failed/claimed |
| `controls.commands.byKind` / `byStatus` | | classify EXPIRED/REJECTED/UNSUPPORTED |
| `controls.exports`, `controls.handoffs` | | cross-node/P3 context |
| Guard/denied attempts (audit sample) | | count + source (Q6/audit/node evidence) |

## 5. Evidence and audit

| Metric | Close-out | Caveat |
| --- | --- | --- |
| `evidence.contextManifests` | | rows, not task coverage; retention |
| `evidence.evidenceBundles` | | |
| `evidence.handoffs` / `controls.handoffs` | | |
| `audit.outboxEvents` | | retained rows, not full history |
| `issueOrigin` / `issue_tasks` in audit export (if in scope) | | origin metadata; bounded issue text in goal/audit |
| Per-task evidence coverage (`DONE` tasks) | | sampled from audit export; state rule |
| Audit push (if in scope): windows / exit 0·2·3 / digests / HMAC+dedupe | | from runner + receiver logs, not overview; archive paths |

## 6. Notifications (optional)

Status: <enabled with generic/slack/… format | disabled/N/A>.
`notifications.total`: <n>; `deliveriesByStatus`: <...>; observed `SENT/total`:
<ratio with n>; failures investigated: <...>; notifier `--status`: <...>.
Caveats: at-least-once, single webhook, no URL/secret in reports.
Quorum events: `<ApprovalDecisionRecorded enabled/disabled; event counts>`;
one webhook receives all events with no per-approver routing (do not derive
approval counts from delivery counts).

## 7. Nodes, access and readiness

`nodes`: `<online>/<total>` (`offline`: `<n>`, `truncated`: `<bool>`);
`access.canApproveMakerChecker`: `<bool>`; `projectScopedRole`: `<...>`;
`pilot_check.py` checks: `<pass/fail/skip>`; warnings: `<...>`.
Identity path: `<OIDC role groups role:... | direct trusted roles header | AC_APPROVER_SUBJECTS fallback>`; approver `/identity` snapshots:
`projects`, `roles`, `rolesSource`, `groupRolePrefix` (no secrets).

## 8. Incidents, deviations and changes

<Incidents/Sev, config/approver/notifier/policy changes, workarounds, open risks.>

## 9. Limitations and decision

<Small-sample caveats; what the metrics do not prove; GA gaps applicable to the
pilot; decision: Go / Conditional go / No go; owner; date; next steps.>

Appendix: snapshot file paths/hashes; audit export scope; formula sheet link;
data-retention/purge approval.
```

### 5.1 Fictional worked example (illustration only)

Suppose a pilot close-out snapshot reports `tasks.total=6`,
`byPhase={"DONE":4,"WAITING_DECISION":1,"QUEUED":1}`,
`tasks.makerCheckerRequired=3` (including one `dual-approval` task),
`tasks.issueLinked=2` (two tasks entered via labelled GitHub issues),
`approvals.decisions.total=5`, `approvals.decisions.recorded=7`,
`approvals.partiallyApproved=1`,
`approvals.decisions.makerCheckerDecided=2`,
`byKindChoice={"CORRECTION:CORRECT":3,"CORRECTION:REPLAN":1,"FINAL:ACCEPT":1}`,
`waitSeconds={"avg":850.0,"median":720.0,"sampleCount":5}`,
`evidence.contextManifests=8`, `evidence.evidenceBundles=4`,
`tasks.byPhase.BLOCKED` absent, `control.takeovers={"total":1,"failed":0,...}`.
Report: "4/6 tasks DONE (descriptive, n=6); 5 decided approvals with median
wait 720 s (12 min, n=5; range and caveats); 7 recorded decision rows for 5
decided approvals, including one completed `dual-approval` quorum (2 distinct
approvers, 2 rows) and one quorum approval partially approved (`partiallyApproved=1`,
1 decision row, waiting for a second approver); `byKindChoice` includes one
`CORRECTION:REPLAN` veto finalized with a single decision; 2/2 maker-checker
decided approvals sampled as different authorized approvers; 4/4 DONE tasks
had evidence in the audit sample; 2/6 tasks were issue-linked (one completed
issue-origin `dual-approval` quorum task and one other issue-origin task), and
no GitHub comments/merge/close actions were used; 0 BLOCKED at snapshot."
If audit push is in scope, add: "24/24 scheduled windows exited 0 (0 exit-2/3);
receiver verified HMAC on all and deduped 2 repeat bundle digests; archives
retained under the approved policy." Do **not** write
"83% success rate" as a generalization or "12-minute SLA achieved"; with
n=6/5/7 those are pilot observations, quorum wait includes all approver
collection time, and `recorded`/`partiallyApproved` are not independent
approvals.

## 6. Formula quick reference

| Pilot metric | Formula (from overview unless noted) |
| --- | --- |
| Task completion rate | `tasks.byPhase.DONE / tasks.total` if `total > 0`; always show full `byPhase` and n |
| Maker-checker task coverage | `tasks.makerCheckerRequired / tasks.total` |
| Quorum task coverage | `# tasks with requiredApprovals>1 / tasks.makerCheckerRequired` (task list/Q1/audit export) |
| Quorum in-progress | `approvals.partiallyApproved`; queue items show `decisionCount`/`approvalsRemaining` |
| Quorum progress per approval | `decisions[]` count vs `requiredApprovals`; final positive requires N distinct non-creator actors |
| Recorded decision rows | `approvals.decisions.recorded`; rows per decided approval = `recorded / decisions.total` (descriptive) |
| Veto rate | `(byKindChoice["CORRECTION:REPLAN"]+["CORRECTION:REQUEST_REVISION"]+["CORRECTION:CANCEL"]+["FINAL:RETURN"]) / decisions.total`; veto finalizes immediately (1 row as first decision; prior partial rows + 1 if after partials) |
| Maker-checker decision coverage | `approvals.decisions.makerCheckerDecided / approvals.decisions.total` |
| Decided approvals | `approvals.decisions.total`; choices from `decisions.byKindChoice` |
| Rework/replan signal | `(byKindChoice["CORRECTION:REPLAN"] + byKindChoice["CORRECTION:REQUEST_REVISION"]) / decisions.total`; show raw counts/n |
| Final return signal | `byKindChoice["FINAL:RETURN"] / FINAL decisions`; show raw counts/n |
| Approval wait | `approvals.waitSeconds.avg` / `.median` with `.sampleCount`; per-kind via `.byKind`; only DECIDED approvals, `max(0, updated_at-created_at)`, rounded 2dp |
| Pending approval age | `oldestPendingAgeSeconds` / `avgPendingAgeSeconds` over raw `PENDING` approvals at `generatedAt`; `null` when none |
| Actionable queue ratio | `len(queue) / projectPendingApprovals` if `projectPendingApprovals > 0`; note truncation/actor |
| Blocked task rate | `tasks.byPhase.BLOCKED / tasks.total`; classify causes; not a guard-denial metric |
| Steer acceptance / unsupported | `controls.steer.APPLIED / controls.steer.total`; `UNSUPPORTED / total`; include raw counts |
| Takeover failure rate | `controls.takeovers.failed / controls.takeovers.total`; include `byState` |
| Notification sent / failed | `deliveriesByStatus.SENT / notifications.total`; `FAILED / total`; n; at-least-once caveat |
| Per-task evidence coverage | From audit export/Q6: DONE tasks with expected manifest and evidence bundle / DONE tasks; state sampling rule |
| Node availability (snapshot) | `nodes.online / nodes.total` at `generatedAt`; no historical percentage without samples |
| Issue-linked task coverage | `tasks.issueLinked / tasks.total` (snapshot; 0 old DB) |
| Issue-origin queue share | queue items with `issueOrigin != null` / `len(queue)`; actor-specific and filtered |
| Issue-origin completion | Join Q1/Q2 `issueOrigin` (or audit export) with task phase/approvals; state join rule and n; not an overview aggregate |
| Issue-intake rejection evidence | GitHub webhook delivery log + smoke/negative tests (`401/403/422/400/405/413`, `200 duplicate`, `202 ignored`); **not** in overview |
| Identity role-group onboarding | Approver `/identity` snapshots with expected `roles`/`rolesSource` and N distinct quorum approvers; negative tests (`400 INVALID_ROLES`, role-only fail-closed); not an overview metric |
| Audit-push delivery (if in scope) | Runner exit codes: `exit0 / (exit0+exit2+exit3)` per scheduled window; receiver HMAC-verified + digest-deduped count; archive paths; **not** an overview metric |

If a metric is unavailable (old DB, notifier disabled, missing audit export,
n=0), write `N/A` and why — never substitute zero for "unknown".
