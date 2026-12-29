#!/usr/bin/env node
/*
 * Dev-only repro/verification helper for coordinator read concurrency.
 *
 * Starts the UI fixture with its real ThreadingHTTPServer (no app.handle
 * serialization), then fires parallel read GETs through the real web proxy.
 * Fails on any non-200 response, network failure or fixture traceback.
 */

import { UI_ARTIFACTS, environmentInfo, relPath, startFixture, writeJson } from "./lib/harness.mjs";
import path from "node:path";

const ARGS = process.argv.slice(2);
// Keep default concurrency at 5 so the Python web proxy's default listen
// backlog does not itself cause client-side "fetch failed" noise; this is the
// same page/detail concurrency seen during browser capture. Use
// AC_STRESS_CONCURRENCY to raise it experimentally.
const ROUNDS = Number(process.env.AC_STRESS_ROUNDS || (ARGS.includes("--long") ? 120 : 60));
const CONCURRENCY = Number(process.env.AC_STRESS_CONCURRENCY || 5);
const fixture = await startFixture();
const state = fixture.state;
const headers = { ...state.actors.carol.headers, Accept: "application/json" };
const paths = [
  "/api/v1/tasks/task-5",
  "/api/v1/tasks/task-6",
  "/api/v1/tasks/task-7",
  "/api/v1/tasks/task-4",
  "/api/v1/projects/P9/overview",
  "/api/v1/tasks?projectId=P9&limit=50",
  "/api/v1/projects/P9/nodes",
  "/identity",
];
const failures = [];
const statuses = {};
let total = 0;
try {
  for (let round = 0; round < ROUNDS; round += 1) {
    await Promise.all(
      Array.from({ length: CONCURRENCY }, async (_, index) => {
        const target = paths[(round + index) % paths.length];
        total += 1;
        try {
          const response = await fetch(state.webUrl + target, { headers });
          const body = await response.text();
          statuses[response.status] = (statuses[response.status] || 0) + 1;
          if (response.status !== 200) {
            failures.push({ round, target, status: response.status, body: body.slice(0, 240) });
          }
        } catch (error) {
          failures.push({ round, target, error: String(error) });
        }
      })
    );
  }
  const log = await fixture.log();
  const traceback = /InterfaceError|Traceback|ERROR/.test(log);
  const result = {
    schemaVersion: "1",
    kind: "coordinator-read-concurrency-stress",
    generatedAt: new Date().toISOString(),
    mode: "real-threaded-no-serialization",
    fixtureSerializationDisabled: true,
    rounds: ROUNDS,
    concurrency: CONCURRENCY,
    requests: total,
    statuses,
    failures: failures.slice(0, 20),
    failureCount: failures.length,
    http500Count: failures.filter((f) => f.status === 500).length,
    fixtureLogTraceback: traceback,
    environment: environmentInfo(),
  };
  const outPath = path.join(UI_ARTIFACTS, "concurrency-stress.json");
  await writeJson(outPath, result);
  console.log(
    `stressor: mode=${result.mode} requests=${total} statuses=${JSON.stringify(statuses)} failures=${result.failureCount} http500=${result.http500Count} traceback=${traceback}`
  );
  if (failures.length) console.log("first failures:", JSON.stringify(failures.slice(0, 5)));
  if (traceback) console.error("Coordinator error detected in the fixture log.");
  console.log(`report: ${relPath(outPath)}`);
  if (failures.length > 0 || traceback) process.exitCode = 1;
} finally {
  await fixture.stop();
}
