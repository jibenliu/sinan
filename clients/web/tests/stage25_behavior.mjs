/*
 * Stage 25: agent-generated goal contract draft response -> Goal mapping.
 * Pure module checks; the CLI invocation itself is covered by Python tests.
 */
import assert from "node:assert/strict";
import { applyCompilerResult, preflight } from "../console/core/goal.js";

const raw = {
  schemaVersion: "1",
  compilerVersion: "agent-draft:codex/1.0",
  policy: "CANDIDATES_ONLY_REQUIRES_CONFIRMATION",
  requiresConfirmation: true,
  inputDigest: "sha256:" + "a".repeat(64),
  generatedAt: "2026-12-27T00:00:00Z",
  clauses: [
    { candidateId: "cand-1", kind: "ALLOW", polarity: "ALLOW", subject: "DEVELOPMENT", statement: "x", objectRef: "path:web/index.html", conditions: ["only inside the isolated workspace"], source: { kind: "EXPLICIT", quote: "path:web/index.html", start: null, end: null, derivedFrom: [] }, confidence: "HIGH", requiresConfirmation: true, rationale: "draft" },
    { candidateId: "cand-2", kind: "DENY", polarity: "DENY", subject: "DEVELOPMENT", statement: "y", objectRef: "path:ac/store.py", conditions: [], source: { kind: "EXPLICIT", quote: "path:ac/store.py", start: null, end: null, derivedFrom: [] }, confidence: "HIGH", requiresConfirmation: true, rationale: "draft" },
    { candidateId: "cand-ac-1", kind: "ACCEPTANCE_REF", polarity: "REQUIRE", subject: "UNKNOWN", statement: "AC01", objectRef: null, conditions: [], source: { kind: "EXPLICIT", quote: "AC01", start: null, end: null, derivedFrom: [] }, confidence: "HIGH", requiresConfirmation: true, rationale: "draft" },
  ],
  unresolvedQuestions: [],
  warnings: ["AGENT_ASSUMPTION: login page is web/index.html"],
  suggestedGoal: {
    instructionRef: "只修改 web/index.html 的登录页文案；禁止修改 ac/store.py；通过 AC01 验证。",
    allow: [{ clauseId: "C-ALLOW-1", sourceRef: "agent-draft:codex#allow:1", subject: "DEVELOPMENT", polarity: "ALLOW", objectRef: "path:web/index.html", action: "write", phase: "IMPLEMENT", conditions: ["only inside the isolated workspace", "only paths explicitly allowed by the reviewed agent draft"], exceptions: [] }],
    deny: [{ clauseId: "C-DENY-1", sourceRef: "agent-draft:codex#deny:1", subject: "DEVELOPMENT", polarity: "DENY", objectRef: "path:ac/store.py", action: "write", phase: "IMPLEMENT", conditions: [], exceptions: [] }],
    acceptanceRefs: ["AC01"],
    sourceRefs: [{ ref: "requirement", locator: "chars:0-20" }],
  },
  agentDraft: { harness: "codex", assumptions: ["login page is web/index.html"] },
};

const mapped = applyCompilerResult(raw, { requirement: "只修改 web/index.html；禁止修改 ac/store.py；通过 AC01 验证。", actor: "actor:U7" });
assert.equal(mapped.ok, true);
assert.equal(mapped.goal.instructionRef, raw.suggestedGoal.instructionRef);
assert.deepEqual(mapped.goal.acceptanceRefs, ["AC01"]);
assert.deepEqual(mapped.goal.allow.map((c) => c.objectRef), ["path:web/index.html"]);
assert.deepEqual(mapped.goal.deny.map((c) => c.objectRef), ["path:ac/store.py"]);
assert.equal(mapped.goal.allow[0].confirmedBy, "actor:U7");
assert.deepEqual(mapped.questions, []);
assert.equal(mapped.warnings.length, 1);

const draft = {
  requirement: mapped.goal.instructionRef,
  goal: mapped.goal,
  requirements: mapped.requirements,
  acceptanceCandidates: mapped.acceptanceCandidates,
  compilerCandidates: mapped.compilerCandidates,
  questions: mapped.questions,
  warnings: mapped.warnings,
  compiler: mapped.compiler,
};
const pf = preflight(draft, {});
assert.equal(pf.ok, true, JSON.stringify(pf.errors));
assert.equal(pf.errors.length, 0);

console.log("stage25 behavior: 4 checks passed");
