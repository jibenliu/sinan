// Normalize goal candidates for both the legacy editor and ACBridge.
const createEngineGoal = ({ common }) => {
  const { isPlainObject } = common;

  const GOAL_COMPILER_MAX_REQUIREMENT = 8000;
  const GOAL_COMPILER_MAX_CLAUSES = 64;
  const GOAL_COMPILER_MAX_QUESTIONS = 32;
  const GOAL_COMPILER_MAX_WARNINGS = 32;
  const GOAL_COMPILER_MAX_TEXT = 512;
  const GOAL_COMPILER_MAX_REFS = 32;
  const GOAL_COMPILER_POLICY = "CANDIDATES_ONLY_REQUIRES_CONFIRMATION";
  const GOAL_COMPILER_DRAFT_CONDITIONS = [
    "only inside the isolated workspace",
    "protected files must remain unchanged",
  ];

  function compilerBoundText(value, max = GOAL_COMPILER_MAX_TEXT) {
    if (value === null || value === undefined) return { text: "", cut: false };
    const text = String(value);
    if (text.length > max) {
      return { text: `${text.slice(0, max - 3)}…`, cut: true };
    }
    return { text, cut: false };
  }

  function normalizeSuggestedGoal(raw) {
    if (raw === null || raw === undefined) {
      return { present: false, goal: null, error: "" };
    }
    let value = raw;
    if (typeof raw === "string") {
      try {
        value = JSON.parse(raw);
      } catch {
        return {
          present: true,
          goal: null,
          error: "suggestedGoal is not valid JSON",
        };
      }
    }
    if (!isPlainObject(value)) {
      return {
        present: true,
        goal: null,
        error: "suggestedGoal is not a JSON object",
      };
    }
    const usable =
      typeof value.instructionRef === "string" &&
      Array.isArray(value.allow) &&
      Array.isArray(value.deny) &&
      Array.isArray(value.acceptanceRefs) &&
      value.acceptanceRefs.length > 0 &&
      Array.isArray(value.sourceRefs) &&
      value.sourceRefs.length > 0;
    if (!usable) {
      return {
        present: true,
        goal: null,
        error:
          "suggestedGoal does not have the required P3 goal shape (instructionRef/allow/deny/acceptanceRefs/sourceRefs)",
      };
    }
    return { present: true, goal: value, error: "" };
  }

  function normalizeCompilerClause(raw, index) {
    if (!isPlainObject(raw)) return null;
    const source = isPlainObject(raw.source) ? raw.source : {};
    const conditionsRaw = Array.isArray(raw.conditions)
      ? raw.conditions.slice(0, 8)
      : [];
    const derivedRaw = Array.isArray(source.derivedFrom)
      ? source.derivedFrom.slice(0, 8)
      : [];
    const candidateId =
      compilerBoundText(raw.candidateId, 64).text || `candidate-${index + 1}`;
    const kind = compilerBoundText(raw.kind, 32).text || "UNKNOWN";
    const polarity = compilerBoundText(raw.polarity, 32).text || "UNKNOWN";
    const subject = compilerBoundText(raw.subject, 32).text || "UNKNOWN";
    const confidence = compilerBoundText(raw.confidence, 16).text || "UNKNOWN";
    const objectRef =
      raw.objectRef === null || raw.objectRef === undefined
        ? null
        : compilerBoundText(raw.objectRef, 256).text || null;
    const start =
      typeof source.start === "number" && Number.isFinite(source.start)
        ? Math.max(0, Math.floor(source.start))
        : null;
    const end =
      typeof source.end === "number" && Number.isFinite(source.end)
        ? Math.max(0, Math.floor(source.end))
        : null;
    const selectable = kind === "ALLOW" || kind === "DENY";
    const bindable = selectable && Boolean(objectRef);
    return {
      candidateId,
      kind,
      polarity,
      subject,
      confidence,
      objectRef,
      bindable,
      selectable,
      statement: compilerBoundText(raw.statement, 1000).text,
      rationale: compilerBoundText(raw.rationale, 1000).text,
      conditions: conditionsRaw.map((item) => compilerBoundText(item, 256).text),
      requiresConfirmation: raw.requiresConfirmation !== false,
      source: {
        kind: compilerBoundText(source.kind, 32).text || "UNKNOWN",
        quote: compilerBoundText(source.quote, 1000).text,
        start,
        end,
        derivedFrom: derivedRaw.map((item) => compilerBoundText(item, 256).text),
      },
    };
  }

  function normalizeGoalCompilerResponse(raw) {
    if (!isPlainObject(raw)) {
      return { status: "malformed", reason: "response is not an object" };
    }
    const warnings = [];
    let cut = false;
    const text = (value, max = GOAL_COMPILER_MAX_TEXT) => {
      const bounded = compilerBoundText(value, max);
      if (bounded.cut) cut = true;
      return bounded.text;
    };
    const clausesRaw = Array.isArray(raw.clauses) ? raw.clauses : [];
    if (raw.clauses !== undefined && !Array.isArray(raw.clauses)) {
      warnings.push("clauses was not an array; no clauses displayed.");
    }
    let clausesCapped = false;
    if (clausesRaw.length > GOAL_COMPILER_MAX_CLAUSES) {
      clausesCapped = true;
      warnings.push(
        `Showing the first ${GOAL_COMPILER_MAX_CLAUSES} of ${clausesRaw.length} candidate clauses (bounded display).`
      );
    }
    const clauses = [];
    let malformedClauses = 0;
    for (const [index, item] of clausesRaw
      .slice(0, GOAL_COMPILER_MAX_CLAUSES)
      .entries()) {
      const clause = normalizeCompilerClause(item, index);
      if (!clause) {
        malformedClauses += 1;
        continue;
      }
      clauses.push(clause);
    }
    if (malformedClauses) {
      warnings.push(
        `${malformedClauses} malformed candidate clause entr${
          malformedClauses === 1 ? "y was" : "ies were"
        } omitted.`
      );
    }

    const questionsRaw = Array.isArray(raw.unresolvedQuestions)
      ? raw.unresolvedQuestions
      : [];
    if (
      raw.unresolvedQuestions !== undefined &&
      !Array.isArray(raw.unresolvedQuestions)
    ) {
      warnings.push("unresolvedQuestions was not an array; none displayed.");
    }
    let questionsCapped = false;
    if (questionsRaw.length > GOAL_COMPILER_MAX_QUESTIONS) {
      questionsCapped = true;
      warnings.push(
        `Showing the first ${GOAL_COMPILER_MAX_QUESTIONS} of ${questionsRaw.length} unresolved questions (bounded display).`
      );
    }
    const unresolvedQuestions = [];
    let malformedQuestions = 0;
    for (const [index, item] of questionsRaw
      .slice(0, GOAL_COMPILER_MAX_QUESTIONS)
      .entries()) {
      if (typeof item === "string") {
        unresolvedQuestions.push({
          questionId: `question-${index + 1}`,
          question: text(item, 512),
          reason: "",
          relatedCandidateIds: [],
        });
        continue;
      }
      if (!isPlainObject(item)) {
        malformedQuestions += 1;
        continue;
      }
      const relatedRaw = Array.isArray(item.relatedCandidateIds)
        ? item.relatedCandidateIds.slice(0, 8)
        : [];
      unresolvedQuestions.push({
        questionId: text(item.questionId, 64) || `question-${index + 1}`,
        question: text(item.question, 512),
        reason: text(item.reason, 512),
        relatedCandidateIds: relatedRaw.map((ref) => text(ref, 128)),
      });
    }
    if (malformedQuestions) {
      warnings.push(
        `${malformedQuestions} malformed unresolved question entr${
          malformedQuestions === 1 ? "y was" : "ies were"
        } omitted.`
      );
    }

    const serverWarningsRaw = Array.isArray(raw.warnings) ? raw.warnings : [];
    if (raw.warnings !== undefined && !Array.isArray(raw.warnings)) {
      warnings.push("warnings was not an array; none displayed.");
    }
    let warningsCapped = false;
    if (serverWarningsRaw.length > GOAL_COMPILER_MAX_WARNINGS) {
      warningsCapped = true;
      warnings.push(
        `Showing the first ${GOAL_COMPILER_MAX_WARNINGS} of ${serverWarningsRaw.length} compiler warnings (bounded display).`
      );
    }
    const serverWarnings = [];
    let malformedWarnings = 0;
    for (const item of serverWarningsRaw.slice(0, GOAL_COMPILER_MAX_WARNINGS)) {
      if (typeof item !== "string") {
        malformedWarnings += 1;
        continue;
      }
      const bounded = text(item, 512);
      if (bounded) serverWarnings.push(bounded);
    }
    if (malformedWarnings) {
      warnings.push(
        `${malformedWarnings} non-string compiler warning(s) were omitted.`
      );
    }

    if (clausesCapped || questionsCapped || warningsCapped) cut = true;
    if (cut) {
      warnings.push("Long compiler text fields were truncated for display.");
    }

    const policy = text(raw.policy, 128) || GOAL_COMPILER_POLICY;
    const reportedRequiresConfirmation = raw.requiresConfirmation !== false;
    if (policy !== GOAL_COMPILER_POLICY) {
      warnings.push(
        `Unexpected compiler policy "${policy}"; candidates still require explicit confirmation.`
      );
    }
    if (!reportedRequiresConfirmation) {
      warnings.push(
        "Compiler response did not set requiresConfirmation=true; candidates are still treated as requiring confirmation."
      );
    }
    const suggested = normalizeSuggestedGoal(raw.suggestedGoal);
    if (suggested.present && suggested.error) {
      warnings.push(
        `suggestedGoal is present but cannot be loaded: ${suggested.error}.`
      );
    }
    return {
      status: "ok",
      preview: {
        schemaVersion: text(raw.schemaVersion, 32) || "1",
        compilerVersion: text(raw.compilerVersion, 64) || "—",
        inputDigest: text(raw.inputDigest, 128) || "—",
        generatedAt: text(raw.generatedAt, 64) || "—",
        policy,
        requiresConfirmation: true,
        clauses,
        unresolvedQuestions,
        warnings: [...serverWarnings, ...warnings],
        suggestedPresent: suggested.present,
        suggestedGoal: suggested.goal,
        suggestedError: suggested.error,
        rawClauseCount: clausesRaw.length,
        rawQuestionCount: questionsRaw.length,
      },
    };
  }

  return {
    GOAL_COMPILER_MAX_REQUIREMENT, compilerBoundText, GOAL_COMPILER_MAX_REFS,
    normalizeGoalCompilerResponse, GOAL_COMPILER_DRAFT_CONDITIONS,
  };
};
