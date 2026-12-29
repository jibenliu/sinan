# Sinan documentation

Sinan lets you review a plan, run a tool in an isolated workspace and verify the result. Personal projects can use one account throughout. Team projects keep their configured approval rules.

## Start here

- [个人使用指南](personal-guide.md) covers a first task, results and changing tools.
- [General AI workspace](projects.md#starting-with-a-general-ai-workspace) covers adding any directory, including an empty folder, without choosing a language or test layout. Reviewed code tests can be added later; accepted results are mirrored first and can write back (with conflict paths and explicit retry). General code tasks also have a local, non-AI path planner.
- [接入代码项目](personal-guide.md#接入代码项目) walks through trusted Python and JavaScript projects on macOS. See the [Host protocol](projects.md#starting-with-code-checks) and [restricted tests](test-runners.md#restricted-starter-tests-on-macos).
- [个人工作台改进计划](personal-workbench.md) tracks usability, checks and CLI integration.

- [Local demo](../examples/demo/README.md) walks through one task with a development identity.
- [Web console](../clients/web/README.md) covers task creation, correction and review.
- [Projects and the local Host](projects.md) explains generic multi-project registration, the directory chooser, profile requirements, ACL and security boundaries.
- [Native apps](../native/README.md) describes the supported platforms and their limits.
- [Acceptance and delivery](acceptance.md) explains evidence, approval and what the exported files contain.
- [Single-developer workflow](solo-developer-workflow.md) explains auto-start without auto-accept and live guidance/interrupt during a run.
- [External multi-role delivery MVP](delivery-mvp.md) explains the separate local planning/learning loop, its change feedback and re-approval gate, the AI shadow requirement triage and capability registry, and read-only reuse of Sinan.
- [Materials and citations](materials.md) explains reference snapshots, Goal source refs and citation checks.
- [ANALYSIS_DOC delivery](analysis-doc.md) explains the analysis-only profile, its template checks and limits.
- [Delivery profiles](delivery-profiles.md) explains the versioned code/analysis delivery profiles, web loading and check registry.
- [Evidence artifacts](evidence-artifacts.md) explains the bounded Q10 evidence projection, content-addressed evidence artifacts and Q13 full-content retrieval.
- [Accepted task outputs](outputs.md) covers worker receipts, local verification and recovery after a lost response.
- [Workspace providers and development sessions](workspace-sessions.md) explains Git worktree sessions, auto planning and iteration limits.
- [Development sessions as coordinator objects](development-sessions.md) explains the session registry, server assignment, continuation rules and node reports.
- [Manual landing](landing.md) explains the read-only landing plan, readiness states, rescue recovery and manual PR/merge/cleanup steps.

## Operate a pilot

The supported containerized pilot scope is one project per node-runner container on one host, with human approval. For local multi-project work, the generic Host manages multiple directories on one workstation (see [Projects and the local Host](projects.md)). Plan a separate review for high availability, multiple remote tenants or automated approvals.

- [Deployment](../deploy/README.md) covers configuration, identity, backup and recovery.
- [Pilot kit](pilot/README.md), [operator checklist](pilot/PILOT-KIT.md) and [success metrics](pilot/SUCCESS-METRICS.md) describe what to validate in the target environment.
- [Coding agents](adapters.md) lists supported controls and limitations.
- [Assertion packs](assertion-packs.md) explains how to define and validate project checks.
- [Local test runners](test-runners.md) explains W0/W1 test assertions, local test files and history-preservation checks.

## Integrate and test

- [Coordinator](../services/coordinator/README.md), [node](../node/README.md) and [contracts](../contracts/README.md)
- [T42 timeline example](../examples/t42-target/README.md) and [expected behaviors](../quality/fixtures/t42/acceptance/README.md)
- [Browser checks](../quality/ui/README.md) and [isolated pilot exercises](../quality/acceptance/pilot/README.md)

Run `python3 scripts/check_docs_status.py --check` from the repository root to check the documentation. Keep project settings, model credentials, backups and generated evidence outside distributed source files.
