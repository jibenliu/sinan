import { listText, splitListText, safeMessage } from "./text.js";
import { cloneJson, normalizeMultilineText } from "../core/goal.js";
import { clearCreateError } from "./submit.js";

const AUTO_CLAUSE_ID = (side, list) => {
  let ordinal = list.length + 1;
  const used = new Set(list.map((item) => item && item.clauseId));
  while (used.has(`C-${side === "allow" ? "ALLOW" : "DENY"}-${ordinal}`)) {
    ordinal += 1;
  }
  return `C-${side === "allow" ? "ALLOW" : "DENY"}-${ordinal}`;
};

// Manual clause, acceptance and goal JSON edits.
export function createGoalEditor({ ui, store, checks, fields, createState }) {
  const { T, render } = ui;
  const { saveNow } = store;
  const { markChanged } = checks;
  const { focusElement } = fields;

  let editing = null;
  let editorDraft = null;
  let acceptanceInput = "";
  let jsonOpen = false;
  let jsonNotice = "";
  let jsonError = "";

  function startEditClause(group, index) {
    const { draft } = store;
    const list = Array.isArray(draft.goal[group]) ? draft.goal[group] : [];
    const clause = list[index];
    if (!clause) return;
    editing = { group, index };
    editorDraft = {
      group,
      index,
      values: {
        clauseId: clause.clauseId || "",
        sourceRef: clause.sourceRef || "",
        subject: clause.subject || "DEVELOPMENT",
        objectRef: clause.objectRef || "",
        action: clause.action || "write",
        phase: clause.phase || "IMPLEMENT",
        conditions: listText(clause.conditions),
        exceptions: listText(clause.exceptions),
      },
    };
    ui.stepError = "";
    render();
  }

  function startAddClause(side) {
    const { draft } = store;
    const list = Array.isArray(draft.goal[side]) ? draft.goal[side] : [];
    const id = AUTO_CLAUSE_ID(side, list);
    editing = { group: side, index: null };
    editorDraft = {
      group: side,
      index: null,
      values: {
        clauseId: id,
        sourceRef: "requirement#chars:0-0",
        subject: "DEVELOPMENT",
        objectRef: "",
        action: "write",
        phase: "IMPLEMENT",
        conditions: "",
        exceptions: "",
      },
    };
    ui.stepError = "";
    render();
    const form = ui.root.querySelector(".ac-clause-form");
    if (form) {
      const first = form.querySelector("[data-clause-field='objectRef']");
      if (first) first.focus({ preventScroll: true });
    }
  }

  function startEditRequirement(index) {
    const { draft } = store;
    const list = Array.isArray(draft.requirements) ? draft.requirements : [];
    const item = list[index];
    if (!item) return;
    editing = { group: "requirements", index };
    editorDraft = {
      group: "requirements",
      index,
      values: {
        statement: item.statement || "",
        conditions: listText(item.conditions),
      },
    };
    ui.stepError = "";
    render();
  }

  function startAddRequirement() {
    editing = { group: "requirements", index: null };
    editorDraft = {
      group: "requirements",
      index: null,
      values: { statement: "", conditions: "" },
    };
    ui.stepError = "";
    render();
    const form = ui.root.querySelector(".ac-clause-form [data-clause-field='statement']");
    if (form) form.focus({ preventScroll: true });
  }

  function syncEditorFromDom() {
    if (!editorDraft || !ui.root) return;
    for (const field of ui.root.querySelectorAll("[data-clause-field]")) {
      editorDraft.values[field.getAttribute("data-clause-field")] = field.value;
    }
  }

  function saveEditor() {
    const { draft } = store;
    if (!editing || !editorDraft) return;
    syncEditorFromDom();
    const values = editorDraft.values || {};
    if (editing.group === "requirements") {
      const statement = String(values.statement || "").trim();
      if (!statement) {
        ui.stepError = T("wizardErrRequirements");
        render();
        return;
      }
      const conditions = splitListText(values.conditions);
      if (editing.index === null) {
        const list = Array.isArray(draft.requirements) ? draft.requirements : [];
        let ordinal = list.length + 1;
        const ids = new Set(list.map((item) => item && item.candidateId));
        while (ids.has(`req-manual-${ordinal}`)) ordinal += 1;
        list.push({
          candidateId: `req-manual-${ordinal}`,
          statement,
          subject: "UNKNOWN",
          conditions,
          source: { kind: "EXPLICIT", quote: "manual entry", start: null, end: null, derivedFrom: [] },
          confidence: "MANUAL",
          rationale: "Added manually in the console wizard.",
        });
        draft.requirements = list;
      } else {
        const existing = draft.requirements[editing.index];
        if (existing) {
          existing.statement = statement;
          existing.conditions = conditions;
        }
      }
      editing = null;
      editorDraft = null;
      ui.stepError = "";
      markChanged();
      render();
      return;
    }
    const side = editing.group;
    const list = Array.isArray(draft.goal[side]) ? draft.goal[side] : [];
    const existing = editing.index === null ? null : list[editing.index] || null;
    const clauseId =
      String(values.clauseId || "").trim() || AUTO_CLAUSE_ID(side, list);
    const clause = {
      ...(existing || {}),
      clauseId,
      sourceRef: String(values.sourceRef || "").trim() || "requirement#chars:0-0",
      subject: ["DEVELOPMENT", "RUNTIME", "AGENT", "USER"].includes(values.subject)
        ? values.subject
        : "DEVELOPMENT",
      polarity: side === "allow" ? "ALLOW" : "DENY",
      objectRef: String(values.objectRef || "").trim(),
      action: String(values.action || "").trim() || "write",
      phase: String(values.phase || "").trim() || "IMPLEMENT",
      conditions: splitListText(values.conditions),
      exceptions: splitListText(values.exceptions),
    };
    if (editing.index === null) list.push(clause);
    else list[editing.index] = clause;
    draft.goal[side] = list;
    editing = null;
    editorDraft = null;
    ui.stepError = "";
    markChanged();
    render();
  }

  function deleteClause(side, index) {
    const { draft } = store;
    const list = Array.isArray(draft.goal[side]) ? draft.goal[side] : [];
    if (index < 0 || index >= list.length) return;
    list.splice(index, 1);
    draft.goal[side] = list;
    editing = null;
    editorDraft = null;
    ui.stepError = "";
    markChanged();
    render();
  }

  function deleteRequirement(index) {
    const { draft } = store;
    const list = Array.isArray(draft.requirements) ? draft.requirements : [];
    if (index < 0 || index >= list.length) return;
    list.splice(index, 1);
    draft.requirements = list;
    editing = null;
    editorDraft = null;
    ui.stepError = "";
    markChanged();
    render();
  }

  function addAcceptanceFromDom() {
    const { draft } = store;
    const input = ui.root && ui.root.querySelector("#wizardAddAcceptanceInput");
    const value = input ? input.value.trim() : acceptanceInput.trim();
    if (!value) return;
    const refs = Array.isArray(draft.goal.acceptanceRefs) ? draft.goal.acceptanceRefs : [];
    if (!refs.includes(value)) {
      refs.push(value.slice(0, 256));
      draft.goal.acceptanceRefs = refs;
    }
    acceptanceInput = "";
    ui.stepError = "";
    markChanged();
    render();
    focusElement("#wizardAddAcceptanceInput");
  }

  function removeAcceptance(index) {
    const { draft } = store;
    const refs = Array.isArray(draft.goal.acceptanceRefs) ? draft.goal.acceptanceRefs : [];
    if (index < 0 || index >= refs.length) return;
    refs.splice(index, 1);
    draft.goal.acceptanceRefs = refs;
    ui.stepError = "";
    markChanged();
    render();
  }

  function importGoalJson() {
    const { draft } = store;
    const textarea = ui.root && ui.root.querySelector("#wizardGoalJson");
    jsonError = "";
    jsonNotice = "";
    if (!textarea) return;
    let parsed;
    try {
      parsed = JSON.parse(textarea.value);
    } catch (error) {
      jsonError = T("wizardJsonInvalid", { message: safeMessage(error) });
      render();
      focusElement("#wizardGoalJson");
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      jsonError = T("wizardJsonNotObject");
      render();
      focusElement("#wizardGoalJson");
      return;
    }
    draft.goal = cloneJson(parsed);
    if (typeof draft.goal.instructionRef === "string" && draft.goal.instructionRef) {
      draft.goal.instructionRef = normalizeMultilineText(draft.goal.instructionRef);
      draft.requirement = draft.goal.instructionRef;
    }
    draft.confirmCreate = false;
    clearCreateError(createState);
    jsonNotice = T("wizardJsonImported");
    markChanged();
    saveNow();
    render();
    focusElement("#wizardGoalJson");
  }

  function exportGoalJson() {
    const { draft } = store;
    const textarea = ui.root && ui.root.querySelector("#wizardGoalJson");
    jsonError = "";
    jsonNotice = T("wizardJsonExported");
    if (textarea) textarea.value = JSON.stringify(draft.goal, null, 2);
    render();
    focusElement("#wizardGoalJson");
  }

  function cancelEdit() {
    editing = null;
    editorDraft = null;
  }

  function setAcceptanceInput(value) {
    acceptanceInput = value;
  }

  function setJsonOpen(value) {
    jsonOpen = value;
  }

  function updateEditorField(target) {
    if (editorDraft && editorDraft.values) {
      editorDraft.values[target.getAttribute("data-clause-field")] = target.value;
    }
  }

  return {
    cancelEdit,
    setJsonOpen,
    startEditClause,
    deleteClause,
    startAddClause,
    startAddRequirement,
    startEditRequirement,
    deleteRequirement,
    saveEditor,
    addAcceptanceFromDom,
    removeAcceptance,
    importGoalJson,
    exportGoalJson,
    setAcceptanceInput,
    updateEditorField,
    get editing() { return editing; },
    get editorDraft() { return editorDraft; },
    get acceptanceInput() { return acceptanceInput; },
    get jsonOpen() { return jsonOpen; },
    get jsonNotice() { return jsonNotice; },
    get jsonError() { return jsonError; },
  };
}
