// Own the scenario catalog and the legacy create form defaults.
const createLegacyScenarios = ({ common, client, onCatalogLoaded }) => {
  const { isPlainObject, scenarioBoundText, $, makeBadge, clampQuorum, log } = common;
  const { api } = client;

  const SCENARIO_RISK_LEVELS = new Set(["LOW", "MEDIUM", "HIGH"]);
  const SCENARIO_PACK_MAX_ITEMS = 64;
  const SCENARIO_PACK_TEMPLATE_NOTE =
    "Starting point only: the template pre-fills the Goal JSON for review and editing, with instructionRef set from the pack requirement (defaultInstruction) and the remaining goalTemplate fields preserved; it is not permission or approval and nothing is submitted until you click Create task. The task goal remains authoritative and the scenario origin is advisory.";
  let scenarioPackState = {
    items: [],
    loading: true,
    loaded: false,
    error: null,
    selectedId: "",
  };
  let scenarioPackRequestSeq = 0;
  let customGoalDraft = null;
  let customMakerChecker = false;
  let customRequiredApprovals = 1;

  function scenarioRiskClass(riskLevel) {
    if (riskLevel === "HIGH") return "badge phase warn";
    if (riskLevel === "MEDIUM") return "badge pending";
    return "badge muted";
  }

  function selectedScenarioPack() {
    if (!scenarioPackState.selectedId) return null;
    return (
      scenarioPackState.items.find(
        (pack) => pack.id === scenarioPackState.selectedId
      ) || null
    );
  }

  function scenarioPrefillGoal(pack) {
    const template =
      pack && isPlainObject(pack.goalTemplate) ? pack.goalTemplate : {};
    const instructionRef =
      typeof pack?.defaultInstruction === "string" && pack.defaultInstruction
        ? pack.defaultInstruction
        : typeof template.instructionRef === "string"
          ? template.instructionRef
          : "";
    return { ...template, instructionRef };
  }

  function scenarioPackForOrigin(packId) {
    if (typeof packId !== "string" || !packId) return null;
    return scenarioPackState.items.find((pack) => pack.id === packId) || null;
  }

  function normalizeScenarioPack(raw) {
    if (!isPlainObject(raw)) return null;
    const id = typeof raw.id === "string" ? raw.id.trim() : "";
    const version = typeof raw.version === "string" ? raw.version.trim() : "";
    const name = typeof raw.name === "string" ? raw.name.trim() : "";
    if (!id || !version || !name) return null;
    const template = isPlainObject(raw.goalTemplate)
      ? raw.goalTemplate
      : null;
    if (
      !template ||
      typeof template.instructionRef !== "string" ||
      !Array.isArray(template.allow) ||
      !Array.isArray(template.deny) ||
      !Array.isArray(template.acceptanceRefs) ||
      !Array.isArray(template.sourceRefs) ||
      !template.acceptanceRefs.length ||
      !template.sourceRefs.length
    ) {
      return null;
    }
    const riskRaw =
      typeof raw.riskLevel === "string"
        ? raw.riskLevel.trim().toUpperCase()
        : "";
    const riskLevel = SCENARIO_RISK_LEVELS.has(riskRaw) ? riskRaw : "UNKNOWN";
    const tags = (Array.isArray(raw.tags) ? raw.tags : [])
      .filter((tag) => typeof tag === "string" && tag.trim())
      .slice(0, 12)
      .map((tag) => scenarioBoundText(tag.trim(), 64));
    const approval = isPlainObject(raw.approvalPolicy)
      ? raw.approvalPolicy
      : {};
    const makerChecker = approval.makerChecker === true;
    const rawRequiredApprovals = Number(approval.requiredApprovals);
    const requiredApprovals =
      makerChecker &&
      Number.isInteger(rawRequiredApprovals) &&
      rawRequiredApprovals >= 1 &&
      rawRequiredApprovals <= 5
        ? rawRequiredApprovals
        : 1;
    const defaultInstruction =
      typeof raw.defaultInstruction === "string"
        ? raw.defaultInstruction.slice(0, 8000)
        : "";
    return {
      schemaVersion:
        typeof raw.schemaVersion === "string"
          ? scenarioBoundText(raw.schemaVersion, 32)
          : "1",
      id: scenarioBoundText(id, 64),
      version: scenarioBoundText(version, 64),
      name: scenarioBoundText(name, 128),
      description: scenarioBoundText(raw.description || "", 512),
      riskLevel,
      tags,
      defaultInstruction,
      goalTemplate: template,
      approvalPolicy: {
        correction:
          typeof approval.correction === "string"
            ? scenarioBoundText(approval.correction, 32)
            : "",
        final:
          typeof approval.final === "string"
            ? scenarioBoundText(approval.final, 32)
            : "",
        makerChecker,
        requiredApprovals,
      },
      acceptanceNote: scenarioBoundText(raw.acceptanceNote || "", 512),
      templateDigest: scenarioBoundText(raw.templateDigest || "", 128),
    };
  }

  function normalizeScenarioPackList(result) {
    if (!isPlainObject(result) || !Array.isArray(result.packs)) {
      return {
        status: "malformed",
        reason: "catalog response is not an object with a packs array",
      };
    }
    const items = [];
    const seen = new Set();
    let malformed = 0;
    let truncated = false;
    for (const raw of result.packs) {
      const pack = normalizeScenarioPack(raw);
      if (!pack) {
        malformed += 1;
        continue;
      }
      if (seen.has(pack.id)) continue;
      if (items.length >= SCENARIO_PACK_MAX_ITEMS) {
        truncated = true;
        break;
      }
      seen.add(pack.id);
      items.push(pack);
    }
    items.sort((left, right) => left.id.localeCompare(right.id));
    return { status: "ok", items, malformed, truncated };
  }

  function setScenarioPackError(message, kind = "error") {
    const alertEl = $("scenarioPackAlert");
    if (!alertEl) return;
    alertEl.hidden = false;
    alertEl.className = `alert ${kind === "warning" ? "warning" : "error"}`;
    alertEl.textContent = message;
    alertEl.dataset.kind = kind;
  }

  function clearScenarioPackError() {
    const alertEl = $("scenarioPackAlert");
    if (!alertEl) return;
    alertEl.hidden = true;
    alertEl.className = "alert warning";
    alertEl.textContent = "";
    alertEl.dataset.kind = "";
  }

  function setCreateTaskError(message) {
    const alertEl = $("createTaskAlert");
    if (!alertEl) return;
    alertEl.hidden = false;
    alertEl.className = "alert error";
    alertEl.textContent = message;
  }

  function clearCreateTaskError() {
    const alertEl = $("createTaskAlert");
    if (!alertEl) return;
    alertEl.hidden = true;
    alertEl.className = "alert error";
    alertEl.textContent = "";
  }

  function renderScenarioPacks() {
    const select = $("scenarioPackSelect");
    const refreshButton = $("refreshScenarioPacksButton");
    const statusEl = $("scenarioPackStatus");
    const detailEl = $("scenarioPackDetail");
    const badgesEl = $("scenarioPackBadges");
    const descriptionEl = $("scenarioPackDescription");
    const requirementEl = $("scenarioPackRequirement");
    const acceptanceEl = $("scenarioPackAcceptance");
    const approvalEl = $("scenarioPackApproval");
    const templateNoteEl = $("scenarioPackTemplateNote");
    if (templateNoteEl) templateNoteEl.textContent = SCENARIO_PACK_TEMPLATE_NOTE;
    const items = scenarioPackState.items;
    if (scenarioPackState.selectedId) {
      const stillPresent = items.some(
        (pack) => pack.id === scenarioPackState.selectedId
      );
      if (!stillPresent) scenarioPackState.selectedId = "";
    }
    if (select) {
      select.replaceChildren();
      const customOption = document.createElement("option");
      customOption.value = "";
      customOption.textContent = "Custom / none";
      select.appendChild(customOption);
      for (const pack of items) {
        const option = document.createElement("option");
        option.value = pack.id;
        option.textContent = `${pack.name} (${pack.id}@${pack.version}, risk ${pack.riskLevel})`;
        option.dataset.packId = pack.id;
        option.dataset.version = pack.version;
        option.dataset.riskLevel = pack.riskLevel;
        select.appendChild(option);
      }
      select.value = scenarioPackState.selectedId || "";
      select.disabled = Boolean(scenarioPackState.loading);
    }
    if (refreshButton) {
      refreshButton.disabled = Boolean(scenarioPackState.loading);
    }
    if (statusEl) {
      if (scenarioPackState.loading) {
        statusEl.textContent = "Loading scenario templates…";
      } else if (scenarioPackState.error) {
        statusEl.textContent =
          "Scenario templates unavailable; Custom / none is available.";
      } else if (scenarioPackState.loaded) {
        statusEl.textContent = items.length
          ? `${items.length} scenario template(s) loaded; Custom / none is the default.`
          : "No scenario templates available; Custom / none only.";
      } else {
        statusEl.textContent = "Scenario templates not loaded yet.";
      }
    }
    const pack = selectedScenarioPack();
    renderMakerCheckerControls();
    if (!detailEl) return;
    if (!pack) {
      detailEl.hidden = true;
      if (badgesEl) badgesEl.replaceChildren();
      if (descriptionEl) descriptionEl.textContent = "";
      if (requirementEl) requirementEl.textContent = "";
      if (acceptanceEl) acceptanceEl.textContent = "";
      if (approvalEl) approvalEl.textContent = "";
      return;
    }
    detailEl.hidden = false;
    if (badgesEl) {
      badgesEl.replaceChildren();
      badgesEl.appendChild(
        makeBadge(`risk ${pack.riskLevel}`, scenarioRiskClass(pack.riskLevel))
      );
      badgesEl.appendChild(makeBadge(pack.name, "badge muted"));
      badgesEl.appendChild(makeBadge(`${pack.id}@${pack.version}`, "badge goal"));
      for (const tag of pack.tags) {
        badgesEl.appendChild(makeBadge(tag, "badge muted"));
      }
    }
    if (descriptionEl) {
      descriptionEl.textContent = pack.description || "No description provided.";
    }
    if (requirementEl) {
      const requirementText = scenarioBoundText(
        pack.defaultInstruction ||
          (pack.goalTemplate &&
          typeof pack.goalTemplate.instructionRef === "string"
            ? pack.goalTemplate.instructionRef
            : ""),
        2000
      );
      requirementEl.textContent = requirementText
        ? `Requirement: ${requirementText}`
        : "Requirement: not provided.";
    }
    if (acceptanceEl) {
      acceptanceEl.textContent = pack.acceptanceNote
        ? `Acceptance note: ${pack.acceptanceNote}`
        : "Acceptance note: not provided.";
    }
    if (approvalEl) {
      const correction = pack.approvalPolicy.correction || "?";
      const final = pack.approvalPolicy.final || "?";
      const makerChecker = pack.approvalPolicy.makerChecker ? "required" : "off";
      const requiredApprovals =
        pack.approvalPolicy.requiredApprovals || 1;
      approvalEl.textContent = `Approval policy: correction ${correction} · final ${final} · maker-checker: ${makerChecker} · approvals required: ${requiredApprovals} (metadata only).`;
    }
    if (pack.goalTemplate && typeof pack.goalTemplate === "object") {
      detailEl.dataset.packId = pack.id;
      detailEl.dataset.version = pack.version;
      detailEl.dataset.riskLevel = pack.riskLevel;
      detailEl.dataset.templateDigest = pack.templateDigest || "";
      detailEl.dataset.requiredApprovals = String(
        pack.approvalPolicy.requiredApprovals || 1
      );
    }
  }

  function selectedScenarioMakerChecker() {
    const pack = selectedScenarioPack();
    return Boolean(pack && pack.approvalPolicy && pack.approvalPolicy.makerChecker);
  }

  function renderMakerCheckerControls() {
    const checkbox = $("createMakerChecker");
    const hint = $("createMakerCheckerHint");
    const requiredRow = $("createRequiredApprovalsRow");
    const requiredSelect = $("createRequiredApprovals");
    const requiredHint = $("createRequiredApprovalsHint");
    if (!checkbox) return;
    const pack = selectedScenarioPack();
    if (pack) {
      const makerChecker = Boolean(
        pack.approvalPolicy && pack.approvalPolicy.makerChecker
      );
      const quorum = makerChecker
        ? clampQuorum(
            pack.approvalPolicy && pack.approvalPolicy.requiredApprovals
          )
        : 1;
      checkbox.disabled = true;
      checkbox.checked = makerChecker;
      checkbox.dataset.source = "scenario";
      checkbox.dataset.packId = pack.id;
      checkbox.dataset.packVersion = pack.version;
      checkbox.setAttribute(
        "aria-label",
        `Scenario policy: maker-checker ${makerChecker ? "required" : "off"}`
      );
      if (hint) {
        hint.textContent = `Policy comes from the selected scenario template (${pack.id}@${pack.version}): maker-checker ${
          makerChecker ? "required" : "off"
        }${
          makerChecker ? ` · approvals required: ${quorum}` : ""
        }. It is sent automatically and cannot be overridden here; the custom checkbox state is kept separately.`;
      }
      if (requiredRow) requiredRow.hidden = !makerChecker;
      if (requiredSelect) {
        requiredSelect.disabled = true;
        requiredSelect.value = String(quorum);
        requiredSelect.dataset.source = "scenario";
        requiredSelect.dataset.packId = pack.id;
        requiredSelect.dataset.packVersion = pack.version;
        requiredSelect.setAttribute(
          "aria-label",
          `Scenario quorum: ${quorum} approval(s) required`
        );
      }
      if (requiredHint) {
        requiredHint.textContent = makerChecker
          ? `Quorum comes from the selected scenario template (${pack.id}@${pack.version}): approvals required ${quorum}; no approvalPolicy override is sent.`
          : "This scenario template does not use maker-checker quorum (approvals required: 1).";
      }
      return;
    }
    const quorum = customQuorumValue();
    checkbox.disabled = false;
    checkbox.checked = customMakerChecker === true;
    checkbox.dataset.source = "custom";
    checkbox.dataset.packId = "";
    checkbox.dataset.packVersion = "";
    checkbox.setAttribute(
      "aria-label",
      "Require maker-checker approval for custom tasks"
    );
    if (hint) {
      hint.textContent = `Custom task policy: ${
        customMakerChecker ? "maker-checker required" : "maker-checker off"
      }; required approvals: ${quorum}. When on, the create body includes approvalPolicy: {makerChecker: true${
        quorum > 1 ? `, requiredApprovals: ${quorum}` : ""
      }} and the idempotency key changes to ui-task:<clientTaskId>:maker-checker:required${
        quorum > 1 ? `:approvals:${quorum}` : ""
      }.`;
    }
    if (requiredRow) requiredRow.hidden = !customMakerChecker;
    if (requiredSelect) {
      requiredSelect.disabled = !customMakerChecker;
      requiredSelect.value = String(quorum);
      requiredSelect.dataset.source = "custom";
      requiredSelect.dataset.packId = "";
      requiredSelect.dataset.packVersion = "";
      requiredSelect.setAttribute(
        "aria-label",
        "Required approvals for custom maker-checker tasks"
      );
    }
    if (requiredHint) {
      requiredHint.textContent = customMakerChecker
        ? `Approvals required: ${quorum}. Distinct authorized approvers must record the positive decision (CORRECT for CORRECTION, ACCEPT for FINAL); any other choice is an immediate single-approver veto. ${
            quorum > 1
              ? `The custom idempotency key includes :approvals:${quorum}.`
              : "The custom idempotency key keeps the existing :maker-checker:required form."
          }`
        : "Enable Require maker-checker approval to configure required approvals (1–5).";
    }
  }

  function customQuorumValue() {
    return clampQuorum(customRequiredApprovals);
  }

  function onCreateMakerCheckerChange() {
    const checkbox = $("createMakerChecker");
    if (!checkbox || selectedScenarioPack()) {
      renderMakerCheckerControls();
      return;
    }
    customMakerChecker = checkbox.checked === true;
    clearCreateTaskError();
    renderMakerCheckerControls();
    log(
      `Custom maker-checker policy set to ${
        customMakerChecker ? "required (different approver must decide)" : "off"
      }; approvals required: ${customQuorumValue()}; the custom create idempotency key ${
        customMakerChecker
          ? customQuorumValue() > 1
            ? `now includes :maker-checker:required:approvals:${customQuorumValue()}`
            : "now includes :maker-checker:required"
          : "is back to ui-task:<clientTaskId>"
      }.`
    );
  }

  function onRequiredApprovalsChange() {
    const select = $("createRequiredApprovals");
    if (!select || selectedScenarioPack()) {
      renderMakerCheckerControls();
      return;
    }
    if (!customMakerChecker) {
      renderMakerCheckerControls();
      return;
    }
    customRequiredApprovals = clampQuorum(select.value);
    clearCreateTaskError();
    renderMakerCheckerControls();
    log(
      `Custom approvals required set to ${customRequiredApprovals}; the custom create idempotency key ${
        customRequiredApprovals > 1
          ? `now includes :approvals:${customRequiredApprovals}`
          : "uses :maker-checker:required only"
      }.`
    );
  }

  function scenarioPackLoadErrorText(error) {
    const status = error?.status;
    const code = error?.code || "";
    const message = error?.message || "request failed";
    if (code === "UNAUTHENTICATED" || status === 401) {
      return `Not authenticated for scenario templates (UNAUTHENTICATED): ${message}. Custom / none remains available.`;
    }
    if (code === "FORBIDDEN" || status === 403) {
      return `Scenario templates unavailable (FORBIDDEN): ${message}. In trusted deployments the web and edge allowlist must expose GET /api/v1/scenario-packs; Custom / none remains available.`;
    }
    if (code === "NOT_FOUND" || status === 404) {
      return `Scenario templates unavailable on this deployment (HTTP 404${
        code ? ` ${code}` : ""
      }): ${message}. The route may be missing or legacy and the coordinator may not yet expose GET /v1/scenario-packs; Custom / none remains available.`;
    }
    if (!status) {
      return `Scenario templates could not be loaded: ${message}. Custom / none remains available; use Refresh templates to retry.`;
    }
    return `Scenario templates could not be loaded${code ? ` (${code})` : ""}: ${message}. Custom / none remains available; use Refresh templates to retry.`;
  }

  async function loadScenarioPacks({ manual = false } = {}) {
    if (scenarioPackState.loading && scenarioPackRequestSeq > 0 && !manual) {
      return;
    }
    if (scenarioPackState.loading && manual) {
      return;
    }
    const seq = ++scenarioPackRequestSeq;
    const previouslySelected = scenarioPackState.selectedId;
    scenarioPackState = { ...scenarioPackState, loading: true };
    clearScenarioPackError();
    renderScenarioPacks();
    try {
      const result = await api("/v1/scenario-packs");
      if (seq !== scenarioPackRequestSeq) return;
      const normalized = normalizeScenarioPackList(result);
      if (normalized.status === "malformed") {
        scenarioPackState = {
          ...scenarioPackState,
          loading: false,
          error: normalized.reason,
        };
        renderScenarioPacks();
        setScenarioPackError(
          `Scenario templates could not be loaded: malformed catalog response (${normalized.reason}). Custom / none remains available; use Refresh templates to retry.`
        );
        log(
          `Scenario template load failed: malformed catalog response (${normalized.reason}).`
        );
        return;
      }
      scenarioPackState = {
        items: normalized.items,
        loading: false,
        loaded: true,
        error: null,
        selectedId: scenarioPackState.selectedId,
      };
      const selectedStillPresent =
        !previouslySelected ||
        normalized.items.some((pack) => pack.id === previouslySelected);
      if (previouslySelected && !selectedStillPresent) {
        scenarioPackState.selectedId = "";
      }
      renderScenarioPacks();
      onCatalogLoaded();
      if (previouslySelected && !selectedStillPresent) {
        setScenarioPackError(
          `Previously selected scenario template "${previouslySelected}" is no longer available; selection reset to Custom / none. The Goal JSON was kept for review.`,
          "warning"
        );
      } else if (normalized.malformed || normalized.truncated) {
        const notes = [];
        if (normalized.malformed) {
          notes.push(
            `${normalized.malformed} malformed scenario template entr${
              normalized.malformed === 1 ? "y was" : "ies were"
            } ignored`
          );
        }
        if (normalized.truncated) {
          notes.push(
            `catalog display bounded to ${SCENARIO_PACK_MAX_ITEMS} packs`
          );
        }
        setScenarioPackError(
          `Scenario template notices: ${notes.join("; ")}.`,
          "warning"
        );
      } else {
        clearScenarioPackError();
      }
      log(
        `Loaded ${normalized.items.length} scenario template(s)${
          normalized.malformed
            ? ` (${normalized.malformed} malformed ignored)`
            : ""
        }.`
      );
    } catch (error) {
      if (seq !== scenarioPackRequestSeq) return;
      scenarioPackState = {
        ...scenarioPackState,
        loading: false,
        error: error.message || "request failed",
      };
      renderScenarioPacks();
      const message = scenarioPackLoadErrorText(error);
      setScenarioPackError(message);
      log(`Scenario template load failed: ${message}`);
    }
  }

  function onScenarioPackChange() {
    const select = $("scenarioPackSelect");
    if (!select) return;
    const newId = String(select.value || "");
    const previousId = scenarioPackState.selectedId || "";
    if (newId === previousId) {
      renderScenarioPacks();
      return;
    }
    const previousPack = selectedScenarioPack();
    if (newId === "") {
      if (previousPack && customGoalDraft !== null) {
        $("goal").value = customGoalDraft;
      }
      scenarioPackState.selectedId = "";
      clearCreateTaskError();
      renderScenarioPacks();
      log(
        previousPack
          ? "Scenario template cleared; custom Goal draft restored/kept."
          : "Scenario template cleared."
      );
      return;
    }
    const pack = scenarioPackState.items.find((item) => item.id === newId);
    if (!pack) {
      setScenarioPackError(
        `Scenario template "${newId}" is not in the loaded catalog; Custom / none kept.`,
        "warning"
      );
      renderScenarioPacks();
      return;
    }
    if (!previousPack) {
      customGoalDraft = $("goal").value;
    }
    scenarioPackState.selectedId = pack.id;
    $("goal").value = JSON.stringify(scenarioPrefillGoal(pack), null, 2);
    clearCreateTaskError();
    renderScenarioPacks();
    log(
      `Applied scenario template ${pack.name} (${pack.id}@${pack.version}) to the Goal JSON draft; review/edit before creating the task.`
    );
  }

  function onGoalEditorInput() {
    if (!selectedScenarioPack()) {
      customGoalDraft = $("goal").value;
    }
  }

  function syncLegacyHarnessState() {
    const harnessInput = $("harness");
    const createButton = $("createTask");
    const hint = $("harnessRequiredHint");
    const explicit = Boolean(harnessInput && harnessInput.value.trim());
    if (createButton) createButton.disabled = !explicit;
    if (hint) {
      hint.hidden = explicit;
      hint.setAttribute("data-harness-required", explicit ? "false" : "true");
    }
  }

  function sampleGoal() {
    $("goal").value = JSON.stringify(
      {
        instructionRef:
          "Create or replace web/index.html with a minimal page containing the text: Hello from Sinan. Only modify web/index.html.",
        allow: [
          {
            clauseId: "C-ALLOW-1",
            sourceRef: "user-message:demo:instruction#p1",
            subject: "DEVELOPMENT",
            polarity: "ALLOW",
            objectRef: "path:web/index.html",
            action: "write",
            phase: "IMPLEMENT",
            conditions: ["only inside the isolated workspace"],
            exceptions: [],
            confirmedBy: "actor:U7",
            verification: "AC01",
          },
        ],
        deny: [],
        acceptanceRefs: ["AC01"],
        sourceRefs: ["user-message:demo:instruction"],
      },
      null,
      2
    );
    if (!selectedScenarioPack()) {
      customGoalDraft = $("goal").value;
    }
  }

  function scenarioPrefill(pack) {
    if (!pack || typeof pack !== "object") return null;
    const normalized =
      typeof pack.goalTemplate === "object" && pack.goalTemplate
        ? pack
        : normalizeScenarioPack(pack);
    return {
      goal: scenarioPrefillGoal(normalized),
      scenarioPackId: normalized.id,
      scenarioPackVersion: normalized.version,
      approvalPolicy: normalized.approvalPolicy
        ? { ...normalized.approvalPolicy }
        : null,
    };
  }

  function getScenarioPackState() {
    return scenarioPackState;
  }

  function isCustomMakerChecker() {
    return customMakerChecker;
  }

  return {
    scenarioPackForOrigin, scenarioRiskClass, clearCreateTaskError,
    selectedScenarioPack, getScenarioPackState, isCustomMakerChecker,
    customQuorumValue, setCreateTaskError, loadScenarioPacks, sampleGoal,
    syncLegacyHarnessState, onCreateMakerCheckerChange, onRequiredApprovalsChange,
    onScenarioPackChange, onGoalEditorInput, renderMakerCheckerControls,
    scenarioPrefill,
  };
};
