# Sinan Pilot Kit

Use this guide to plan a two-week pilot and decide whether to expand it.
Follow the [deployment guide](../../deploy/README.md) for installation and
operations. Use [success metrics](SUCCESS-METRICS.md) to record the baseline,
midpoint and final results.

## 1. Purpose and pilot scope

Use the pilot to assess whether a small team can run **controlled AI-assisted code
changes** end to end on a real but bounded change set:

- a task has an explicit goal with allow/deny path constraints and
  versioned acceptance references;
- the node executes under the execution guard and P0–P3 context policy, and
  central `ContextManifest` evidence is recorded;
- corrections and final acceptance go through human approvals; where
  maker-checker is required, the task creator cannot approve their own task
  and one or more independent authorized approvers must decide (quorum
  `requiredApprovals` 1–5; `controlled-fix` = 1, `dual-approval` = 2);
- the team can observe project readiness/metrics read-only, export audit
  evidence, and operate/back up/roll back the stack with documented runbooks.
- optionally, a signed GitHub Issue webhook can turn an external issue into a
  controlled, human-approvable task (external ticket intake only; the issue
  text is untrusted context, never instructions or permissions, and there is
  no comment/merge/close automation).

**In scope for the pilot**

- one project id (e.g. `P9`), one repository (or one bounded change area), one
  web deployment and one node (a second node only if cross-node takeover is
  explicitly in scope);
- OIDC/SSO with project claims (recommended) or the device-binding fallback;
- built-in and/or customer-validated Scenario Packs, plus custom tasks;
- optional signed GitHub Issue intake into maker-checker Scenario Packs
  (label `ac:<packId>`; one task per issue; no GitHub write-back);
- maker-checker and multi-approver quorum approvals, steering/cancel/takeover
  only where exercised by the plan, read-only overview/readiness checks,
  optional approval notifications (including optional per-decision events),
  and audit export.

**Out of scope for the pilot**

- enterprise-wide rollout, multi-tenant isolation, HA/failover, large-scale
  concurrency, or 24×7 production SLA;
- certified security/compliance, kernel-level sandboxing, or autonomous
  unattended writes to production systems;
- Windows clients, full native mobile UI automation, ordered multi-level
  approval chains, role-specific approval routing, delegation, or a general
  workflow/Bot platform.
- GitHub write-back automation: issue comments/replies, close/reopen/label
  sync, PR/merge automation, or re-running/updating tasks from issue edits.

## 2. Target profile and anti-fit

### Good fit

- A product/platform team with a **controlled internal web application** or a
  small, well-tested codebase (for example, a timeline/ops console with a
  deterministic acceptance target such as `examples/t42-target`).
- Clear, pre-agreed acceptance checks per change (e.g. `AC01`/`AC02` mapped to
  an existing customer verifier/acceptance pack), so verification is
  deterministic rather than subjective.
- A small group of named users: 2–5 makers, 1–5 approvers (two or more when
  `dual-approval`/quorum is in scope), 1 operator, 1 auditor; an existing
  OIDC/SSO provider and a dedicated pilot host.
- Willingness to run a **2-week, human-supervised** pilot on a non-production
  repository/change set, with a defined approver and rollback path.
- Interest in auditability, maker-checker duties and evidence over raw
  generation speed.
- Teams that already triage work in GitHub Issues and want accepted tickets
  to enter the same controlled approval/evidence loop (issue intake is
  optional; it is not required for a pilot).

### Poor fit (do not start a pilot as scoped)

- High-volume automated changes, production database writes, or workflows
  where no human reviews the result before deployment.
- Regulated workloads requiring certified isolation, certified retention or
  formal compliance attestations; workspaces/repositories containing
  production secrets or uncontrolled PII.
- Multi-tenant SaaS isolation, HA/scale requirements, Windows desktop
  requirements, or teams that cannot staff an independent approver.
- Teams expecting full RBAC, ordered/role-specific approval chains,
  delegation, inbound chat approvals, automatic model/provider guarantees or
  GA support/SLA.
- Teams expecting a GitHub bot: issue comments/answers, label write-back,
  PR creation/auto-merge, or bidirectional issue sync.

## 3. Roles and responsibilities

The pilot uses **organizational roles** on top of the capabilities enforced by
the coordinator. There is no full RBAC role store: project access comes from
trusted project claims (or device binding), task authority is single-owner,
and maker-checker approver authority comes from trusted roles
(`approver`/`<project>:approver`), OIDC role groups (`role:approver` /
`role:<project>:approver` partitioned by the web client), or the coordinator's
`AC_APPROVER_SUBJECTS` fallback allowlist. Keep every person on their own OIDC
subject; never share accounts.

| Pilot role | Who | Responsibilities | System capabilities / limits |
| --- | --- | --- | --- |
| **Sponsor** | Business/engineering owner funding the pilot | Owns scope, success criteria and go/no-go; approves pilot users/data; chairs weekly review; signs decision record. | Organizational only (no special system role). May also be an approver/operator in a separate capacity, but must not approve their own tasks. |
| **Pilot operator** | Platform/DevOps engineer | Deploys/validates stack, OIDC/claims, secrets, node tokens, approver allowlist, optional notifier, optional GitHub Issue webhook (secret/repo map/labels), backups/restores, host isolation, readiness checks and incident containment. | Host/Compose/secrets access; runs `preflight.py`, `validate.sh`, smoke tests, `pilot_check.py`, backup/restore, audit export. Should be a project-authorized user for readiness checks but should not be the sole approver. Holds the GitHub webhook secret and repo→project/node map; rotates them on change/incident. |
| **Maker (task creator)** | Developer/analyst | Creates tasks from Scenario Packs or custom goals, clarifies requirements, responds to CORRECTION/REPLAN/REQUEST_REVISION (including P3 revisions), submits for FINAL acceptance. For GitHub issue tasks, the reporter is the external ticket author; the system creator is synthetic `github:<repo>#<n>`. | Project-authorized user; single-owner for hold/P3/P4/takeover; cannot decide A3 approvals on `makerChecker=true` tasks (`403 SELF_APPROVAL_FORBIDDEN`). The synthetic issue creator is never a human approver and cannot hold/decide. |
| **Approver / Checker** | Independent reviewer/tech lead (one or more named people) | Reviews A1/A2 previews and evidence; decides corrections and final acceptance; monitors the approver queue. On quorum tasks (`requiredApprovals > 1`) each distinct approver records one decision; a veto choice finalizes immediately. For issue tasks, reviews the untrusted issue context as data and checks the pack allow/deny/acceptance evidence before accepting. | Authorized via `approver`/`<project>:approver` role or `AC_APPROVER_SUBJECTS`; can read maker tasks/queue; cannot decide own tasks on maker-checker tasks (`SELF_APPROVAL_FORBIDDEN`), unauthorized users get `APPROVER_NOT_AUTHORIZED`; a second decision by the same actor returns `409 APPROVAL_ALREADY_DECIDED`; creator cannot decide maker-checker tasks; can be creator for non-maker tasks (F25). Issue tasks appear in the approver queue and are decided via existing A3/quorum. |
| **Auditor** | Security/compliance/quality owner | Independently samples task detail, Q6 manifests and audit exports; verifies maker-checker separation, guard outcomes, evidence completeness and notification/retention handling; owns retention/purge approval. | Read-only: task/Q6 access follows task-reader rules (creator or authorized approver with project access); audit export/retention are offline read-only/dry-run-first CLIs; no task/approval writes. Organizational role; use a dedicated project-authorized auditor identity or operator-assisted export. |
| **Pilot steering group** (optional) | Sponsor + operator + approver + auditor | Weekly gate review, risk acceptance, go/conditional-go/no-go decision. | Organizational. |

**Separation rules for the pilot:** on `makerChecker=true` tasks, the maker
and every checker must be different people. On a quorum task (`requiredApprovals
N`, e.g. `dual-approval` N=2), N **distinct** authorized approvers must each
record a positive decision; the same person cannot fill two slots
(`409 APPROVAL_ALREADY_DECIDED`). The operator should not be the only approver;
the auditor should not be a maker or the sole approver for tasks they audit.
Non-maker tasks (`frontend-change`, `read-only-query`, custom
`makerChecker=false`) keep creator-only F25 decision semantics — if the pilot
requires independent approval, use a `makerChecker=true` task/pack (and
`requiredApprovals` for quorum) or process approval outside the system (document
which model applies).

## 4. Prerequisites and readiness gate

Do not start Week 1 until the readiness gate below is satisfied and recorded.

### 4.1 Deployment and platform

- A reviewed deployment from [deploy/README.md](../../deploy/README.md):
  Docker/Compose host, DNS and TLS certificate, external OIDC issuer and
  client secret, OAuth2 cookie secret, per-node token map (`node_tokens`),
  coordinator DB volume, backups destination.
- **Coordinator is never published.** Browser traffic reaches it only through
  Caddy → oauth2-proxy → web → coordinator; node traffic uses the internal node
  protocol or the supported loopback `compose.host-node.yaml` gateway on a
  dedicated host.
- **Execution path:** for Codex write turns use the supported **host-node**
  path (native OS sandbox on a dedicated host/account). Claude can run in the
  production container posture. In-container Codex write turns are not
  production-supported (bubblewrap limitation; see deploy README); never
  weaken the Codex sandbox/guard/audit to work around it.
- Backup/restore rehearsed, with the notifier stopped if the optional `notify`
  profile is active. Keep `deploy/secrets/`, `deploy/.env`, backups and certs
  on encrypted, access-controlled storage.
- `preflight.py`, `validate.sh --build` and (if feasible) the auth-stub smoke
  pass on the pilot tree. Record exact commands/results in the pilot evidence
  folder.

### 4.2 Identity and access

