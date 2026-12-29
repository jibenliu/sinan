import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { REPO_ROOT, assert, runSync } from "./harness.mjs";

const runtime = "node/core/application/runtime.py";
const commands = "node/core/application/approval_commands.py";
const tests = [
  "test_return_after_a1_correct_same_run_uses_final_binding",
  "test_return_reason_guidance_prompt_and_redaction",
].map((name) => `node.tests.test_approval_reason_guidance.ApprovalReasonNodeRuntimeTests.${name}`);

const digest = (bytes) => crypto.createHash("sha256").update(bytes).digest("hex");

export function verifyNodeReturn() {
  const result = runSync("python3", ["-m", "unittest", "-v", ...tests], { timeoutMs: 30000 });
  assert(
    result.status === 0 && result.stderr.includes(`Ran ${tests.length} tests in `) && /^OK$/m.test(result.stderr),
    `Current node RETURN regression failed or skipped: ${result.error || result.stderr.slice(-1800)}`
  );
  return {
    current: Object.fromEntries([runtime, commands].map((file) => [file, digest(fs.readFileSync(path.join(REPO_ROOT, file)))])),
    passed: tests,
  };
}
