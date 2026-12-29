# Sinan pilot guide

Use this kit to run a two-week trial on one project and one repository.
Assign an operator, a task creator, independent approvers and an auditor.
Agree on the permitted changes and rollback plan before granting access.

| When | What to do |
| --- | --- |
| Before deployment | Review the [pilot scope and roles](PILOT-KIT.md), choose acceptance packs and agree on the exit criteria. |
| Before the first task | Follow the [deployment guide](../../deploy/README.md) and run the [readiness check](SUCCESS-METRICS.md#31-readiness-cli-pilot_checkpy) with an authorized operator identity. |
| Week 1 | Follow the [pilot plan](PILOT-KIT.md#5-two-week-pilot-plan) and rehearse approvals on disposable tasks. |
| Week 2 | Sample completed work, rehearse recovery and record a go or no-go decision in the [metrics report](SUCCESS-METRICS.md#5-sample-report-template). |
| At exit | Use the [exit checklist](PILOT-KIT.md#10-exit-rollback-and-data-handling) to revoke access and handle retained records. |

## At a glance

A successful pilot proves, on one controlled project and repository, that a
small team can:

1. deploy the stack behind their identity provider and validate it with
   `preflight.py` / `validate.sh` / smoke tests;
2. create tasks from known controlled scenarios (or, optionally, from labelled
   GitHub issues with `ac:<maker-checker-pack>` labels; inbound ticket intake
   only, with no GitHub comments/merge/close automation), run real
   Codex/Claude turns under the execution guard and P0–P3 context, and obtain
   independent verification/acceptance evidence;
3. route corrections and final acceptance through an explicit **maker-checker**
   approval duty where configured (creator cannot self-approve), including
   optional **quorum** (`requiredApprovals` 1–5; `dual-approval` needs two
   distinct approvers; duplicate actor denied; veto finalizes immediately) and
   OIDC **role groups** (`role:approver`, `role:<project>:approver`) or the
   `AC_APPROVER_SUBJECTS` fallback when using the shipped Keycloak stack;
4. inspect audit manifests/evidence (`Q6`/Q10/audit export), with
   read-only SOP progress (stage rail S00–S80 from Q9) and evidence-bundle
   acceptance visibility in the task workspace, optionally push signed export
   bundles to a SIEM/archive on the operator schedule, and read project-level
   readiness/metrics without mutating state;
5. operate, back up, restore and exit or roll back with documented runbooks.

The pilot does **not** prove GA readiness, enterprise scale, multi-tenant
isolation, certified security/compliance or autonomous unattended coding.

## Deployment and readiness

Run these commands from the repository root after preparing the site
configuration, certificates and secrets.

```bash
python3 deploy/scripts/preflight.py
deploy/scripts/validate.sh --build
```

Start the stack using the [deployment guide](../../deploy/README.md#3-quick-start-production).
Then use [pilot_check.py](../../scripts/pilot_check.py) to check coordinator
health, scenario packs, nodes and the project overview. The [collection guide](SUCCESS-METRICS.md)
includes a Compose command for a coordinator with no published port and the
operator flags for trusted identity.

Store credentials and pilot records outside version control. Protect readiness
JSON, exports and logs under the pilot's retention policy. They can contain
user identities, project names, task descriptions and approval records.