- **Recommended:** real OIDC over HTTPS with project claims and, for
  approvers, **OIDC role groups**: Keycloak/IdP groups named
  `role:approver` and/or `role:<project>:approver` (e.g. `role:P9:approver`)
  alongside the project group(s) (`P9`). oauth2-proxy sends the verified
  groups; Caddy forwards them as `X-Authenticated-Projects`; the web client
  partitions them using `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`) — role
  groups become roles (prefix stripped) and are **never** project claims.
  Confirm each user's `/identity` shows the correct `actor`, filtered
  `projects` (no `role:` tokens), effective `roles`, `rolesSource`
  (`groups`/`header`/`none`) and `groupRolePrefix`. Role-only groups
  (e.g. only `role:P9:approver`) show `projects: []` and fail closed for
  project creation/device fallback; invalid role groups (`role:`, `role:bad
  role`, `role:bad*role`) return `400 INVALID_ROLES` on `/identity`/API.
  Confirm browser login, logout and session expiry. See
  [deploy/README.md](../../deploy/README.md#mapping-idp-groups-to-project-authorization).
- **Fallback:** device-bound actors (`bootstrap-device.sh`) when project claims
  are not available. Dev identity mode is for local evaluation only and is
  **not a security boundary**. A maker-checker pilot must not use dev mode:
  `pilot_check.py --dev` fails the required `identity posture` check whenever
  the Scenario Pack catalog contains a `makerChecker: true` pack (see §4.7).
- **Approvers / quorum onboarding:** with the default Keycloak/oauth2-proxy
  stack, assign `role:P9:approver` (project-scoped) or `role:approver` plus
  the project group (global; requires project access) to **N distinct
  approvers** for an N-approver quorum — e.g. `carol` (`P9` +
  `role:P9:approver`) and `grace` (`P9` + `role:approver`) for
  `dual-approval`; no `AC_APPROVER_SUBJECTS` entry is required. A custom
  trusted auth proxy may instead emit `X-Authenticated-Roles` (`approver` /
  `P9:approver`), which stays authoritative when present; the coordinator's
  static `AC_APPROVER_SUBJECTS` allowlist
  (`project:subject` entries such as `P9:carol@example.com,P9:erin@example.com`)
  remains a fallback for IdPs that cannot emit role groups. `AC_WEB_GROUP_ROLE_PREFIX`
  is static per web process (restart to change); IdP group changes apply on
  next login/session refresh. Record the chosen path and approvers, verify
  each approver's `/identity` (roles and `rolesSource`), and rehearse the
  checks in Appendix T before real tasks. The creator tries to approve their own task (refused),
  an unauthorized colleague tries to decide (refused); one approver decides
  and a duplicate try adds no second vote; two distinct approvers decide a
  quorum task. Technical codes for the operator's log:
  `403 SELF_APPROVAL_FORBIDDEN`, `403 APPROVER_NOT_AUTHORIZED`,
  `409 APPROVAL_ALREADY_DECIDED` (Appendix T). Never put `role:` groups only in the projects claim with
  extraction disabled; do not disable `AC_WEB_GROUP_ROLE_PREFIX` when the IdP
  emits role groups.
- The coordinator overview/readiness source requires **project access**:
  trusted subject + project claims including the project (or authorized
  approver/device binding); foreign/unauthorized gets `403`, missing identity
  `401`. For the readiness CLI, use a dedicated operator/auditor identity with
  read access to the pilot project.

### 4.3 Scenario Packs and acceptance packs

- Select the packs relevant to the pilot change set (see
  [§6](#6-using-scenario-packs)). Built-in packs are **advisory templates**;
  their acceptance refs (`AC01`, `AC02`) are placeholders that must be bound
  to the deployment's real verifier/acceptance pack. Confirm the node's
  assertion packs and verifier match the customer changes.
- Start with `frontend-change` or `read-only-query` for the first task and
  reserve `controlled-fix` (maker-checker, 1 approver) for the independent
  approval demonstration and higher-risk fixes; use `dual-approval`
  (maker-checker, 2 distinct approvers) when the pilot includes a quorum
  change. Custom tasks are allowed; set
  `approvalPolicy: {"makerChecker": true, "requiredApprovals": N}` (N=1–5;
  N>1 requires `makerChecker: true`) or `{...}` with N=1 explicitly when a
  custom quorum is required.
- Record the pack id/version and acceptance refs used; pack policy is
  authoritative, including `requiredApprovals` (an explicit mismatch on
  `makerChecker` or `requiredApprovals` returns `409 APPROVAL_POLICY_CONFLICT`).

### 4.4 Notifications (optional)

- Approval webhooks are optional and off by default. If in scope, configure
  the `notify` profile per [deploy/README.md](../../deploy/README.md), with a
  webhook URL and optional HMAC secret stored only in `deploy/.env`.
- Inbound chat commands/approval-by-chat are not supported. A webhook URL is a
  bearer secret; prefer HTTPS and verify `X-AgentConsistency-Signature` on the
  receiver. Stop the notifier before backup/restore. If notifications are not
  available, the pilot succeeds with Web/queue-based approval; record that
  the notification metric is `N/A`.
- **Quorum notifications are optional:** default events remain
  `ApprovalOpened`/`ApprovalDecided`; an operator may opt into
  `ApprovalDecisionRecorded` for each partial quorum decision. Quorum payloads
  add `requiredApprovals`/`decisionCount`/`approvalsRemaining` (and
  `actor`/`choice`/`decisionId` for recorded decisions). There is still one
  webhook for all projects/approvers; no per-approver routing or direct
  notifications to a specific checker. See
  [deploy/README.md](../../deploy/README.md#approval-notifications-optional-notify-profile).
- **Audit evidence delivery (optional, separate from approval
  notifications):** the offline read-only `audit_export` CLI can push one
  signed export bundle per invocation to a SIEM/archive webhook on an
  operator schedule (`--since`/`--until`, `json`/`jsonl`, optional `--out`).
  `AC_AUDIT_PUSH_URL`/`AC_AUDIT_PUSH_SECRET` are **cron/export-runner env
  only** (empty defaults; not passed to coordinator/web/notifier; URL/secret
  never printed/logged). Headers include `X-AgentConsistency-Bundle-Digest`
  and `X-AgentConsistency-Signature: sha256=<HMAC-SHA256(raw body)>`; no
  redirects, optional local checkpoints and retries, no coordinator DB writes.
  The receiver verifies HMAC and dedupes by bundle digest; exit 2 =
  config/export, exit 3 = push delivery (file already written). See
  [deploy/README.md](../../deploy/README.md#audit-export-push-to-siemarchive)
  and
  [services/coordinator/README.md](../../services/coordinator/README.md).

### 4.5 GitHub Issue intake (optional)

- **Off by default.** Empty/whitespace `AC_GITHUB_WEBHOOK_SECRET` disables the
  integration (`404 INTEGRATION_DISABLED`) and ignores the other
  `AC_GITHUB_*` settings. To enable issue intake, set a random webhook secret
  an explicit `AC_GITHUB_HARNESS` (`codex` or `claude`; **required when
  enabled, no implicit default**), and a repo→project:node map in git-ignored `deploy/.env`
  (`AC_GITHUB_REPOS=owner/repo=P9:N3[,...]`), optionally a maker-checker
  default scenario, and recreate the coordinator. `preflight.py` does not
  parse these settings; the coordinator validates them at startup
  (invalid/duplicate/missing mappings, unknown/non-maker default or
  out-of-range limits fail startup without echoing the secret). See
  [deploy/README.md](../../deploy/README.md#github-issue-webhook-intake).
- **GitHub setup:** repository **Settings → Webhooks → Add webhook**:
  payload URL `https://<AC_PUBLIC_HOST>/integrations/github/issues`, content
  type `application/json`, secret = `AC_GITHUB_WEBHOOK_SECRET`, events =
  **Issues** (automatic `ping`). The public edge exposes only this exact
  `POST` path with no OIDC; the coordinator verifies `X-Hub-Signature-256`
  over the exact raw body. Verify the automatic ping returns
  `200 {"status":"pong"}`; a `401` means the secret/signature is wrong, `404`
  means the integration is disabled or the URL is wrong.
- **Label convention:** `ac:<packId>` selects an existing **maker-checker**
  pack (`ac:dual-approval` = 2 distinct approvers, `ac:controlled-fix` = 1,
  or a custom maker-checker `ac:<id>`). Multiple distinct packs →
  `422 AMBIGUOUS_SCENARIO_LABEL`; unknown pack → `422 UNKNOWN_SCENARIO_LABEL`;
  non-maker packs (`frontend-change`, `read-only-query`) →
  `422 SCENARIO_POLICY_UNSUPPORTED` because an external issue creator is not a
  human approver. Without an `ac:` label and with no default scenario, the
  delivery is ignored (`202`). An explicit label overrides the default.
- **One issue = one task; opened/labeled only.** Issue actions `opened` and
  `labeled` create; other actions/events are ignored (`202`). Re-delivery or a
  duplicate label for an already-linked issue returns `200 duplicate` with the
  same task and creates no second task. Editing/closing/reopening/commenting
  on the issue does not create or update tasks.
- **Trust boundary:** issue title/body/author are **untrusted external data**,
  never instructions or permissions. The pack `goalTemplate` (allow/deny,
  acceptance refs, approval/quorum policy) is authoritative; issue text is
  control-stripped, bounded (title ≤300 chars; body to
  `AC_GITHUB_MAX_BODY_CHARS`, truncated with a marker, total 8000-char goal
  budget) and framed in an `UNTRUSTED GITHUB ISSUE CONTEXT` block.
  `sourceRefs` adds `github-issue:<repo>#<n>` and the constructed
  `https://github.com/<repo>/issues/<n>` URL. The synthetic creator
  `github:<repo>#<n>` is never a human approver and cannot hold (P5 is
  creator-only); an issue task normally reaches its first approval through an
  acceptance-eligible E2 bundle opening a FINAL approval. The webhook secret is
  a bearer capability for creating tasks in the mapped repos: keep it in
  git-ignored env, rotate it with GitHub if exposed, and treat issue text as
  customer data in the goal/audit and backups.
- **No GitHub write-back:** no comments/replies, close/reopen/label sync,
  PR/merge automation or issue re-run/update. The webhook endpoint is inbound
  ticket intake only; Web/queue/A3 remain the approval path. See the
  end-to-end auth-stub smoke and GitHub troubleshooting in
  [deploy/README.md](../../deploy/README.md#github-issue-webhook-intake).

### 4.6 Pilot data and security preparation

- Dedicated project/repo/branch or change area; no production credentials,
  customer secrets or uncontrolled PII in the repository/workspace. Confirm
  the repository license/change approval process and who promotes changes
  from the pilot workspace into the real repository.
- Decide data classification and retention for: task goals/instructions
  (including bounded untrusted GitHub issue title/body/author for issue
  tasks), approvals/bound facts/reasons, workspace copies, ContextManifest/evidence,
  audit exports, logs, notification payloads (task/approval/actor metadata),
  and backups (unencrypted by the scripts). Get the auditor's retention/purge
  plan approved before closing the pilot.
- Confirm model provider/data-handling terms (Codex/Claude or configured
  gateway), egress networks (`node-egress`, optional `notify-egress`) and
  incident contacts.

### 4.7 Readiness check (required gate)

Run the read-only readiness CLI from a trusted operator environment. The
example assumes a locally reachable coordinator. For the Compose stack, use
the [backend network command](SUCCESS-METRICS.md#31-readiness-cli-pilot_checkpy)
and leave the coordinator port unpublished.

```bash
python3 scripts/pilot_check.py \
  --coordinator http://127.0.0.1:8080 \
  --project P9 \
  --actor operator@example.com \
  --web https://sinan.pilot.example
```

Replace `operator@example.com` with the pilot's read-only operator/auditor
subject (or pass it via `AC_PILOT_ACTOR`).

Required checks must pass: coordinator health, Scenario Pack catalog,
at least one online project node, and the project overview (`tasks`, `nodes`,
approvals/queue). Optional web reachability reports a warning, not a hard
failure when `--web` is omitted. Record the human output and `--json` snapshot
(without tokens/secrets) in the evidence folder. The `--json` overview also
includes `tasks.issueLinked` and queue-item `issueOrigin` when GitHub issue
intake is in scope; the human checklist stays summary-only, so use the JSON,
overview API or Web `Issues linked` label for issue-origin reporting.

**Maker-checker requires trusted identity.** `pilot_check.py --dev`
(or `AC_PILOT_DEV=1`) adds a required **`identity posture`** check that
**FAILS** when the catalog contains any `approvalPolicy.makerChecker: true`
pack (built-in `controlled-fix`, `dual-approval`, or a custom pack). Dev
`X-Actor` identity is not a security boundary and cannot be used to evaluate
maker-checker duties. Record the FAIL as **NOT READY / No-Go**; do not
override it in the evidence. Remediate by re-running `pilot_check.py`
**without** `--dev` using the trusted-header/OIDC operator identity, or
remove all maker-checker packs from this pilot (and do not claim
maker-checker coverage). Trusted-header runs with maker-checker packs are
unaffected.

**Optional metrics snapshots.** After readiness is green, the
read-only `scripts/metrics_collect.py` can record repeated overview snapshots
in a local sidecar SQLite file for baseline/mid-pilot/close-out trend and gap
reports. It only GETs Q8 overview and never writes the coordinator DB/schema;
use a dedicated read-only operator identity and a **separate** `--out` path
(never the coordinator DB). Example:

```bash
python3 scripts/metrics_collect.py \
  --coordinator http://127.0.0.1:8080 --project P9 \
  --actor operator@example.com --projects P9 \
  --out /var/lib/sinan-pilot/metrics-P9.sqlite3 --once --json
```

See [SUCCESS-METRICS.md](SUCCESS-METRICS.md) §3.4 for bucket idempotence,
`--loop`, `--dry-run`, range/gaps, retention dry-run/`--apply`/`--vacuum`,
privacy controls and limits. The collector stores local observations only.
It does not provide a dashboard or coordinator history.

### 4.8 SOP progress and evidence visibility

Open a task to inspect the **read-only** SOP/Plan/Stage/Gate projection (Q9)
and evidence bundles (Q10). The coordinator derives progress from existing
goal, plan, run, command, approval and evidence records. Only the coordinator
can confirm approvals and control outcomes.

- **SOP progress panel:** source badge (`SOP projection` / `SOP unavailable`),
  `sopState`, profile, plan/run refs, current stage, S00–S80 stage rail from
  Q9 (UNVERIFIED/NOT_OBSERVABLE never shown as PASS; no percentages/ETA),
  gates (`PASS/WAITING/FAIL/UNKNOWN/CONFLICT/NOT_APPLICABLE`), evidence refs,
  advisory-only allowed actions, and explicit degraded/blocked/error states
  with Retry. Legacy/no-plan tasks show `LEGACY_UNAVAILABLE`; unknown scenario
  refs (e.g. `issue-intake@1`) show `UNSUPPORTED_SOP_REF`; neither shows fake
  SOP stages.
- **Evidence & acceptance panel:** latest current-run/current-goal bundle only
  (`acceptanceEligible`, digest, workspace rev, goal version, run/plan refs,
  assertions grouped PASS/FAIL/UNKNOWN with bounded expected/actual/source,
  unresolved effects, missing assertions, truncated flag), empty/legacy and
  error+Retry states. Raw artifact bytes/manifests/workspace content are never
  returned or rendered.
- **Task list.** Review the instruction preview and pending approval count.
  Open the task to check whether you are eligible to act.
- **Pilot metrics:** sample Q9 `sopState`/stage/gate distributions and Q10
  eligibility/assertion/unresolved/missing counts at baseline, mid-pilot and
  close-out. Treat `UNVERIFIED`/`NOT_OBSERVABLE`/`UNKNOWN`/`CONFLICT` as
  unproven/fail-closed, never PASS; do not compute SOP completion percentages
  or ETAs.
- **Limits.** Profile A cannot observe S20 analysis, B0/W0/write-boundary/X1
  or the S80 audit record. Report legacy and unsupported tasks separately.
  See [success metrics](SUCCESS-METRICS.md) for the stage definitions.

### 4.9 Review and control a task

1. Open **Needs you** to review pending approvals. If the queue is unavailable,
   retry before interpreting the count. Use `Ctrl/⌘+K` to search loaded tasks.
   A network connection and a valid session are required to read task data.
2. Check the goal version, current run, approval type, expiry, decision history,
   quorum, change preview and acceptance evidence. Follow the choices returned
   by the server. Refresh after a revision conflict and recheck the evidence
   before deciding.
3. Use a review note for file references and comments. Copy the note before
   leaving the task or reloading. You can insert it into an eligible goal
   revision or steer draft. Review the draft and submit it separately.
   Record approval reasons in the decision form.
4. To change the scope, hold the task and revise the goal in `HOLDING` or
   `WAITING_DECISION`. Review the proposed changes and old approvals first.
   A goal revision starts a new run. For guidance during an active run, use
   **Steer**. This leaves permissions and acceptance criteria unchanged.
5. Confirm a stop or cancellation, then check the receipt. `STOPPING` means
   the outcome is still unresolved. Files written earlier remain in place.
   Before takeover, review the handoff summary, unresolved effects and target
   node. Check the run and epoch again after confirmation.
6. Inspect **Activity** and **Context audit** for event times, references and
   manifest digests. Use the [web client guide](../../clients/web/README.md)
   for control prerequisites and the [node guide](../../node/README.md)
   for execution and cancellation limits.

## 5. Two-week pilot plan

Adjust dates to the customer calendar; keep the gates and evidence.

### Pre-pilot (D-5 to D-1)

| Step | Activity | Owner | Output |
| --- | --- | --- | --- |
| P1 | Kickoff: scope, repo/change set, acceptance packs, roles, data classification, success criteria. | Sponsor + operator | Signed pilot charter and plan. |
| P2 | Deploy/validate stack; OIDC/claims (+ IdP role groups `role:approver`/`role:P9:approver` if used); node/host; node tokens; backups; optional notifier; optional audit-push cron/receiver if SIEM delivery is in scope; if issue intake is in scope, GitHub webhook secret/repo map/labels + ping. | Operator | `preflight.py`, `validate.sh`, smoke results; `pilot_check.py --json` baseline; GitHub ping `200 pong`; audit-push dry run. |
| P3 | Configure approver role groups and/or allowlist (one path per distinct approver; e.g. two users with `P9` + `role:P9:approver`, or allowlist `P9:carol@example.com,P9:erin@example.com`); **run the customer role-play (Appendix T)**: creator tries to approve their own task (refused), one approver decides, a duplicate try adds no second vote, two distinct approvers complete a `dual-approval` task, and veto/revision behavior is acted out on throwaway tasks (operator logs `403 SELF_APPROVAL_FORBIDDEN`, `403 APPROVER_NOT_AUTHORIZED`, `409 APPROVAL_ALREADY_DECIDED`; Appendix T); if issue intake is in scope, rehearse `ac:` label creation/duplicate/bad signature/wrong repo/non-maker rejection and an issue-origin FINAL approval. | Operator + approvers | Test tasks, role-play record + 403/409/401/403/422 evidence, approver queue snapshots/log, issueOrigin/issueLinked evidence, `/identity` role/`rolesSource` snapshots. |
| P4 | Configure Scenario Pack(s) (including `dual-approval` if in scope) + node verifier/acceptance packs; prepare 4–6 candidate changes across packs (mix of low/medium/high risk; at least one quorum change and at least one issue-origin change if in scope). | Maker + approvers | Pilot backlog and pack/acceptance/quorum/issue mapping. |
| P5 | Backup/restore drill (notifier stopped); incident/rollback contact sheet; verify audit export read-only on baseline DB. | Operator + auditor | Restore/dry-run evidence, rollback plan. |
| P6 | Gate 0 review: all required readiness checks pass, no open Sev-1/Sev-2, sponsor go. | Steering | Gate 0 decision. |

### Week 1 — establish the control loop

| Day | Activity | Evidence |
| --- | --- | --- |
| 1 | Kickoff with pilot users; login/claims check; walk through create → approval → evidence flow; if issue intake is in scope, connect the GitHub webhook, confirm ping and create a labelled test issue; record baseline metrics. | `/identity` samples, GitHub ping/delivery evidence, baseline snapshot (`pilot_check.py --json`), updated backlog. |
| 2 | First controlled change (`frontend-change` or `read-only-query`): create from Scenario Pack, run real turn, A1 CORRECTION, `CORRECT`, FINAL `ACCEPT` → `DONE`. | Task detail, approvals, Q6 manifest, audit export snippet, completion metrics. |
| 3 | Maker-checker and quorum **role-play** (Appendix T, ~30–45 min): `controlled-fix` (or custom `makerChecker=true`) with one independent approver, plus a `dual-approval`/custom quorum task (`requiredApprovals=2`) where two distinct approvers approve; the creator tries to approve their own task and is refused; a duplicate actor's second try adds no second vote; and a non-positive choice (veto / revision) is acted out and explained (if in scope). If issue intake is in scope, create this quorum task from a labelled GitHub issue and verify `issueOrigin`, `tasks.issueLinked` and the approver queue before/after decisions. | Role-play record + quorum progress (`decisionCount`/`approvalsRemaining`), partial `PENDING` response, decisions list, final actor/decidedBy, 403/409 checks (Appendix T), policy snapshot, overview quorum fields, issue-origin queue/linked evidence. |
| 4 | Evidence and audit: Q6 review, read-only audit export, optional approval notification/deep link; verify guard/block behavior on an intentionally out-of-scope path (if safe) or review prior blocked result. | Q6 output, audit export dry-run/export, notification receipt/HMAC if enabled, guard/block summary. |
| 5 | Week-1 review: metrics snapshot (see SUCCESS-METRICS), blockers, backlog adjustment, operator/approver feedback. | Week-1 report (template in SUCCESS-METRICS), risk/action log. |

### Week 2 — real change set, operations and decision

| Day | Activity | Evidence |
| --- | --- | --- |
| 6–8 | Execute remaining real changes (target 4–6 total across the agreed packs, including at least one `dual-approval` change if quorum is in scope and at least one issue-origin change if issue intake is in scope): P3 goal revision/REPLAN/REQUEST_REVISION where relevant, veto when justified, steer/cancel/takeover only if planned and rehearsed; collect approval turnaround (final decision), issue-origin evidence and issue text treated as data. | Per-task records, quorum decision records, issueOrigin/issueLinked snapshots, P3/P4/takeover audit metadata, daily metrics. |
| 9 | Auditor sampling and operations drill: sample Q6/evidence/audit export; backup with notifier stopped; optional restore into a disposable host/volume per runbook; verify rollback/containment steps. | Audit sample notes, backup/restore evidence, rollback checklist. |
| 10 | Close-out: final metrics snapshot, success-criteria assessment, go/conditional-go/no-go, exit/rollback decision, data retention handoff. | Final report, decision record, exit/cleanup record. |

### Cadence and governance

- Daily 15-minute standup: tasks in flight, pending approvals/queue,
  blockers, incidents, next change.
- Approval SLA and escalation path agreed with the sponsor (record target and
  escalation contact). Approvers should review pending approvals at least
  twice per business day; use the overview queue and optional webhook/deep
  link.
- Weekly steering review: Gate 1 (first DONE), Gate 2 (maker-checker/evidence
  proven), Gate 3 (real change set complete), Gate 4 (go/no-go).
- Maintain one evidence folder per pilot with: charter, readiness outputs,
  baseline/weekly/final `pilot_check.py --json` snapshots, optional
  `metrics_collect.py` sidecar snapshots/range reports (see SUCCESS-METRICS
  §3.4), task/approval/audit extracts, incident/rollback records, and the
  signed decision.
- Change control: config/approver/notifier changes require a restart and a
  change-log entry; re-run `pilot_check.py` after any config change.

## 6. Using Scenario Packs

Scenario Packs are static, advisory starting templates that bind task origin
and approval policy; they do **not** add capabilities or replace goal/P3
authority, permissions, guards or approvals. Loaded packs and API details are
documented in [services/coordinator/README.md](../../services/coordinator/README.md).

| Pack | Typical pilot use | Built-in allow / deny | Acceptance refs | `makerChecker` / `requiredApprovals` |
| --- | --- | --- | --- | --- |
| `controlled-fix` | Higher-risk fixes in a bounded module; one independent checker required. | allow `path:ac/timeline_query.py`, `path:tests/test_timeline_query.py`; deny `path:ac/store.py`, `path:ac/engine.py` | `AC01`, `AC02` (placeholders) | **true** / 1 |
| `dual-approval` | Higher-risk UI change requiring two distinct approvers (quorum). | allow `path:web/index.html`; deny `path:ac/store.py` | `AC01` (placeholder) | **true** / **2** |
| `frontend-change` | Low/medium UI changes (no independent checker; creator decides). | allow `path:web/index.html`; deny `path:ac/store.py` | `AC01` (placeholder) | false / 1 |
| `read-only-query` | Analysis/read-only tasks with no development writes (creator decides). | allow none; deny runtime write to `datastore:business-rows` | `AC01` (placeholder) | false / 1 |

- **Create from a pack:** use the Web template picker (prefills the goal from
  the pack) or `POST /v1/tasks` with `scenarioPackId` (and optional
  `scenarioPackVersion`). The resolved `scenarioPackId`/version are stored on
  the task and visible in task detail/list/audit export.
- **Policy is authoritative:** `controlled-fix` requires maker-checker with
  one approver; `dual-approval` requires maker-checker with two distinct
  approvers; `frontend-change`/`read-only-query` do not require maker-checker
  (creator-only decisions; `requiredApprovals` 1). Sending an explicit
  conflicting `approvalPolicy` (on `makerChecker` or `requiredApprovals`)
  returns `409 APPROVAL_POLICY_CONFLICT`; omit `approvalPolicy` when selecting
  a pack. For a custom quorum, create a custom task with
  `approvalPolicy: {"makerChecker": true, "requiredApprovals": N}` (N=1–5;
  N>1 without `makerChecker=true` returns `400`), or define a custom pack
  with `approvalPolicy.requiredApprovals` (same rules; missing defaults to 1).
- **Custom packs** are loaded at coordinator startup from the configured
  custom directory; invalid packs are skipped with warnings, and packs are
  static (no pack signing, remote registry or hot reload). Custom packs lacking
  `makerChecker` default to false (and `requiredApprovals` defaults to 1;
  >1 requires `makerChecker: true`).
- **Quorum semantics (N = `requiredApprovals`):** positive choices
  (`CORRECTION:CORRECT`, `FINAL:ACCEPT`) require N distinct authorized
  approvers. A partial positive decision records a decision, keeps the
  approval `PENDING` (task phase/rev unchanged, no command), increments
  `approvalRev` and emits an optional `ApprovalDecisionRecorded` event. A
  non-positive choice (`REPLAN`, `REQUEST_REVISION`, `CANCEL`, `RETURN`) is a
  **single-approver veto** that finalizes immediately (even after partial
  positives; `decisionCount` then includes those prior rows). (UI wording note:
  FINAL `RETURN` is presented as “Send back for revision?” without veto/quorum
  wording; CORRECTION non-positive choices are veto-labelled; the coordinator
  treats all four as the same single-decision finalizer.) Each approver records
  at most one decision per approval (`409 APPROVAL_ALREADY_DECIDED` on a
  second attempt with a new idempotency key). The final deciding actor is
  stored as `actor`/`decidedBy` for a `DECIDED` approval; `decisions[]` lists
  every recorded decision in sequence, with any submitted reasons and
  annotations. Protect these details in reports and exports. Approved quorum tasks
  preserve `requiredApprovals` through P3/takeover/handoff/terminal phases.
- **Bind acceptance:** built-in acceptance refs are deployment placeholders;
  bind them to real verifier/acceptance packs for the pilot repository (see
  `examples/t42-target` and the node/assertion-pack docs). A task is not
  "accepted" merely because a pack name was selected.
- **Corrections/P3:** on WAITING_DECISION/HOLDING, the maker may submit P3 goal
  revision (or follow `REPLAN`/`REQUEST_REVISION`); P3 queues a new run and
  preserves scenario/policy metadata. `REQUEST_REVISION`/`REPLAN` do not create
  a new plan by themselves—the P3 revision starts the next run. Takeover
  preserves policy and handoff context.
- **Web labels.** Use coordinator fields and codes as the authority. Scenario detail shows
  `approval policy: correction required · final required · maker-checker:
  required · approvals required: N`; custom tasks use the `Required approvals`
  selector (1–5) when maker-checker is enabled; pack selections reflect the
  pack policy and never override it. Task detail/list badges show
  `maker-checker ×N` for N>1. Approval cards show `N approvals required · x
  recorded · r remaining` (plus `waiting for additional approvers` or `quorum
  finalized`), `Decisions recorded (x of N required)`, and rows
  `actor · choice · decidedAt`. A partial success notice reads
  `Decision CORRECT recorded (1 of 2 approvals required; 1 remaining). The
  approval remains PENDING; waiting for additional approvers.`; an actor who
  already decided sees `You already recorded a decision for this approval;
  waiting for additional approvers.` (HTTP 409 `APPROVAL_ALREADY_DECIDED`).
  The creator note stays `Maker-checker required: another approver must decide;
  creator cannot self-approve.` Overview labels: `Partially approved`,
  `Decision records`; queue badges `approvals 1/2` / `partially approved`.
- **GitHub Issue intake workflow (optional):**
  - An external reporter opens or labels a GitHub issue with exactly one
    maker-checker label (`ac:dual-approval`, `ac:controlled-fix`, or a custom
    `ac:<packId>`). The signed delivery reaches the exact public
    `POST /integrations/github/issues` route, the coordinator verifies the
    HMAC secret and repo mapping, and creates **one** controlled task
    (`creator`/`clientTaskId` `github:<repo>#<n>`, project/node from the repo
    map, pack goal/approval policy/quorum from the label or default scenario).
    Duplicate deliveries/labels return `200 duplicate` with the same task;
    unsupported events/actions or missing label/default are ignored `202`;
    bad signatures `401`, unmapped repos `403`, non-maker labels `422`.
  - The issue title/body/author are untrusted context appended to the pack
    instruction in a bounded `UNTRUSTED GITHUB ISSUE CONTEXT` block and
    recorded as `sourceRefs`; they never add allow/deny permissions or
    acceptance clauses, and the pack goalTemplate remains authoritative. The
    synthetic creator cannot hold or approve; P5 hold stays creator-only. A
    typical issue task starts `QUEUED`, the node runs, and an
    acceptance-eligible E2 bundle opens a FINAL approval (N=1 or N=2 by pack)
    for the approvers to decide via A3/quorum; nothing is merged or written
    back to GitHub.
  - Approvers see the issue origin in the approval card and queue; Q1/Q2
    expose `issueOrigin` and Q8 adds `tasks.issueLinked` plus queue
    `issueOrigin`. Audit task rows and `TaskCreated` include `issueOrigin`;
    `issue_tasks` stores the link/title/author but no body. Editing, closing,
    reopening or commenting on the issue does **not** create/update/re-run
    tasks; there are no comments/replies/labels/close/merge/PR actions.
  - **Web labels:** task detail shows
    `GitHub issue <repo>#<n> · <title>` (link tooltip/aria on the issue);
    task list shows a `GitHub #<n>` badge; the approval card shows
    `Source: GitHub issue <repo>#<n> · <title>`; the overview metric is
    `Issues linked` (`tasks.issueLinked`); queue rows show a
    `GitHub issue <repo>#<n>` badge. Links are rendered only for a safe
    `owner/repo`, positive issue number, matching constructed
    `https://github.com/<repo>/issues/<n>` URL, with
    `target="_blank"`/`rel="noopener noreferrer"`; anything else is plain
    text. The synthetic creator `github:<repo>#<n>` is plain text (never a
    human approver/link), and legacy/null issue origin renders exactly as
    before.

### 6.1 Delivering an accepted result (export v0)

For a task the approver has accepted (`phase: DONE`), the **node host** can
export the accepted workspace snapshot with the node-local, read-only CLI
`python -m node.export_result`. This is a **snapshot hand-off**, not a merge,
release, GitHub PR/writeback, or coordinator mutation; the operator applies the
patch through their normal review/SCM process. v0 has **no server-side export/download and no Web action that executes an
export** — the Web DONE view only shows read-only guidance and copyable command
text (its Copy button copies the command only, nothing is exported); only the
node operator can run the export against the node's workspace and store.

Prerequisites: the task is `DONE` in the coordinator; the operator can run as
the node host account (read access to the node local store + workspace root);
a clean local checkout/copy of the **baseline source** the workspace was
prepared from; the node protocol token for the node that ran the task (prefer
`--node-token-file` or its existing env; never paste/print tokens); an output
directory that is not inside the source repo/workspace/store.

```bash
# on the node host (example; replace task id / paths)
uv run python -m node.export_result \
  --task TASK_ID \
  --store .agentconsistency/node.sqlite3 \
  --workspace-root .agentconsistency/workspaces \
  --source /path/to/clean/baseline-repo \
  --coordinator http://127.0.0.1:8080 --node-id N3 \
  --node-token-file /path/to/node-token \
  --out /tmp/accepted-result-TASK_ID --json
```

`--task`, `--out`, `--source`, and `--coordinator` are required; `--run` is
optional (default: the task's accepted current run when it has a workspace
mapping, otherwise the unique mapping; ambiguity requires `--run`). The CLI
performs a **read-only** node-scoped coordinator `GET /v1/tasks/{id}` for the
DONE gate (the local node store has no task-phase mirror), requires the node
token to match that node, opens the node store SQLite `mode=ro`, and only reads
the workspace/source. Non-DONE/unknown tasks, wrong/missing token, unreachable
coordinator, quarantined/ambiguous workspaces, wrong source baseline, output
overlaps and binary/non-UTF-8 changes fail closed and write no export.

Outputs in `--out` (new directory; owner-only permissions):

| file | use |
| --- | --- |
| `workspace.tar.gz` | deterministic bounded snapshot bundle (`bundle.json`, `baseline.json`, `work/…`); inspect/extract for review |
| `changes.json` | added/modified/deleted paths with before/after sizes and sha256; verify the result |
| `result.patch` | applyable unified diff against the clean baseline `--source`; `git apply --check` then `git apply` |
| `README.md` | task/run/approval ids, hashes, apply/verify steps and limits |
| `manifest.json` | deterministic manifest of outputs/ids/hashes; `--json` prints it plus `outDir` |

Delivery checklist:

1. Confirm `phase: DONE` and the final acceptance (actor/decision) in task
   detail/audit. The export README/manifest records task/run/approval ids and
   content hashes as an audit anchor; full coordinator audit events/outbox are
   **not** copied — retain/query the audit trail separately.
2. On the node host, run the command above with the clean baseline source and
   node token. Treat the export directory as sensitive (it can contain customer
   source/baseline content and prompt/reviewer text; keep it inside your
   approved data boundary). Never put the node token in shell history/logs.
3. On a clean copy/checkout of that same baseline:
   `git apply --check /path/to/export/result.patch` then
   `git apply /path/to/export/result.patch`; compare the patched tree against
   `changes.json` after-sha256 values / `workspace.tar.gz` `work/`.
4. Review and deliver through your normal branch/PR/change process. **Export
   does not commit, push, merge, release or write back** to GitHub or the
   coordinator; conflicts, PR creation, approvals/release steps and any
   rollback remain operator responsibilities.

Limits (v0): DONE-only and requires the live coordinator read + node token;
`--source` must exactly match the baseline manifest; text UTF-8 patch only
(binary/non-UTF-8 rejected, file modes/executable bits not preserved; unusual
patch path characters rejected); no server/Web export API or download button;
no automatic writeback/PR/merge; no P3/STEER or other non-DONE result export;
the bundle may include baseline content for changed files. Review and protect
the export accordingly. See the [node guide](../../node/README.md) for the
export procedure and limitations.

## 7. Security and data boundaries

| Boundary | Pilot guarantee | Pilot responsibility |
| --- | --- | --- |
| User identity | Caddy strips client identity/roles/node headers, authenticates via oauth2-proxy, injects trusted subject/projects(groups); web partitions OIDC groups with `AC_WEB_GROUP_ROLE_PREFIX` (default `role:`): `role:approver`/`role:<project>:approver` become roles never project claims, projects are filtered, role-only groups fail closed for projects, invalid role groups 400 `INVALID_ROLES`. Direct trusted roles header (custom proxy) is authoritative when present; web forwards trusted headers only. | Use HTTPS OIDC with real CA; map canonical project/role groups (`role:approver`, `role:P9:approver` + project groups); never use `groups → projects only` with role groups when extraction is disabled; never expose `web:8081` or coordinator directly; verify `/identity` (`projects`, `roles`, `rolesSource`, `groupRolePrefix`). |
| Project authorization | Project claims (or device binding) gate task/approval/Q6/overview access; unlisted/foreign projects → 403; single-owner task authority. | Dedicated pilot project; least-privilege claims; no shared accounts; verify cross-project denial in Week 1. |
| Approvals | Maker-checker prevents creator self-approval and unauthorized decides; approver authority comes from OIDC role groups (`role:<project>:approver` or `role:approver` + project claim), a direct trusted roles header, or the `AC_APPROVER_SUBJECTS` fallback; quorum (`requiredApprovals` 1–5) requires N distinct authorized approvers (duplicate actor → `409 APPROVAL_ALREADY_DECIDED`; any veto choice finalizes immediately); partial decisions keep the approval `PENDING` with recorded decision rows and no command; approval queue/reads are limited to authorized approvers and exclude actors who already decided; final `actor`/`decidedBy` and `decisions[]` are audited. | Staff independent approvers (at least two for `dual-approval`) and assign role groups or allowlist entries deliberately; keep IdP groups/allowlist current (removing an approver mid-quorum can strand it); review partial-decision progress; never rely on dev mode for access control. |
| Execution | Goal allow/deny enforced pre/post; P0 never trimmed; ContextManifest recorded and published; protected-path changes detected/quarantined; guard ambiguity is fail-closed. | Provide correct allow/deny and real verifier/acceptance packs; use host-node for Codex writes; review evidence; do not weaken guard/sandbox/audit. |
| Workspaces | Model edits happen in isolated workspace copies under node volumes; source repo mount is read-only. | Treat workspaces/evidence as customer data; control host/volume access; promote changes through normal review/SCM. |
| Node protocol | Coordinator unpublished; per-node tokens bound to node id; Caddy/gateway block user/browser node routes; host-node gateway loopback-only. | Dedicated host/account; keep gateway on loopback/SSH/VPN/TLS tunnel; rotate/isolate node tokens; restrict secret files. |
| Notifications (optional) | One-way webhook; URL/HMAC secret never logged/stored (only URL hash); payload whitelist excludes instructions/boundFacts/reasons; HMAC over raw body; no inbound commands. | Treat webhook URL/HMAC as secrets; use HTTPS receiver; verify signature; stop notifier before backup/restore; receiver data classification. |
| GitHub Issue intake (optional) | Exact public `POST /integrations/github/issues` (no OIDC, no query), direct to coordinator; Caddy strips identity/node/auth/cookie/forwarded headers, caps body, redacts `X-Hub-Signature-256`/`X-Hub-Signature`, never logs body; coordinator verifies HMAC-SHA256, repo→project:node map and maker-checker `ac:<pack>` label; untrusted issue title/body/author bounded, framed as data and never permissions; synthetic creator cannot hold/approve; one task per issue; no GitHub write-back/comments/merge/close/re-run; issue text retained in goal/audit only. | Enable only if in scope; keep `AC_GITHUB_WEBHOOK_SECRET` in git-ignored env, rotate with GitHub on exposure, least-privilege `AC_GITHUB_REPOS`; label only maker-checker packs; treat issue content as untrusted customer data; never expose coordinator or add other `/integrations/*` routes; monitor deliveries and logs for signature/secret leakage. |
| Audit evidence | Q6/task reads obey task-reader rules; audit export/retention are offline read-only/dry-run-first; export excludes auth/token config by default. Optional audit push sends the exact exported bytes (JSON/JSONL) to one SIEM/archive webhook: HMAC-SHA256 signature over raw body, `X-AgentConsistency-Bundle-Digest`/task count, no redirects, no coordinator DB writes, optional local checkpoints and retries, URL/secret never logged/echoed. | Define retention/legal hold and export scope; protect export files and archive copies (contain goal/approval/evidence/issue text; prompts/full manifests optional); treat audit-push URL/secret as cron/export-runner secrets only (never coordinator/web/notifier env), verify HMAC/receiver dedupe on bundle digest; monitor cron exit codes/archives; do not treat the pilot DB as a compliance archive. |
| Model/egress | `backend` internal; only `node-egress` (node) and optional `notify-egress` (notifier) have outbound paths. | Approve model provider/data terms; restrict egress at network level; do not put secrets in repo/goals/prompts. |

**Known boundary limits to state in the pilot charter:** the execution guard
is a same-user path/content boundary, not a kernel sandbox; Codex writes are
supported on the host-node path; Claude in-container has no native OS sandbox;
cancellation does not roll back files already written and gives no
kernel-level kill guarantee; host-node isolation depends on the dedicated
host/account; project claims are project-level (no per-action roles); dev mode
is not a security boundary; backups are unencrypted; audit retention is
operator policy; quorum is parallel distinct-approver counting only (no ordered
chain, role-specific routing or delegation, max 5, no per-approver expiry);
quorum notifications are optional and go to one webhook without per-approver
routing. Review the [deployment security boundaries](../../deploy/README.md#6-security-boundaries).

## 8. POC success criteria

Agree targets with the sponsor at Gate 0; they are pilot acceptance criteria,
not statistical proof or GA claims. Definitions/formulas are in
[SUCCESS-METRICS.md](SUCCESS-METRICS.md).

### Required gates (all must pass for "Go")

- [ ] Deployment readiness: `preflight.py`, `validate.sh --build` and (where
      feasible) the auth-stub smoke pass; `pilot_check.py` required checks pass
      on the pilot environment.
- [ ] Identity/access: real pilot users log in via OIDC (or approved device
      fallback); `/identity` shows correct actor, filtered projects, effective
      roles, `rolesSource` and `groupRolePrefix`; foreign project access is
      denied; no shared accounts. If OIDC role groups are used: approver
      users show roles from `role:approver`/`role:<project>:approver` groups
      (never `role:` project claims); role-only groups fail closed for
      projects; malformed role groups return `400 INVALID_ROLES`; the quorum
      approvers can approve without an `AC_APPROVER_SUBJECTS` entry; spoofed
      client role/group headers are ignored.
- [ ] At least **one real change per in-scope scenario** reaches `DONE` with
      independent verification/evidence (for the first pilot: at least one
      `frontend-change`/`read-only-query`, one `controlled-fix` if
      maker-checker is in scope, and one `dual-approval`/custom quorum change
      if quorum is in scope).
- [ ] Maker-checker (if in scope): at least one maker-checker task with a
      different authorized approver. **Role-play (Appendix T):** the creator tries
      to approve their own task and cannot; a non-approver cannot decide; the
      authorized second approver succeeds. Operator logs the codes from
      Appendix T (`403 SELF_APPROVAL_FORBIDDEN`, `403 APPROVER_NOT_AUTHORIZED`);
      decisions recorded actor/decidedBy.
- [ ] Quorum (if in scope): at least one `dual-approval` (or custom
      `requiredApprovals > 1`) task approved by **N distinct** authorized
      approvers. **Role-play:** one approver records one vote (partial state
      observed: `approvalState: PENDING`, progress fields, no command/task rev
      change); that approver's repeat try adds no second vote
      (`409 APPROVAL_ALREADY_DECIDED`); the second distinct approver completes
      the quorum; final `decisions[]` lists each actor/choice; a non-positive
      choice (`REPLAN`/`REQUEST_REVISION`/`CANCEL`/`RETURN`) is acted out
      (immediate finalization, single decision) if applicable. Operator logs
      the codes (Appendix T).
- [ ] GitHub Issue intake (if in scope): webhook configured with HTTPS +
  secret and repo mapping; signed ping returns `200 pong`; an `ac:<pack>`
  issue creates a task with the pack policy/quorum, bounded untrusted issue
  context and `issueOrigin`, and appears in the approver queue/overview
  (`tasks.issueLinked`); duplicate delivery creates no second task; bad
  signature (`401`), unmapped repo (`403`), non-maker label (`422`), GET
  (`405`), query (`400`) and oversize (`413`) are rejected; the issue task
  reaches `DONE` through the normal approval/quorum flow; Caddy/coordinator
  logs contain no signature/secret/issue text; no comments/merge/close or
  other GitHub write-back occurred.
- [ ] Evidence/audit: for every DONE task, Q6 ContextManifest and
      evidence/bundle records are present; an auditor can read/export evidence
      read-only; audit export/retention dry-run was exercised.
- [ ] Audit delivery (if SIEM/archive push is in scope): scheduled
      `audit_export` invocations cover the agreed windows (`--since`/`--until`);
      receiver verifies `X-AgentConsistency-Signature` and dedupes on
      `X-AgentConsistency-Bundle-Digest`; exit 0/2/3 outcomes, archive files
      and bundle digests are recorded; URL/secret live only in cron/export-
      runner env and never appear in logs/reports; retention/deletion policy
      is unchanged.
- [ ] Operations: backup (with notifier stopped if active) and a
      restore/rollback drill were performed; no unresolved Sev-1; no open
      security/privacy incident.
- [ ] Metrics: baseline, at least one mid-pilot snapshot and final snapshot
      collected via `pilot_check.py --json`/overview (optional repeated
      `metrics_collect.py` sidecar snapshots and range/gap report; see
      SUCCESS-METRICS §3.4); report includes sample sizes and caveats;
      sponsor and auditor sign-off.

### Suggested quantitative targets (agree in charter; small sample!)

| Area | Suggested target | Evidence source |
| --- | --- | --- |
| Tasks completed | 4–6 real tasks across the agreed packs; ≥1 `controlled-fix` maker-checker task and ≥1 `dual-approval` quorum task if in scope | Overview tasks/byPhase + task records + audit export |
| Approval duties | 100% of maker-checker A3 decisions made by a different authorized approver; 0 self-approvals accepted; 0 unauthorized access in sampled audit | Overview decisions/makerCheckerDecided + audit sample |
| Quorum duties (if in scope) | ≥1 approval completed with exactly N distinct non-creator approvers; partial decisions observed; 0 duplicate-actor decisions accepted; vetoes (if any) finalized immediately and recorded | Approval `decisions[]`/`decisionCount`, overview `partiallyApproved`/`decisions.recorded`/queue fields, audit sample |
| Issue intake (if in scope) | ≥1 issue-origin task `DONE` via normal maker-checker/quorum approval; 0 duplicate tasks for the same issue; `tasks.issueLinked` and queue/source `issueOrigin` evidenced; 0 GitHub comments/merge/close/re-run actions; rejected deliveries (bad signature/repo/label/method/query/size) left no task | IssueOrigin/Q2/overview/queue + audit sample + GitHub webhook delivery log + smoke/negative evidence |
| Audit delivery (if pushed to SIEM, in scope) | All scheduled windows delivered or explicitly retried; 100% of sampled pushes verified by HMAC and deduped by bundle digest; 0 secrets/URLs in logs; failures investigated (exit 3); archive files retained per policy | Cron/runner logs, receiver logs, bundle digests, archive files, audit export evidence |
| Guard/scope | 0 protected-path violations accepted as success; any blocked/out-of-scope attempt detected and recorded | Task phases/controls, evidence, node/audit logs |
| Evidence coverage | 100% of DONE tasks have expected ContextManifest/bundle evidence; 100% sampled evidence matches task goal/acceptance | Overview evidence counts + Q6/audit export |
| Approval turnaround | Pilot-specific target agreed by sponsor (e.g. median ≤1 business day), reported with n and caveats — not a guarantee; wait is measured to the final decision for quorum tasks | Overview `waitSeconds` (DECIDED approvals) + `decisions[]` timestamps |
| Notification delivery (if enabled) | ≥95% of eligible approval events `SENT` for the observed sample; failures investigated; `N/A` if disabled | Overview notifications + notifier `--status` + receiver logs |
| Incidents | 0 Sev-1; ≤1 Sev-2 with agreed mitigation; rollback drill successful | Incident log + ops records |
| User validation | Makers/approvers/auditor confirm the flow is usable and evidence is sufficient | End-of-pilot survey/decision record |

Decision outcomes: **Go** (criteria met, proceed to a wider/phase-2 plan with
documented residual risks), **Conditional go** (specific fixes/rechecks
required), **No-go** (targets not met, security/operational blocker, or
sponsor decision). Record the rationale and residual risks in the decision
record.

## 9. What is NOT promised

The pilot is **commercial-pilot ready, not GA**. Do not promise or assume:

- **No GA/enterprise completeness:** no HA/failover, horizontal scale,
  multi-tenant isolation, 24×7 SLA, certified security/compliance, or
  turnkey retention/legal hold. Coordinator is single-host SQLite.
- **No fully autonomous/unattended execution:** every managed change is
  goal-bound and subject to guard/verification; maker-checker (where enabled)
  requires a human checker; outcome/evidence still needs human acceptance.
- **No initial GA code path for in-container Codex writes:** Codex writes use
  the supported host-node path (dedicated host, native sandbox); Claude can
  run in-container. Do not disable sandbox/guard/audit to make in-container
  Codex "work".
- **No kernel-level isolation or file rollback:** cancellation interrupts the
  turn (where supported) but does not undo files already written and offers
  no kernel kill guarantee; guard is a same-user boundary.
- **No full RBAC/ordered approval chains:** quorum supports 1–5 parallel
  **distinct** approvers for a single approval (maker-checker required;
  duplicate actor `409 APPROVAL_ALREADY_DECIDED`; any veto choice finalizes
  immediately), but there is no ordered multi-level chain, role-specific
  approval routing, delegation, per-approver expiry or quorum rejection vote;
  no role store or role hierarchy (group-to-roles is a flat naming
  convention, not full RBAC); `AC_WEB_GROUP_ROLE_PREFIX` and
  `AC_APPROVER_SUBJECTS` are static at startup (IdP group changes apply on the
  next login/session refresh). Non-maker tasks remain creator-only.
- **No general workflow/Bot platform:** Scenario Packs are static advisory
  templates with placeholder acceptance refs (bind your own verifier packs);
  no pack signing/remote registry/hot reload; no inbound chat commands or
  approval-by-chat; notifier is one-way, single webhook, at-least-once, no
  exactly-once, no FAILED redrive CLI, no delivery management UI; quorum
  notifications (`ApprovalDecisionRecorded`) are optional and go to the same
  single webhook with no per-approver routing/targeting.
- **No GitHub automation/bot:** Sinan supports **inbound ticket intake only** —
  GitHub Issues `opened`/`labeled` webhooks with HMAC-SHA256 and an
  `ac:<maker-checker-pack>` label (or configured default) create one task per
  issue. There is no GitHub App/JWT or per-repo token, no comment/reply,
  close/reopen/label write-back, PR creation or auto-merge, no issue
  update/re-run sync, no signature replay window beyond GitHub's delivery
  (redelivery is the duplicate path), no per-repo pack map beyond labels/
  default, and no edge rate limit/WAF beyond your network controls. Issue
  title/body/author are untrusted data (bounded and stored only in goal/
  audit; not in `issue_tasks`), never instructions or permissions; external
  issues cannot use non-maker-checker packs because there is no human
  approver as creator. Static config requires restart; rotate the shared
  webhook secret if exposed.
- **No full IdP/RBAC role management for OIDC role groups:** Sinan maps
  flat group names `role:approver` / `role:<project>:approver` to coordinator
  roles via the web prefix (`AC_WEB_GROUP_ROLE_PREFIX`, default `role:`).
  There is no separate role claim, role hierarchy, per-resource roles,
  delegation, role expiry or immutable role audit beyond the decision actor;
  group changes take effect on the next login/session refresh (existing
  oauth2-proxy sessions may carry stale groups); the prefix is static per web
  process; malformed role groups fail closed (`400 INVALID_ROLES`); a direct
  trusted roles header stays authoritative; `AC_APPROVER_SUBJECTS` is a static
  fallback. IdP user/group joiner-leaver, MFA and group naming remain the
  customer's responsibility.
- **SIEM delivery and retention.** By default the export runner sends
  one signed `POST` to one target. The operator can enable local checkpoints,
  retries and replay. The runner supplies no managed scheduler, mTLS, OAuth,
  custom headers or redirect handling. The receiver must verify
  `X-AgentConsistency-Signature` and deduplicate on
  `X-AgentConsistency-Bundle-Digest`. Push never deletes/prunes; retention and
  archive storage remain operator policy. `AC_AUDIT_PUSH_URL`/`AC_AUDIT_PUSH_SECRET` are
  cron/export-runner secrets (not coordinator/web/notifier env), the URL may
  contain a token, and export/archive files contain sensitive audit data.
- **Client coverage.** The pilot UI runs in the browser as a responsive
  PWA. This deployment does not include native mobile or desktop apps.
- **No enterprise IdP production guarantee:** real OIDC over HTTPS with
  corporate MFA/CA/opaque subjects/user provisioning/IdP HA must be validated
  in the pilot; the shipped Keycloak smoke uses a test realm over plain HTTP.
- **No model-provider guarantee:** model availability, quality, data terms and
  regional constraints depend on the configured Codex/Claude provider/gateway;
  T42 is an example target, not the customer's production system.
- **No compliance certification:** audit export/retention tools are operator
  aids, not a certified archive; backups are unencrypted; host-node gateway is
  loopback HTTP without mTLS; logs are container-local.

## 10. Exit, rollback and data handling

### Triggers

- Security/privacy incident, credential exposure, suspect cross-project
  access, approver-duty/quorum bypass (e.g. duplicate or unauthorized
  decisions accepted), GitHub webhook secret leakage or unexpected issue
  intake, or repeated guard/audit integrity failures.
- Sponsor decision (pilot targets missed, operational burden, change in scope).
- Unresolvable environment failure (IdP, model provider, host-node isolation,
  deployment host).

### Immediate containment

1. Stop accepting new pilot work: pause new task creation (announce freeze);
   if necessary, stop ingress (`caddy`/`oauth2-proxy`) or stop the stack.
2. Stop the optional notifier profile before maintenance/backup/restore.
3. Preserve evidence first: read-only audit export, Q6/task records, logs,
   `pilot_check.py --json` snapshot, quorum `decisions[]`/`decisionCount`
   records, incident notes. Note any in-flight `partiallyApproved` approvals
   and their recorded decisions. Do not prune or delete while an investigation
   is open. Preserve audit-push cron/runner logs, archive files, receiver
   dedupe/HMAC verification logs and bundle digests if audit delivery is in
   scope.
4. Rotate/revoke exposed credentials (OIDC client secret, node tokens,
   webhook URL/HMAC, model keys, GitHub webhook secret); if issue intake was
   abused or the GitHub secret leaked, clear `AC_GITHUB_WEBHOOK_SECRET` and
   recreate the coordinator (integration returns `404`) and rotate/delete the
   GitHub webhook; remove temporary host access.
   For identity/audit incidents: remove/patch OIDC role groups in the IdP,
   rotate the audit-push URL/secret (and pause the cron/export runner), and
   revoke any stale approver allowlist entries; verify `/identity` roles and
   failed/successful audit pushes after the change.

### Rollback path

- **Revert source changes:** pilot changes live in node workspaces/copies;
  promote/rollback the customer repository through its normal SCM/change
  process. Cancellation or P4 controls do not roll back files.
- **Restore state:** stop `notifier` (if active), then run the documented
  read-only `restore.py` flow with `--yes` after validation; the pre-restore
  safety snapshot preserves the current volumes. `backup.py`/`restore.py`
  quiesce only coordinator/node-runner; never run them with the notifier
  active. A restore rolls back quorum/partial approval rows and
  `approval_decisions` to the snapshot; approvals/partial decisions created
  after the backup are lost with the DB rollback (no automatic replay).
  `issue_tasks` rows, issue-created tasks and their `issueOrigin` links are
  part of `coordinator_data`; a restore rolls them back too, so later GitHub
  redeliveries for issues created after the backup would create new tasks
  (bounded issue text is in the restored goal/audit).
- **Roll back configuration:** revert `.env`, OIDC/claim/approver/node-token
  and Caddy/compose changes (including `AC_GITHUB_WEBHOOK_SECRET`,
  `AC_GITHUB_REPOS`, `AC_GITHUB_DEFAULT_SCENARIO`, limits and
  `AC_COORDINATOR_UPSTREAM`, `AC_WEB_GROUP_ROLE_PREFIX`, IdP role groups,
  `AC_APPROVER_SUBJECTS`, and audit-push cron/target); restart the stack;
  verify a GitHub ping if issue intake remains enabled and `/identity` roles
  for role-group users; re-run `preflight.py` and
  `pilot_check.py` (or the deployment smoke that matches the target).
- **Full exit:** after evidence is archived and retention/purge is approved,
  `docker compose ... down --volumes` removes pilot volumes; revoke pilot
  identities/approver allowlist/webhook; delete or disable the GitHub webhook
  and revoke/rotate its secret; remove role groups/approver assignments from
  the IdP; disable the audit-push cron, rotate/revoke its URL/secret and
  dispose of SIEM archives per policy; remove pilot host access; record the exit
  checklist and residual risks.

### Data handling at exit

Archive the agreed evidence set (task/approval/evidence/audit export, including
quorum progress/decision records, metrics snapshots, incidents, decision
record) in the customer's approved repository;
then purge pilot data per the approved retention/purge policy (backups, DB
volumes, audit exports, logs, webhook receiver data, workspaces, GitHub
webhook deliveries and bounded issue title/body/author in goals/audit). Never
Also account for audit-push archive files and SIEM/receiver copies under the
agreed retention policy. Never
leave pilot credentials or customer data in shared locations. Record what was
retained, where, for how long and who approved it.

## 11. Support, escalation and change control

- **Pilot support is best-effort and scoped** to the pilot team/channels
  agreed in the charter; there is no GA 24×7 SLA. Define a primary operator
  contact, an approver escalation contact and a security incident contact.
- **Severity guide:** Sev-1 = data/credential exposure, unauthorized
  approval/access, or complete inability to approve/execute safely; Sev-2 =
  blocked pilot flow with workaround or repeated failed turns; Sev-3 =
  usability/documentation issue.
- **Change control:** record every configuration change (OIDC, claims,
  approver allowlist/roles—including adding/removing a quorum approver—node
  tokens, notifier/event list, scenario packs, model provider). Restart
  affected services, re-run `pilot_check.py`, and note the change in the
  pilot log. Removing an approver mid-quorum can leave a pending approval
  without enough eligible approvers; plan allowlist changes accordingly.
- **GitHub intake changes:** record any change to the webhook secret, repo→
  project/node map, default scenario, label convention, body/request limits,
  or enabled/disabled state; recreate the coordinator (and Caddy if edge env
  changed), verify signed ping `200 pong` and note it in the pilot log.
  Rotating the secret requires updating GitHub and `deploy/.env` together;
  removing a repo map stops new tasks from that repo (existing issue tasks and
  links remain). Removing an approver while an issue quorum is partial has the
  same stranding risk as other quorum tasks.
- **Identity/audit-delivery changes:** record any IdP group/role-group change
  (`role:approver`, `role:<project>:approver`, membership), `AC_WEB_GROUP_ROLE_PREFIX`
  or `AC_APPROVER_SUBJECTS` change, and any audit-push URL/secret, cron
  schedule, window or receiver change. Recreate/restart affected services,
  verify `/identity` roles and a signed ping/audit push (exit 0 + receiver
  HMAC/digest check), and note it in the pilot log. Removing an approver's
  role group/allowlist entry mid-quorum can strand the approval.
- Use the [deployment troubleshooting section](../../deploy/README.md#12-troubleshooting)
  for operational symptoms; use
  [services/coordinator/README.md](../../services/coordinator/README.md) for
  API/authorization semantics.

## 12. Pilot checklist (copy into evidence folder)

- [ ] Charter: scope, project id, repo/change set, data classification, roles,
      success criteria, approval SLA, rollback owner and contacts signed.
- [ ] Deployment: stack up, TLS/OIDC, claims, node/host path, node tokens,
      backups; `preflight.py`, `validate.sh --build`, smoke (if feasible) pass.
- [ ] Identity: users created; `/identity` verified; approver allowlist/roles
      set; foreign-project denial checked; dev mode NOT used for access control.
- [ ] Identity (role groups, if used): IdP groups `role:approver` /
      `role:<project>:approver` assigned alongside project groups; approver
      `/identity` shows filtered projects + expected roles with
      `rolesSource:"groups"`; role-only/malformed cases rehearsed; quorum
      approvers can decide without `AC_APPROVER_SUBJECTS`; spoofed role/group
      headers ignored.
- [ ] Scenario packs/acceptance: packs + verifier/acceptance refs mapped
      (including `dual-approval` if quorum is in scope); first task from a
      pack; explicit maker-checker/`requiredApprovals` policy verified where
      needed.
- [ ] GitHub Issue intake (if in scope): webhook URL/secret/events configured
      in GitHub; repo map/default scenario/labels recorded; ping `200 pong`;
      signed test issue creates a maker-checker/quorum task with `issueOrigin`;
      duplicate/bad-signature/wrong-repo/non-maker/edge gates rehearsed;
      issue task approved via A3 to `DONE`; `tasks.issueLinked` and queue
      `issueOrigin` captured; logs checked free of signature/secret/issue
      text; no comments/merge/close write-back configured.
- [ ] Readiness baseline: `pilot_check.py` human + `--json` captured; overview
      reachable; `--web` checked if in use; no secrets in saved output.
- [ ] Maker-checker **role-play** (Appendix T): creator tries to approve their own
      task (refused — `403 SELF_APPROVAL_FORBIDDEN`); an unauthorized colleague
      tries to decide (refused — `403 APPROVER_NOT_AUTHORIZED`); the authorized
      second approver succeeds; approver queue reviewed. Record the role-play
      outcome + codes (Appendix T).
- [ ] Quorum **role-play** (if in scope): two distinct approvers on a
      `dual-approval`/custom `requiredApprovals=2` task; partial `PENDING`
      state/progress observed; the same approver's repeat try adds no second
      vote (`409 APPROVAL_ALREADY_DECIDED`); final `decisions[]`/decidedBy
      verified; non-positive/veto path acted out; overview
      `partiallyApproved`/`decisions.recorded`/queue quorum fields checked.
- [ ] Backup/restore drill (notifier stopped if active); rollback/exit steps
      rehearsed; audit export/retention dry-run reviewed by auditor.
- [ ] Audit delivery (if pushed to SIEM): cron/export-runner env and secret
      handling reviewed; `--since`/`--until` overlap + retry + digest-dedupe
      rehearsed; receiver HMAC verification confirmed; exit 0/2/3 handling and
      archive retention recorded; no URL/secret in logs.
- [ ] Weekly metrics snapshots + final report using SUCCESS-METRICS template;
      incident/risk log current; decision record signed.
- [ ] Exit: evidence archived, credentials revoked, data purged per policy,
      pilot log closed and lessons captured.

## 13. Related documents

- [SUCCESS-METRICS.md](SUCCESS-METRICS.md) — metric definitions, collection,
  report template and caveats.
- [deploy/README.md](../../deploy/README.md) — deployment, OIDC/TLS, host-node,
  notifier, [GitHub Issue webhook intake](../../deploy/README.md#github-issue-webhook-intake),
  [OIDC group-to-roles mapping](../../deploy/README.md#mapping-idp-groups-to-project-authorization),
  [audit export push](../../deploy/README.md#audit-export-push-to-siemarchive),
  backup/restore and security boundaries.
- [Coordinator guide](../../services/coordinator/README.md) — project overview,
  quorum approvals and decision records, signed issue intake, scenario packs,
  notifier events and audit export.
- [clients/web/README.md](../../clients/web/README.md) — Web/PWA, deep links,
  overview UI and GitHub issue-origin badges/links.
- [node/README.md](../../node/README.md) — execution guard, context manifests,
  verification, host-node isolation and cancellation limits.
- [examples/t42-target/README.md](../../examples/t42-target/README.md) —
  reference target/acceptance packs.

---

## Appendix T — Approval rehearsal and response codes

Run these checks on disposable tasks. Use separate identities for the creator,
the approvers and an unauthorized colleague. Record what each user sees and,
where available, the server or audit response. A disabled action alone does
not demonstrate server enforcement.

| Rehearsal | Expected outcome | Technical code / record |
| --- | --- | --- |
| A1 — creator tries to approve own task | No actionable approve for the creator; forced attempt refused; nothing recorded | `403 SELF_APPROVAL_FORBIDDEN` |
| A2 — non-approver tries to decide | No actionable choice; forced attempt refused | `403 APPROVER_NOT_AUTHORIZED` |
| A3/A4 — approver decides; tries a second time | 1 of N recorded; partial state stays `PENDING`; second try adds no vote | 1 decision recorded; `409 APPROVAL_ALREADY_DECIDED` on duplicate actor (same idempotency key replay returns the prior result) |
| A5 — second distinct approver decides | Quorum reaches N of N; task proceeds; both names in decisions | distinct-actor quorum complete; decisions list actor/choice/time |
| A6 — CORRECTION non-positive choice (veto-labelled: ask for a new plan / request a revision / cancel task) | Confirmation uses veto wording and states the consequence; approval ends; optional reason stored; no rollback | non-positive single-decision finalization; reason stored with decision (guidance delivered only for CORRECT/RETURN) |
| A7 — FINAL "Send back for revision" | Confirmation says Send back for revision? and what it does (no veto/quorum wording); request goes back for revision | `RETURN`; `data-confirm-kind=approval-veto` (shared wire kind, technical) |
| A8 — FINAL "Accept result" | Task completes after evidence/checks; decision visible | FINAL acceptance → terminal task state |
| A9 — observer reads decisions/audit | Non-participant can answer who/what/when/why; export readable | decisions + audit export; optional HMAC push (at-least-once, receiver dedupe) |
| A0/other — mismatched approval policy, stale screen | Nothing applied; a clear refusal explains the state | `409 APPROVAL_POLICY_CONFLICT`, `409 REV_CONFLICT` |

**Terminology note:** in the coordinator's technical model all non-positive
choices (`REPLAN`, `REQUEST_REVISION`, `CANCEL`, `RETURN`) are single-approver
finalizers. Customer-facing UI copy calls the CORRECTION ones *veto* and presents
FINAL `RETURN` as *Send back for revision?* without veto/quorum wording. Only
reasons attached to CORRECT/RETURN are delivered to a later managed turn as
untrusted guidance; CANCEL/ACCEPT have no following model turn and
REPLAN/REQUEST_REVISION reasons are stored in history/audit only.
