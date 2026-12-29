import { el } from "./dom.js";

export async function previewRequirements(bridge, instruction, checks) {
  const response = await bridge.api("/v1/requirement-checks", {
    method: "POST", body: { instruction, checks },
  });
  const plan = response?.plan;
  if (!/^[a-f0-9]{64}$/.test(plan?.digest || "") || plan.checks?.fingerprint !== checks.fingerprint) {
    throw new Error("Invalid preview");
  }
  return plan;
}

export function previewErrorKey(error) {
  return error?.code === "INVALID_REQUIREMENT_EXAMPLES" || error?.status === 400 ? "reviewInvalid" : "reviewUnavailable";
}

export function planReceipt(plan) {
  return { ref: "requirement-checks:" + plan.digest, locator: "code" };
}

// Names only suggest related tests. A status belongs exclusively to an
// explicitly bound example observed by the independent verifier.
export function requirementReview(t, plan, instruction, preview) {
  const lines = String(instruction || "").trim().split("\n");
  const rows = plan.topics || [];
  const examples = plan.exampleLines || [];
  const modules = plan.checks?.modules || [];
  const total = modules.length ? modules.reduce((sum, m) => sum + m.caseCount, 0) : plan.caseCount;
  const verdict = (status) => t(({ PASS: "reviewPass", FAIL: "reviewFail" })[status] || "reviewUnknown");
  const panel = el("section", { className: "ac-requirements", attrs: { "data-requirement-review": preview ? "preview" : "result" } }, [
    el("h4", { text: t("reviewTitle", { count: total }) }),
  ]);
  if (modules.length) {
    panel.append(el("ul", { className: "ac-example-list" }, modules.map((module, index) => {
      const row = plan.results?.modules?.[index];
      const reason = t("reviewImpact_" + (plan.impact?.[index] || "precaution"));
      return el("li", { attrs: { "data-module-result": row?.status || "pending" } }, [
        el("code", { text: module.source }),
        el("span", { text: t("reviewModule", { reason, count: module.caseCount }) }),
        !preview && el("strong", { text: row ? t("reviewModuleResult", {
          count: row.changed, before: verdict(row.baseline), after: verdict(row.candidate),
        }) : t("reviewPending") }),
      ]);
    })), el("p", { className: "ac-hint", text: t("reviewImpactHint") }));
  }
  if (examples.length) {
    panel.append(el("p", { text: t(preview ? "reviewExamples" : "reviewResults") }));
    const results = plan.results;
    panel.append(el("ol", { className: "ac-example-list" }, examples.map((number, i) => {
      const before = results?.baseline?.[i];
      const after = results?.candidate?.[i];
      const status = results ? t("reviewBeforeAfter", { before: verdict(before), after: verdict(after) }) : t("reviewPending");
      return el("li", { attrs: { "data-example-result": after || "pending" } }, [
        el("code", { text: lines[number - 1]?.trim() || t("reviewExampleNumber", { number: i + 1 }) }),
        !preview && el("strong", { text: status }),
      ]);
    })));
  }
  if (plan.unboundExamples) panel.append(el("p", { className: "ac-inline-note",
    text: t("reviewUnbound", { count: plan.unboundExamples }) }));
  if (plan.integerLimits?.length) {
    const values = plan.integerLimits.map((n) => [n - 1, n, n + 1].join(" / ")).join(" · ");
    panel.append(el("p", { text: t("reviewThresholds", { values }) }));
  }
  const relatedLabel = (topic, count) => {
    const passed = plan.results?.relatedPass?.[topic];
    if (!count) return t("reviewManual");
    return Number.isInteger(passed) ? t("reviewTestPass", { count, passed }) : t("reviewRelated", { count });
  };
  const gaps = rows.filter((row) => !row.related).length;
  const notes = el("details", { className: "ac-review-notes", attrs: { open: preview } }, [
    el("summary", { text: gaps ? t("reviewGaps", { count: gaps }) : t("reviewAllRelated") }),
    el("p", { className: "ac-hint", text: t("reviewHint") }),
  ]);
  for (const requested of [true, false]) {
    const group = rows.filter((row) => row.requested === requested);
    if (!group.length) continue;
    notes.append(el("strong", { text: t(requested ? "reviewRequested" : "reviewSuggested") }),
      el("ul", {}, group.map(({ topic, related }) => el("li", {}, [
        el("span", { text: t("reviewTopic_" + topic) }),
        el("span", { className: "ac-hint", text: relatedLabel(topic, related) }),
      ]))));
  }
  panel.append(notes);
  return panel;
}
