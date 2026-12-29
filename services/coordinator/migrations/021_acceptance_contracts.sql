CREATE TABLE IF NOT EXISTS acceptance_contracts (
    contract_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    goal_version TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    contract_digest TEXT NOT NULL,
    contract_json TEXT NOT NULL,
    policy_json TEXT NOT NULL,
    confirmed_json TEXT NOT NULL,
    method_json TEXT NOT NULL,
    context_digest TEXT NOT NULL,
    confirmed_by TEXT NOT NULL,
    confirmed_at TEXT NOT NULL,
    UNIQUE (task_id, goal_version),
    FOREIGN KEY (task_id, goal_version) REFERENCES goal_versions(task_id, version)
);

CREATE TABLE IF NOT EXISTS acceptance_lease_bindings (
    task_id TEXT PRIMARY KEY REFERENCES leases(task_id),
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    activation_ref TEXT NOT NULL UNIQUE,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verification_attempts (
    attempt_id TEXT PRIMARY KEY,
    contract_id TEXT NOT NULL REFERENCES acceptance_contracts(contract_id),
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    epoch INTEGER NOT NULL,
    attempt_no INTEGER NOT NULL CHECK (attempt_no > 0),
    plan_ref TEXT NOT NULL,
    verification_plan_digest TEXT NOT NULL,
    verification_plan_json TEXT NOT NULL,
    activation_ref TEXT NOT NULL,
    baseline_digest TEXT NOT NULL,
    candidate_digest TEXT NOT NULL,
    artifact_ref TEXT NOT NULL,
    workspace_rev TEXT NOT NULL,
    verifier_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('ACTIVE','CLOSED','VOID')),
    outcome TEXT CHECK (outcome IN ('PASS','FAIL','UNKNOWN')),
    bundle_id TEXT UNIQUE REFERENCES evidence_bundles(bundle_id),
    report_digest TEXT,
    report_json TEXT,
    started_at TEXT NOT NULL,
    deadline TEXT NOT NULL,
    ended_at TEXT,
    UNIQUE (run_id, attempt_no),
    CHECK (state <> 'CLOSED' OR
           (outcome IS NOT NULL AND bundle_id IS NOT NULL AND
            report_digest IS NOT NULL AND report_json IS NOT NULL AND ended_at IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_verification_active
    ON verification_attempts(run_id) WHERE state = 'ACTIVE';
CREATE INDEX IF NOT EXISTS ix_verification_deadline
    ON verification_attempts(state, deadline);
CREATE INDEX IF NOT EXISTS ix_verification_contract
    ON verification_attempts(contract_id, run_id, attempt_no);

CREATE TABLE IF NOT EXISTS verification_actions (
    action_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL REFERENCES verification_attempts(attempt_id),
    kind TEXT NOT NULL CHECK (kind IN ('REVERIFY','REWORK','REOPEN_FINAL')),
    actor TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('HUMAN','POLICY')),
    grant_digest TEXT NOT NULL,
    grant_json TEXT NOT NULL,
    command_id TEXT UNIQUE REFERENCES commands(command_id),
    approval_id TEXT UNIQUE REFERENCES approvals(approval_id),
    state TEXT NOT NULL CHECK (state IN ('PENDING','CLAIMED','CONSUMED','DONE','VOID','UNCERTAIN')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_verification_action
    ON verification_actions(attempt_id)
    WHERE state IN ('PENDING','CLAIMED','CONSUMED','UNCERTAIN');
CREATE INDEX IF NOT EXISTS ix_verification_actions
    ON verification_actions(attempt_id, kind, state);

CREATE TABLE IF NOT EXISTS acceptance_decision_details (
    decision_id TEXT PRIMARY KEY REFERENCES approval_decisions(decision_id),
    attempt_id TEXT NOT NULL REFERENCES verification_attempts(attempt_id),
    origin TEXT NOT NULL CHECK (origin IN ('HUMAN','POLICY')),
    authority_json TEXT NOT NULL,
    answers_json TEXT NOT NULL
);
