# Single-developer workflow

Sinan is usually operated by one developer. Approvals in that setting should
protect intent and final acceptance, not add a second confirmation before every
step. This workflow keeps the existing server rules, evidence and manual
acceptance while reducing Web-console friction.

No coordinator route, database schema, approval policy or acceptance rule is
changed by this workflow.

## One start click, one final decision

In simple mode, **Start** already means the operator confirmed the scope and
acceptance checks. Enable **Start checks automatically when changes are ready**
(`#wizardSimpleAuto`, off by default) to fold the duplicate intermediate
`CORRECTION → CORRECT` decision into that click. The Web client polls for the
new task's initial approval and records the existing creator decision through
the normal approval endpoint. It then stops polling.

**Final acceptance is manual by default.** The FINAL approval is left pending so the
operator can review the actual change and evidence. The opt-in **Also
auto-accept the final result** checkbox is off by default, is only shown while
auto-start is enabled, and is cleared when auto-start is turned off. It is
limited to personal legacy tasks outside code starters and templates.
Changing the reviewed plan clears that choice.

The start loop is client-side: keep the page open until the initial approval is
recorded. If the page closes first, the task waits at its normal approval and
can be confirmed manually. There is no background worker and no server bypass.

## Correct course while work is running

When the task is `PREPARING`, `CORRECTING` or `RUNNING`, the Overview primary
action is **Guide or interrupt**. It opens the Goal & Controls tab, focuses the
guidance input, and puts live guidance before the stop/cancel controls.

- **Send guidance** uses the existing soft `STEER_RUN` approval-free control.
  It is advisory only and cannot expand permissions or the goal. The node
  reports whether guidance was actually applied, rejected as stale, or
  unsupported by the harness. Current Codex adapter support can steer an active
  turn; Claude reports `UNSUPPORTED`. A queued steer is not delivery.
- **Interrupt this run** opens the existing confirmation for `REQUEST_STOP`.
  It requests a node-observed stop through the normal control path. It does
  not finalize the task, accept its result, restart it, or roll back files that
  were already written.

This keeps the useful human checkpoint at the end without waiting for the end
to catch a wrong direction. Approvals still belong to the server; the console
only makes the existing start and live-intervention paths easier to reach.

## Verify

```bash
node clients/web/tests/solo_experience_behavior.mjs
node clients/web/tests/stage3b_behavior.mjs
.venv/bin/python -m unittest clients.web.tests.test_goal_draft clients.web.tests.test_web
```

The checks cover auto-start without auto-final, explicit final opt-in, the
existing steer copy and action contracts, and the Web source/i18n structure.
The browser flow was exercised with the disposable fixture: overview guide
primary → Goal & Controls → focused guidance input, plus the steer and
interrupt confirmation dialogs.

## Limits

- Single-developer convenience does not make dev identity a security boundary.
  Trusted deployments still require a real authenticated identity.
- The Web console does not implement real-time reasoning. It exposes the
  existing native steer capability honestly; unsupported harnesses must be
  interrupted and re-run with revised context.
- Task completion, evidence eligibility, and action authority remain owned by
  the coordinator and node. No UI action here changes policy or assertion
  packs.
