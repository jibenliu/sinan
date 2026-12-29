// Legacy task creation, policy holds and approval decisions, including their idempotency keys.
const createEngineSubmit = ({ selection, common, notices, client, tasks, scenarios, approval }) => {
  const { getCurrentTask, loadTask, getCurrentApproval, loadApproval } = selection;
  const { log, $, rotateClientTaskId, clampQuorum } = common;
  const { clearTaskNotice } = notices;
  const { api } = client;
  const { loadTasks } = tasks;
  const {
    clearCreateTaskError, selectedScenarioPack, getScenarioPackState,
    isCustomMakerChecker, customQuorumValue, setCreateTaskError, loadScenarioPacks,
  } = scenarios;
  const {
    clearApprovalDecisionError, clearApprovalDecisionNotice, approvalGovernance,
    setApprovalDecisionError, MAKER_CHECKER_REQUIRED_TEXT, ALREADY_DECIDED_TEXT,
    setApprovalDecisionNotice, approvalDecisionErrorMessage,
  } = approval;

  async function holdTask() {
    if (!getCurrentTask()) {
      log("Load a task before holding it.");
      return;
    }
    clearTaskNotice();
    try {
      const result = await api(
        `/v1/tasks/${encodeURIComponent(getCurrentTask().taskId)}/hold`,
        {
          method: "POST",
          body: {
            expectedTaskRev: getCurrentTask().rev,
            reason: "manual policy hold",
          },
          idempotencyKey: `ui-hold:${getCurrentTask().taskId}:${getCurrentTask().rev}`,
        }
      );
      log(`Task held: ${result.phase} ${result.rev}.`);
      await loadTask({ silent: true });
      await loadTasks({ silent: true });
    } catch (error) {
      log(`Hold failed: ${error.message}`);
    }
  }

  function createTaskErrorMessage(error, hasScenario) {
    const code = error?.code || "";
    const status = error?.status;
    const message = error?.message || "request failed";
    if (code === "HARNESS_REQUIRED") {
      return "Harness is required: enter the harness explicitly (for example codex or claude). Nothing was submitted; the form was preserved.";
    }
    if (code === "APPROVAL_POLICY_CONFLICT") {
      return `Approval policy conflict (APPROVAL_POLICY_CONFLICT): ${message}. The form was preserved; review the selected scenario template's maker-checker policy or the custom checkbox, then retry.`;
    }
    if (code === "SCENARIO_PACK_VERSION_MISMATCH" || status === 409 && hasScenario && /scenario pack/i.test(message)) {
      return `Scenario template version mismatch (SCENARIO_PACK_VERSION_MISMATCH): ${message}. Templates have been refreshed; review the selection and Goal JSON, then retry.`;
    }
    if (code === "NOT_FOUND" || status === 404) {
      if (hasScenario || /scenario pack/i.test(message)) {
        return `Scenario template not found (NOT_FOUND): ${message}. Templates have been refreshed; review the selection and Goal JSON before retrying (the form was preserved).`;
      }
      return `Create task failed: the route was not found (HTTP 404${
        code ? ` ${code}` : ""
      }): ${message}. The form was preserved.`;
    }
    if (code === "KEY_REUSED" || status === 409) {
      return `Create task failed (KEY_REUSED): ${message}. Use "New client task id" or edit the id, then retry; the form was preserved.`;
    }
    if (code === "INVALID_REQUEST" || status === 400) {
      return `Create task rejected (INVALID_REQUEST): ${message}. The form was preserved; fix it and retry with the same idempotency key.`;
    }
    if (code === "FORBIDDEN" || status === 403) {
      return `Create task forbidden (FORBIDDEN): ${message}. The form was preserved.`;
    }
    if (code === "UNAUTHENTICATED" || status === 401) {
      return `Not authenticated (UNAUTHENTICATED): ${message}. The form was preserved.`;
    }
    if (!status) {
      return `Create task request failed: ${message}. The form was preserved; retry to replay safely.`;
    }
    return `Create task failed${code ? ` (${code})` : ""}: ${message}. The form was preserved.`;
  }

  async function createTask() {
    clearTaskNotice();
    clearCreateTaskError();
    try {
      const selectedPack = selectedScenarioPack();
      if (getScenarioPackState().selectedId && !selectedPack) {
        throw new Error(
          `selected scenario template "${getScenarioPackState().selectedId}" is not loaded; refresh templates or choose Custom / none`
        );
      }
      let goal;
      try {
        goal = JSON.parse($("goal").value);
      } catch (error) {
        throw new Error(`Goal JSON is invalid: ${error.message}`);
      }
      const clientTaskId = $("clientTaskId").value.trim();
      if (!clientTaskId) throw new Error("clientTaskId is required");
      const explicitHarness = $("harness").value.trim();
      if (!explicitHarness) {
        // Explicit harness required on the legacy path too: no codex default,
        // no auto-selection and no POST while empty.
        const harnessError = new Error("Select a harness first (for example codex or claude); nothing was submitted.");
        harnessError.code = "HARNESS_REQUIRED";
        throw harnessError;
      }
      const body = {
        clientTaskId,
        projectId: $("projectId").value.trim(),
        nodeId: $("nodeId").value.trim(),
        harness: explicitHarness,
        mode: $("mode").value.trim(),
        capabilityRef: $("capabilityRef").value.trim(),
        sopRef: $("sopRef").value.trim(),
        goal,
      };
      if (selectedPack) {
        body.scenarioPackId = selectedPack.id;
        body.scenarioPackVersion = selectedPack.version;
      }
      let idempotencyKey = `ui-task:${clientTaskId}`;
      if (selectedPack) {
        idempotencyKey = `ui-task:${clientTaskId}:${selectedPack.id}:${selectedPack.version}`;
      } else if (isCustomMakerChecker() === true) {
        const quorum = customQuorumValue();
        body.approvalPolicy =
          quorum > 1
            ? { makerChecker: true, requiredApprovals: quorum }
            : { makerChecker: true };
        idempotencyKey =
          quorum > 1
            ? `ui-task:${clientTaskId}:maker-checker:required:approvals:${quorum}`
            : `ui-task:${clientTaskId}:maker-checker:required`;
      }
      const result = await api("/v1/tasks", {
        method: "POST",
        body,
        idempotencyKey,
      });
      clearCreateTaskError();
      $("taskId").value = result.taskId;
      // Rotate immediately so the next create cannot collide on the
      // Idempotency-Key derived from the previous clientTaskId.
      const nextClientTaskId = rotateClientTaskId();
      log(
        `Created ${result.taskId}, command ${result.commandId}. Next clientTaskId: ${nextClientTaskId}.`
      );
      await loadTask({ silent: true });
      await loadTasks({ silent: true });
    } catch (error) {
      const selectedPack = selectedScenarioPack();
      const message = createTaskErrorMessage(error, Boolean(selectedPack));
      setCreateTaskError(message);
      if (error.code === "KEY_REUSED") {
        log(
          `Create task failed: ${error.message}. Use "New client task id" or edit the id, then retry; the form was preserved.`
        );
      } else {
        log(`Create task failed: ${error.message}`);
      }
      if (
        error.code === "SCENARIO_PACK_VERSION_MISMATCH" ||
        (selectedPack &&
          (error.code === "NOT_FOUND" || error.status === 404))
      ) {
        await loadScenarioPacks({ manual: true });
      }
    }
  }

  async function decideApproval(choice) {
    if (!getCurrentApproval()) return;
    clearTaskNotice();
    clearApprovalDecisionError();
    clearApprovalDecisionNotice();
    const governance = approvalGovernance(getCurrentApproval());
    if (governance.contractBound) return;
    if (governance.selfApproval) {
      setApprovalDecisionError(
        MAKER_CHECKER_REQUIRED_TEXT,
        "SELF_APPROVAL_FORBIDDEN"
      );
      log(
        "Decision blocked (SELF_APPROVAL_FORBIDDEN): maker-checker requires a different approver; task creator cannot decide."
      );
      return;
    }
    if (governance.actorAlreadyDecided) {
      setApprovalDecisionError(ALREADY_DECIDED_TEXT, "APPROVAL_ALREADY_DECIDED");
      log(
        "Decision blocked (APPROVAL_ALREADY_DECIDED): actor has already recorded a decision for this approval; waiting for additional approvers."
      );
      return;
    }
    try {
      const result = await api(
        `/v1/approvals/${encodeURIComponent(getCurrentApproval().approvalId)}/decisions`,
        {
          method: "POST",
          body: {
            choice,
            expectedTaskRev: getCurrentApproval().taskRev,
            expectedApprovalRev: getCurrentApproval().approvalRev,
            boundDigest: getCurrentApproval().boundDigest,
          },
          idempotencyKey: `ui-decision:${getCurrentApproval().approvalId}:${choice}:${getCurrentApproval().approvalRev}:${getCurrentApproval().taskRev}`,
        }
      );
      if (result && result.approvalState === "PENDING") {
        clearApprovalDecisionError();
        const required = clampQuorum(
          result.requiredApprovals !== undefined
            ? result.requiredApprovals
            : getCurrentApproval().requiredApprovals
        );
        const rawCount = Number(result.decisionCount);
        const count = Number.isFinite(rawCount)
          ? Math.max(0, Math.trunc(rawCount))
          : 1;
        const rawRemaining = Number(result.approvalsRemaining);
        const remaining = Number.isFinite(rawRemaining)
          ? Math.max(0, Math.trunc(rawRemaining))
          : Math.max(0, required - count);
        const message = `Decision ${choice} recorded (${count} of ${required} approvals required; ${remaining} remaining). The approval remains PENDING; waiting for additional approvers.`;
        setApprovalDecisionNotice(message);
        log(message);
        await loadApproval({ silent: true });
        await loadTask({ silent: true });
        await loadTasks({ silent: true });
        return;
      }
      clearApprovalDecisionError();
      clearApprovalDecisionNotice();
      log(`Decision ${choice} accepted: task ${result.taskPhase} ${result.taskRev}.`);
      await loadApproval({ silent: true });
      await loadTask({ silent: true });
      await loadTasks({ silent: true });
    } catch (error) {
      const mapped = approvalDecisionErrorMessage(error);
      clearApprovalDecisionNotice();
      setApprovalDecisionError(mapped.text, mapped.code);
      log(`Decision failed: ${error.message}`);
      if (mapped.refresh) {
        await loadTask({ silent: true });
        await loadTasks({ silent: true });
      }
    }
  }

  function getCreateDefaults() {
    return {
      clientTaskId: ($("clientTaskId") && $("clientTaskId").value.trim()) || "",
      projectId: ($("projectId") && $("projectId").value.trim()) || "",
      nodeId: ($("nodeId") && $("nodeId").value.trim()) || "",
      harness: ($("harness") && $("harness").value.trim()) || "",
      mode: ($("mode") && $("mode").value.trim()) || "MANAGED_WRITE",
      capabilityRef:
        ($("capabilityRef") && $("capabilityRef").value.trim()) || "K1",
      sopRef: ($("sopRef") && $("sopRef").value.trim()) || "issue-intake@1",
      customMakerChecker: isCustomMakerChecker() === true,
      requiredApprovals: (() => {
        try {
          return customQuorumValue();
        } catch {
          return 1;
        }
      })(),
    };
  }

  function buildCreateTaskRequest(options = {}) {
    const clientTaskId = String(
      options.clientTaskId !== undefined
        ? options.clientTaskId
        : ($("clientTaskId") && $("clientTaskId").value) || ""
    ).trim();
    let goal = options.goal;
    if (goal === undefined) {
      try {
        goal = JSON.parse(($("goal") && $("goal").value) || "");
      } catch {
        goal = null;
      }
    }
    const body = {
      clientTaskId,
      projectId: String(
        options.projectId !== undefined
          ? options.projectId
          : ($("projectId") && $("projectId").value.trim()) || ""
      ),
      nodeId: String(
        options.nodeId !== undefined
          ? options.nodeId
          : ($("nodeId") && $("nodeId").value.trim()) || ""
      ),
      harness: String(
        options.harness !== undefined
          ? options.harness
          : ($("harness") && $("harness").value.trim()) || ""
      ),
      mode: String(
        options.mode !== undefined
          ? options.mode
          : ($("mode") && $("mode").value.trim()) || ""
      ),
      capabilityRef: String(
        options.capabilityRef !== undefined
          ? options.capabilityRef
          : ($("capabilityRef") && $("capabilityRef").value.trim()) || ""
      ),
      sopRef: String(
        options.sopRef !== undefined
          ? options.sopRef
          : ($("sopRef") && $("sopRef").value.trim()) || ""
      ),
      goal,
    };
    const requestedPackId =
      typeof options.scenarioPackId === "string"
        ? options.scenarioPackId.trim()
        : "";
    const pack = requestedPackId
      ? getScenarioPackState().items.find((item) => item.id === requestedPackId) ||
        null
      : selectedScenarioPack();
    let idempotencyKey = `ui-task:${clientTaskId}`;
    if (pack) {
      body.scenarioPackId = pack.id;
      body.scenarioPackVersion = pack.version;
      idempotencyKey = `ui-task:${clientTaskId}:${pack.id}:${pack.version}`;
      return { body, idempotencyKey, clientTaskId, source: "scenario" };
    }
    const maker =
      options.customMakerChecker !== undefined
        ? options.customMakerChecker === true
        : isCustomMakerChecker() === true;
    if (maker) {
      const quorum = clampQuorum(
        options.requiredApprovals !== undefined
          ? options.requiredApprovals
          : customQuorumValue()
      );
      body.approvalPolicy =
        quorum > 1
          ? { makerChecker: true, requiredApprovals: quorum }
          : { makerChecker: true };
      idempotencyKey =
        quorum > 1
          ? `ui-task:${clientTaskId}:maker-checker:required:approvals:${quorum}`
          : `ui-task:${clientTaskId}:maker-checker:required`;
      return { body, idempotencyKey, clientTaskId, source: "custom-quorum" };
    }
    return { body, idempotencyKey, clientTaskId, source: "custom" };
  }

  return { decideApproval, createTask, holdTask, getCreateDefaults, buildCreateTaskRequest };
};
