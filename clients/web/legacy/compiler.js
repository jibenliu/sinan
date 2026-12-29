// Compile and apply candidates to the legacy revision form.
const createLegacyCompiler = ({ common, goal, client, navigation, notices, onRevisionEdited }) => {
  const { $, summaryItem, makeBadge, isPlainObject, log } = common;
  const {
    GOAL_COMPILER_MAX_REQUIREMENT, compilerBoundText, GOAL_COMPILER_MAX_REFS,
    normalizeGoalCompilerResponse, GOAL_COMPILER_DRAFT_CONDITIONS,
  } = goal;
  const { actor, api } = client;
  const { getCurrentTask } = navigation;
  const { updateRevisionHint } = notices;

  let goalCompilerResult = null;
  let goalCompilerBaseGoal = null;
  let goalCompilerRequirement = "";
  let goalCompilerRequestInFlight = false;
  let goalCompilerRequirementBaseline = null;
  let goalCompilerRequestSeq = 0;
  let goalCompilerCheckboxes = new Map();

  function updateGoalCompilerCharCount() {
    const input = $("goalCompilerRequirement");
    const counter = $("goalCompilerCharCount");
    if (!counter || !input) return;
    counter.textContent = `${input.value.length} / ${GOAL_COMPILER_MAX_REQUIREMENT}`;
  }

  function setGoalCompilerError(message, kind = "error") {
    const alertEl = $("goalCompilerAlert");
    if (!alertEl) return;
    alertEl.hidden = false;
    alertEl.className = `alert ${kind === "validation" ? "warning" : "error"}`;
    alertEl.textContent = message;
    alertEl.dataset.kind = kind;
  }

  function clearGoalCompilerError() {
    const alertEl = $("goalCompilerAlert");
    if (!alertEl) return;
    alertEl.hidden = true;
    alertEl.className = "alert error";
    alertEl.textContent = "";
    alertEl.dataset.kind = "";
  }

  function setGoalCompilerApplyNotice(kind, message) {
    const notice = $("goalCompilerApplyNotice");
    if (!notice) return;
    notice.hidden = false;
    notice.className = `alert ${kind === "warning" ? "warning" : "success"}`;
    notice.textContent = message;
    notice.dataset.kind = kind;
  }

  function clearGoalCompilerApplyNotice() {
    const notice = $("goalCompilerApplyNotice");
    if (!notice) return;
    notice.hidden = true;
    notice.className = "alert success";
    notice.textContent = "";
    notice.dataset.kind = "";
  }

  function goalCompilerActor() {
    return actor() || "actor:unknown";
  }

  function resetGoalCompilerState() {
    goalCompilerRequestSeq += 1;
    goalCompilerRequestInFlight = false;
    goalCompilerResult = null;
    goalCompilerBaseGoal = null;
    goalCompilerRequirement = "";
    goalCompilerRequirementBaseline = null;
    const input = $("goalCompilerRequirement");
    if (input) input.value = "";
    updateGoalCompilerCharCount();
    clearGoalCompilerError();
    clearGoalCompilerApplyNotice();
    const button = $("compileGoalButton");
    if (button) {
      button.disabled = false;
      button.textContent = "Compile candidates";
    }
    renderGoalCompilerResults();
  }

  function goalCompilerClauseFields(clause) {
    const fields = document.createElement("div");
    fields.className = "compiler-clause-fields";
    fields.append(
      summaryItem("candidateId", clause.candidateId),
      summaryItem("kind", clause.kind),
      summaryItem("polarity", clause.polarity),
      summaryItem("subject", clause.subject),
      summaryItem(
        "objectRef",
        clause.objectRef || "— (not path-bindable; skipped when applying)"
      ),
      summaryItem("confidence", clause.confidence),
      summaryItem(
        "source",
        clause.source.kind === "EXPLICIT" ? "Explicit" : clause.source.kind === "IMPLIED" ? "Implied" : clause.source.kind
      ),
      summaryItem(
        "span",
        clause.source.start !== null && clause.source.end !== null
          ? `${clause.source.start}–${clause.source.end}`
          : "—"
      ),
      summaryItem("statement", clause.statement || "—"),
      summaryItem("conditions", clause.conditions.length ? clause.conditions.join("; ") : "none"),
      summaryItem("source quote", clause.source.quote || "—"),
      summaryItem(
        "derivedFrom",
        clause.source.derivedFrom.length ? clause.source.derivedFrom.join(", ") : "—"
      ),
      summaryItem("rationale", clause.rationale || "—"),
      summaryItem("requiresConfirmation", clause.requiresConfirmation ? "true" : "false")
    );
    return fields;
  }

  function renderGoalCompilerResults() {
    const resultsEl = $("goalCompilerResults");
    const badgesEl = $("goalCompilerBadges");
    const summaryEl = $("goalCompilerSummary");
    const warningsEl = $("goalCompilerWarnings");
    const questionsEl = $("goalCompilerQuestions");
    const clausesEl = $("goalCompilerClauses");
    const suggestedEl = $("goalCompilerSuggested");
    const suggestedSummaryEl = $("goalCompilerSuggestedSummary");
    const policyBannerEl = $("goalCompilerPolicyBanner");
    const applyButton = $("applySelectedClausesButton");
    const loadSuggestedButton = $("loadSuggestedGoalButton");
    goalCompilerCheckboxes = new Map();
    if (badgesEl) badgesEl.replaceChildren();
    if (summaryEl) summaryEl.replaceChildren();
    if (warningsEl) {
      warningsEl.hidden = true;
      warningsEl.replaceChildren();
    }
    if (questionsEl) questionsEl.replaceChildren();
    if (clausesEl) clausesEl.replaceChildren();
    if (suggestedEl) suggestedEl.hidden = true;
    if (suggestedSummaryEl) suggestedSummaryEl.replaceChildren();
    if (policyBannerEl) {
      policyBannerEl.hidden = true;
      policyBannerEl.textContent = "";
    }
    if (!goalCompilerResult) {
      if (resultsEl) resultsEl.hidden = true;
      if (applyButton) applyButton.disabled = true;
      if (loadSuggestedButton) loadSuggestedButton.disabled = true;
      return;
    }
    if (resultsEl) resultsEl.hidden = false;
    const result = goalCompilerResult;
    const explicitCount = result.clauses.filter(
      (clause) => clause.source.kind === "EXPLICIT"
    ).length;
    const impliedCount = result.clauses.filter(
      (clause) => clause.source.kind === "IMPLIED"
    ).length;
    const bindableCount = result.clauses.filter(
      (clause) => clause.bindable
    ).length;
    const suggestedValid = Boolean(
      result.suggestedPresent && result.suggestedGoal && !result.suggestedError
    );
    if (policyBannerEl) {
      policyBannerEl.hidden = false;
      policyBannerEl.className = "alert pending";
      policyBannerEl.textContent = `Candidates only — requires confirmation (policy ${result.policy}). This remains a candidate draft only; nothing is applied or submitted until you confirm and submit P3.`;
    }
    if (badgesEl) {
      badgesEl.appendChild(
        makeBadge(`compiler ${result.compilerVersion}`, "badge muted")
      );
      badgesEl.appendChild(
        makeBadge(`clauses: ${result.clauses.length}`, "badge goal")
      );
      badgesEl.appendChild(
        makeBadge(`explicit: ${explicitCount}`, "badge muted")
      );
      badgesEl.appendChild(
        makeBadge(`implied: ${impliedCount}`, "badge muted")
      );
      if (result.unresolvedQuestions.length) {
        badgesEl.appendChild(
          makeBadge(
            `unresolved questions: ${result.unresolvedQuestions.length}`,
            "badge pending"
          )
        );
      }
      if (result.warnings.length) {
        badgesEl.appendChild(
          makeBadge(`warnings: ${result.warnings.length}`, "badge phase warn")
        );
      }
      badgesEl.appendChild(
        suggestedValid
          ? makeBadge("suggestedGoal available", "badge goal")
          : makeBadge(
              result.suggestedPresent
                ? "suggestedGoal invalid"
                : "no suggestedGoal",
              "badge muted"
            )
      );
    }
    if (summaryEl) {
      summaryEl.append(
        summaryItem("schemaVersion", result.schemaVersion),
        summaryItem("compilerVersion", result.compilerVersion),
        summaryItem("inputDigest", result.inputDigest),
        summaryItem("generatedAt", result.generatedAt),
        summaryItem("policy", result.policy),
        summaryItem("requiresConfirmation", "true"),
        summaryItem("clauses", String(result.clauses.length)),
        summaryItem(
          "unresolvedQuestions",
          String(result.unresolvedQuestions.length)
        ),
        summaryItem("warnings", String(result.warnings.length)),
        summaryItem("suggestedGoal", suggestedValid ? "available" : "unavailable"),
        summaryItem("requirementChars", String(goalCompilerRequirement.length))
      );
    }
    if (warningsEl && result.warnings.length) {
      warningsEl.hidden = false;
      const title = document.createElement("strong");
      title.textContent = "Compiler warnings";
      const list = document.createElement("ul");
      for (const warning of result.warnings) {
        const item = document.createElement("li");
        item.textContent = warning;
        list.appendChild(item);
      }
      warningsEl.append(title, list);
    }
    if (questionsEl) {
      const heading = document.createElement("h4");
      heading.textContent = `Unresolved questions (${result.unresolvedQuestions.length})`;
      questionsEl.appendChild(heading);
      if (!result.unresolvedQuestions.length) {
        const empty = document.createElement("p");
        empty.className = "hint";
        empty.textContent = "No unresolved questions.";
        questionsEl.appendChild(empty);
      } else {
        const note = document.createElement("p");
        note.className = "callout warning";
        note.textContent =
          "Unresolved questions do not block drafting; review and edit the draft before submitting P3.";
        questionsEl.appendChild(note);
        for (const question of result.unresolvedQuestions) {
          const row = document.createElement("div");
          row.className = "compiler-question";
          row.dataset.questionId = question.questionId;
          const main = document.createElement("div");
          main.textContent = `${question.questionId}: ${
            question.question || "—"
          }`;
          row.appendChild(main);
          if (question.reason) {
            const reason = document.createElement("small");
            reason.textContent = `reason: ${question.reason}`;
            row.appendChild(reason);
          }
          if (question.relatedCandidateIds.length) {
            const related = document.createElement("small");
            related.textContent = `related: ${question.relatedCandidateIds.join(
              ", "
            )}`;
            row.appendChild(related);
          }
          questionsEl.appendChild(row);
        }
      }
    }
    if (clausesEl) {
      const heading = document.createElement("h4");
      heading.textContent = `Candidate clauses (${result.clauses.length})`;
      clausesEl.appendChild(heading);
      if (!result.clauses.length) {
        const empty = document.createElement("p");
        empty.className = "hint";
        empty.textContent =
          "No candidate clauses were produced. Manual contract required; review the requirement and edit the Goal JSON manually.";
        clausesEl.appendChild(empty);
      }
      for (const clause of result.clauses) {
        const row = document.createElement("div");
        row.className = "compiler-clause";
        row.dataset.candidateId = clause.candidateId;
        row.dataset.kind = clause.kind;
        row.dataset.polarity = clause.polarity;
        row.dataset.bindable = clause.bindable ? "true" : "false";
        const head = document.createElement("div");
        head.className = "compiler-clause-head";
        if (clause.selectable) {
          const label = document.createElement("label");
          const checkbox = document.createElement("input");
          checkbox.type = "checkbox";
          checkbox.className = "compiler-clause-select";
          checkbox.dataset.candidateId = clause.candidateId;
          checkbox.checked = clause.bindable;
          checkbox.disabled = !clause.bindable;
          checkbox.addEventListener("change", () => {
            if (getCurrentTask()) updateRevisionHint(getCurrentTask());
          });
          goalCompilerCheckboxes.set(clause.candidateId, checkbox);
          label.appendChild(checkbox);
          const selectText = document.createElement("span");
          selectText.textContent = clause.bindable
            ? "Select clause"
            : "Select (needs binding)";
          label.appendChild(selectText);
          head.appendChild(label);
        } else {
          const info = makeBadge("informational only", "badge muted");
          head.appendChild(info);
        }
        head.appendChild(makeBadge(clause.kind, "badge goal"));
        head.appendChild(makeBadge(clause.polarity, "badge muted"));
        head.appendChild(makeBadge(clause.subject, "badge muted"));
        head.appendChild(makeBadge(`confidence ${clause.confidence}`, "badge muted"));
        head.appendChild(
          makeBadge(
            clause.source.kind === "IMPLIED" ? "Implied" : "Explicit",
            clause.source.kind === "IMPLIED" ? "badge pending" : "badge muted"
          )
        );
        if (clause.bindable) {
          head.appendChild(makeBadge("bindable path", "badge muted"));
        } else if (clause.selectable) {
          head.appendChild(
            makeBadge("needs path binding", "badge phase warn")
          );
        }
        row.appendChild(head);
        row.appendChild(goalCompilerClauseFields(clause));
        clausesEl.appendChild(row);
      }
    }
    if (suggestedEl) {
      if (result.suggestedPresent) {
        suggestedEl.hidden = false;
        if (suggestedSummaryEl) {
          suggestedSummaryEl.replaceChildren();
          if (!suggestedValid) {
            const error = document.createElement("p");
            error.className = "callout warning";
            error.textContent = `Suggested goal draft is unavailable: ${
              result.suggestedError || "invalid suggestedGoal"
            }. No draft can be loaded; apply selected clauses or edit the Goal JSON manually.`;
            suggestedSummaryEl.appendChild(error);
          } else {
            const goal = result.suggestedGoal;
            const allowCount = Array.isArray(goal.allow) ? goal.allow.length : 0;
            const denyCount = Array.isArray(goal.deny) ? goal.deny.length : 0;
            const acceptanceRefs = Array.isArray(goal.acceptanceRefs)
              ? goal.acceptanceRefs
              : [];
            const sourceRefs = Array.isArray(goal.sourceRefs)
              ? goal.sourceRefs
              : [];
            suggestedSummaryEl.append(
              summaryItem(
                "instructionRef",
                compilerBoundText(goal.instructionRef, 256).text || "—"
              ),
              summaryItem("allow", String(allowCount)),
              summaryItem("deny", String(denyCount)),
              summaryItem(
                "acceptanceRefs",
                acceptanceRefs.length
                  ? acceptanceRefs
                      .slice(0, 8)
                      .map((ref) => compilerBoundText(ref, 64).text)
                      .join(", ")
                  : "none"
              ),
              summaryItem("sourceRefs", String(sourceRefs.length)),
              summaryItem(
                "confirmedBy",
                goalCompilerActor() || "—"
              ),
              summaryItem(
                "suggestedGoal",
                "complete P3 draft; advisory until you load, review and submit P3"
              )
            );
          }
        }
      } else {
        suggestedEl.hidden = true;
      }
    }
    if (applyButton) {
      applyButton.disabled =
        goalCompilerRequestInFlight || bindableCount === 0;
    }
    if (loadSuggestedButton) {
      loadSuggestedButton.disabled =
        goalCompilerRequestInFlight || !suggestedValid;
    }
    if (policyBannerEl && suggestedValid) {
      // no-op: banner already rendered above
    }
    const compileButton = $("compileGoalButton");
    if (compileButton) {
      compileButton.disabled = goalCompilerRequestInFlight;
      compileButton.textContent = goalCompilerRequestInFlight
        ? "Compiling…"
        : "Compile candidates";
    }
  }

  function validateGoalCompilerRequirement(raw) {
    const requirement = String(raw || "").trim();
    if (!requirement) {
      return {
        requirement,
        error:
          "Enter a non-empty requirement before compiling candidates; whitespace-only text is not sent.",
      };
    }
    if (requirement.includes("\u0000")) {
      return {
        requirement,
        error: "Requirement must not contain NUL characters.",
      };
    }
    if (requirement.length > GOAL_COMPILER_MAX_REQUIREMENT) {
      return {
        requirement,
        error: `Requirement is too long: ${requirement.length} characters after trimming (max ${GOAL_COMPILER_MAX_REQUIREMENT}).`,
      };
    }
    return { requirement, error: "" };
  }

  function goalCompilerRefsFromBase(baseGoal) {
    const refs = baseGoal && baseGoal.acceptanceRefs;
    if (!Array.isArray(refs) || !refs.length || refs.length > GOAL_COMPILER_MAX_REFS) {
      return null;
    }
    const values = [];
    for (const ref of refs) {
      if (typeof ref === "string" && ref.trim()) {
        values.push(ref);
      } else if (
        isPlainObject(ref) &&
        typeof ref.ref === "string" &&
        ref.ref.trim()
      ) {
        values.push(ref.ref);
      } else {
        return null;
      }
    }
    return values;
  }

  function goalCompilerSourceRefsFromBase(baseGoal) {
    const refs = baseGoal && baseGoal.sourceRefs;
    if (!Array.isArray(refs) || !refs.length || refs.length > GOAL_COMPILER_MAX_REFS) {
      return null;
    }
    const values = [];
    for (const ref of refs) {
      if (typeof ref === "string" && ref.trim()) {
        values.push(ref);
      } else if (
        isPlainObject(ref) &&
        typeof ref.ref === "string" &&
        ref.ref.trim()
      ) {
        values.push(ref.ref);
      } else {
        return null;
      }
    }
    return values;
  }

  function readGoalCompilerBaseGoal() {
    const raw = $("reviseGoal")?.value || "";
    try {
      const parsed = JSON.parse(raw);
      if (!isPlainObject(parsed)) {
        return { goal: null, error: "Goal JSON must be an object." };
      }
      return { goal: parsed, error: "" };
    } catch (error) {
      return { goal: null, error: `Goal JSON is invalid: ${error.message}` };
    }
  }

  function goalCompilerErrorMessage(error) {
    const status = error?.status;
    const code = error?.code || "";
    const message = error?.message || "request failed";
    if (code === "INVALID_REQUEST" || status === 400) {
      return `Goal compiler rejected the request (INVALID_REQUEST): ${message}. Fix the requirement or base Goal and retry.`;
    }
    if (code === "UNAUTHENTICATED" || status === 401) {
      return `Not authenticated for Goal compiler (UNAUTHENTICATED): ${message}. Nothing was changed.`;
    }
    if (code === "NODE_FORBIDDEN") {
      return `Goal compiler rejects node credentials (NODE_FORBIDDEN): ${message}. Nothing was changed.`;
    }
    if (code === "FORBIDDEN" || status === 403) {
      return `Goal compiler is unavailable or forbidden (FORBIDDEN): ${message}. In trusted deployments the web and edge allowlist must expose POST /api/v1/goals/compile; the task has not changed.`;
    }
    if (code === "REQUEST_TOO_LARGE" || status === 413) {
      return `Goal compiler request is too large (REQUEST_TOO_LARGE): ${message}. Shorten the requirement or base Goal and retry.`;
    }
    if (code === "NOT_FOUND" || status === 404) {
      return `Goal compiler is unavailable on this deployment (HTTP 404${
        code ? ` ${code}` : ""
      }): ${message}. The route may be missing or legacy and the coordinator may not yet expose POST /v1/goals/compile; the task has not changed.`;
    }
    if (code === "METHOD_NOT_ALLOWED" || status === 405) {
      return `Goal compiler route is not available (HTTP 405): ${message}. The task has not changed.`;
    }
    if (!status) {
      return `Goal compiler request failed: ${message}. Nothing was changed; retry when connected.`;
    }
    return `Goal compiler failed${code ? ` (${code})` : ""}: ${message}. Nothing was changed.`;
  }

  async function compileGoalCandidates() {
    if (goalCompilerRequestInFlight) return;
    if (!getCurrentTask()) {
      setGoalCompilerError("Load a task before compiling goal candidates.");
      return;
    }
    const { requirement, error: requirementError } =
      validateGoalCompilerRequirement($("goalCompilerRequirement")?.value || "");
    if (requirementError) {
      setGoalCompilerError(requirementError, "validation");
      clearGoalCompilerApplyNotice();
      return;
    }
    const base = readGoalCompilerBaseGoal();
    const baseGoal = base.goal;
    const acceptanceRefs = goalCompilerRefsFromBase(baseGoal);
    const sourceRefs = goalCompilerSourceRefsFromBase(baseGoal);
    const body = { requirement };
    if (baseGoal) body.baseGoal = baseGoal;
    if (acceptanceRefs) body.acceptanceRefs = acceptanceRefs;
    if (sourceRefs) body.sourceRefs = sourceRefs;
    const seq = ++goalCompilerRequestSeq;
    goalCompilerRequestInFlight = true;
    goalCompilerResult = null;
    goalCompilerBaseGoal = baseGoal;
    goalCompilerRequirement = requirement;
    clearGoalCompilerError();
    clearGoalCompilerApplyNotice();
    renderGoalCompilerResults();
    log(
      baseGoal
        ? "Compiling Goal candidates with the current Goal JSON as baseGoal…"
        : "Compiling Goal candidates without baseGoal (Goal JSON is not a valid object)…"
    );
    try {
      const response = await api("/v1/goals/compile", {
        method: "POST",
        body,
      });
      if (seq !== goalCompilerRequestSeq) return;
      const normalized = normalizeGoalCompilerResponse(response);
      if (normalized.status === "malformed") {
        goalCompilerResult = null;
        setGoalCompilerError(
          `Goal compiler returned malformed data (${normalized.reason}); no candidates were loaded. Nothing was changed.`
        );
        log(
          `Goal compiler failed: malformed response (${normalized.reason}).`
        );
        return;
      }
      goalCompilerResult = normalized.preview;
      const clauseCount = goalCompilerResult.clauses.length;
      const questionCount = goalCompilerResult.unresolvedQuestions.length;
      log(
        `Goal compiler returned ${clauseCount} candidate clause(s), ${questionCount} unresolved question(s); suggestedGoal ${
          goalCompilerResult.suggestedPresent
            ? goalCompilerResult.suggestedError
              ? "invalid"
              : "available"
            : "not available"
        }.`
      );
    } catch (error) {
      if (seq !== goalCompilerRequestSeq) return;
      goalCompilerResult = null;
      const message = goalCompilerErrorMessage(error);
      setGoalCompilerError(message);
      log(`Goal compiler failed: ${message}`);
    } finally {
      if (seq === goalCompilerRequestSeq) {
        goalCompilerRequestInFlight = false;
        renderGoalCompilerResults();
      }
    }
  }

  function suggestedGoalDraft() {
    if (!goalCompilerResult || !goalCompilerResult.suggestedPresent) {
      return { goal: null, error: "suggestedGoal is not present" };
    }
    if (goalCompilerResult.suggestedError || !goalCompilerResult.suggestedGoal) {
      return {
        goal: null,
        error:
          goalCompilerResult.suggestedError || "suggestedGoal is invalid",
      };
    }
    try {
      const clone = JSON.parse(JSON.stringify(goalCompilerResult.suggestedGoal));
      delete clone.digest;
      return { goal: clone, error: "" };
    } catch (error) {
      return { goal: null, error: `suggestedGoal is not JSON-serializable: ${error.message}` };
    }
  }

  function loadSuggestedGoalIntoEditor() {
    if (goalCompilerRequestInFlight) return;
    if (!goalCompilerResult) {
      setGoalCompilerError(
        "Compile candidates before loading a suggested draft; nothing was changed."
      );
      return;
    }
    const draft = suggestedGoalDraft();
    if (!draft.goal) {
      setGoalCompilerError(
        `Suggested goal draft cannot be loaded (${draft.error}). The Goal JSON editor was not changed; nothing was submitted.`
      );
      clearGoalCompilerApplyNotice();
      return;
    }
    const editor = $("reviseGoal");
    if (!editor) {
      setGoalCompilerError("Goal JSON editor is unavailable; nothing was changed.");
      return;
    }
    editor.value = JSON.stringify(draft.goal, null, 2);
    onRevisionEdited();
    updateRevisionHint(getCurrentTask());
    clearGoalCompilerError();
    const unresolved = goalCompilerResult.unresolvedQuestions.length;
    const message =
      "Loaded suggested Goal draft into the Goal JSON editor. Nothing has been submitted; review/edit it and click Revise goal (P3) to submit." +
      (unresolved
        ? ` Unresolved questions remain (${unresolved}); review and edit before submitting.`
        : "");
    setGoalCompilerApplyNotice(unresolved ? "warning" : "success", message);
    log("Loaded suggested Goal draft into the P3 editor (not submitted).");
  }

  function goalCompilerClauseEntry(clause, acceptanceRef) {
    const start = clause.source.start;
    const end = clause.source.end;
    const subject = ["DEVELOPMENT", "RUNTIME", "AGENT", "USER"].includes(
      clause.subject
    )
      ? clause.subject
      : "DEVELOPMENT";
    const polarity = clause.kind === "DENY" ? "DENY" : "ALLOW";
    const entry = {
      clauseId: clause.candidateId,
      sourceRef:
        Number.isInteger(start) && Number.isInteger(end)
          ? `requirement#${start}-${end}`
          : "requirement",
      subject,
      polarity,
      objectRef: clause.objectRef,
      action: "write",
      phase: "IMPLEMENT",
      conditions: [...GOAL_COMPILER_DRAFT_CONDITIONS],
      exceptions: [],
      confirmedBy: goalCompilerActor(),
    };
    if (acceptanceRef) entry.verification = acceptanceRef;
    return entry;
  }

  function applySelectedCompilerClauses() {
    if (goalCompilerRequestInFlight) return;
    if (!goalCompilerResult) {
      setGoalCompilerError(
        "Compile candidates before applying selected clauses; nothing was changed."
      );
      return;
    }
    const base = readGoalCompilerBaseGoal();
    if (!base.goal) {
      setGoalCompilerError(
        `A valid base Goal JSON is required to apply selected clauses (${base.error}). No changes were made; fix the Goal JSON editor or load the suggested draft.`
      );
      clearGoalCompilerApplyNotice();
      return;
    }
    if (
      !Array.isArray(base.goal.allow) ||
      !Array.isArray(base.goal.deny)
    ) {
      setGoalCompilerError(
        "Base Goal JSON must contain allow and deny arrays before selected clauses can be applied. No changes were made."
      );
      clearGoalCompilerApplyNotice();
      return;
    }
    const clauses = goalCompilerResult.clauses;
    const selectedRaw = clauses.filter(
      (clause) =>
        clause.selectable &&
        (goalCompilerCheckboxes.get(clause.candidateId)?.checked === true)
    );
    const selected = selectedRaw.filter((clause) => clause.bindable);
    const skippedNotBindable = selectedRaw.length - selected.length;
    if (!selected.length) {
      setGoalCompilerApplyNotice(
        "warning",
        `No bindable ALLOW/DENY clauses were selected${
          skippedNotBindable
            ? ` (${skippedNotBindable} selected clause(s) need path binding and were skipped)`
            : ""
        }; nothing was changed.`
      );
      clearGoalCompilerError();
      return;
    }
    let draft;
    try {
      draft = JSON.parse(JSON.stringify(base.goal));
    } catch (error) {
      setGoalCompilerError(
        `Base Goal JSON could not be copied (${error.message}); nothing was changed.`
      );
      return;
    }
    const firstAcceptanceRef = Array.isArray(draft.acceptanceRefs)
      ? draft.acceptanceRefs.find(
          (ref) => typeof ref === "string" && ref.trim()
        )
      : null;
    const seen = new Set();
    let applied = 0;
    let duplicateSelected = 0;
    for (const clause of selected) {
      const entry = goalCompilerClauseEntry(clause, firstAcceptanceRef);
      const key = `${entry.subject}|${entry.polarity}|${entry.objectRef}|${entry.action}`;
      if (seen.has(key)) {
        duplicateSelected += 1;
        continue;
      }
      seen.add(key);
      const target = entry.polarity === "DENY" ? draft.deny : draft.allow;
      const existingIndex = target.findIndex(
        (item) =>
          isPlainObject(item) &&
          `${item.subject}|${item.polarity}|${item.objectRef}|${item.action}` ===
            key
      );
      if (existingIndex >= 0) {
        target[existingIndex] = entry;
      } else {
        target.push(entry);
      }
      applied += 1;
    }
    const editor = $("reviseGoal");
    if (!editor) {
      setGoalCompilerError("Goal JSON editor is unavailable; nothing was changed.");
      return;
    }
    editor.value = JSON.stringify(draft, null, 2);
    onRevisionEdited();
    updateRevisionHint(getCurrentTask());
    clearGoalCompilerError();
    const unresolved = goalCompilerResult.unresolvedQuestions.length;
    const extras = [];
    if (skippedNotBindable) {
      extras.push(
        `${skippedNotBindable} clause(s) skipped because objectRef is not path-bindable`
      );
    }
    if (duplicateSelected) {
      extras.push(`${duplicateSelected} duplicate clause(s) skipped`);
    }
    const message =
      `Applied ${applied} selected clause(s) to the Goal JSON draft` +
      (extras.length ? `; ${extras.join("; ")}` : "") +
      ". Nothing has been submitted; review/edit the draft and click Revise goal (P3) to submit." +
      (unresolved
        ? ` Unresolved questions remain (${unresolved}); review and edit before submitting.`
        : "");
    setGoalCompilerApplyNotice(
      unresolved || skippedNotBindable || duplicateSelected ? "warning" : "success",
      message
    );
    log(
      `Applied ${applied} Goal compiler clause(s) to the P3 draft (not submitted).`
    );
  }

  function onGoalCompilerRequirementInput() {
    updateGoalCompilerCharCount();
    const alertEl = $("goalCompilerAlert");
    if (alertEl && alertEl.dataset.kind === "validation") {
      clearGoalCompilerError();
    }
  }

  function syncCompilerRequirement(task) {
    const requirementInput = $("goalCompilerRequirement");
    if (requirementInput) {
      const desiredRequirement =
        typeof task?.goal?.instructionRef === "string"
          ? task.goal.instructionRef
          : "";
      const previous =
        goalCompilerRequirementBaseline &&
        goalCompilerRequirementBaseline.taskId === task.taskId
          ? goalCompilerRequirementBaseline
          : null;
      const editedRequirement =
        previous !== null && requirementInput.value !== previous.value;
      if (previous === null || !editedRequirement) {
        requirementInput.value = desiredRequirement;
        goalCompilerRequirementBaseline = {
          taskId: task.taskId,
          value: desiredRequirement,
        };
      }
      updateGoalCompilerCharCount();
    }
  }

  return {
    syncCompilerRequirement, resetGoalCompilerState, compileGoalCandidates,
    onGoalCompilerRequirementInput, applySelectedCompilerClauses,
    loadSuggestedGoalIntoEditor,
  };
};
