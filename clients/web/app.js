// The preceding defer scripts only declare factories. Build one client here,
// then expose just ACBridge to the module console. Navigation callbacks always
// read the current selection, including after an asynchronous request settles.
(() => {
  const navigation = {
    getCurrentTask: () => selection.getCurrentTask(),
    getCurrentApproval: () => selection.getCurrentApproval(),
    loadTask: (...args) => selection.loadTask(...args),
    loadApproval: (...args) => selection.loadApproval(...args),
    openOverviewQueueItem: (...args) => selection.openOverviewQueueItem(...args),
  };

  function renderRunControls(task) {
    controls.renderTaskControl(task);
    steer.renderSteer(task);
    takeover.renderTakeover(task);
  }

  const common = createEngineCommon();
  const { $ } = common;
  const client = createEngineApi({ common });
  const links = createLegacyLinks({ common, navigation });
  const issues = createLegacyIssues({ common });
  const notices = createLegacyNotices({ common, navigation });
  const preview = createLegacyPreview({ common });
  const handoff = createLegacyHandoff({ common });
  const audit = createLegacyAudit({ client, common, navigation });
  const goal = createEngineGoal({ common });
  const compiler = createLegacyCompiler({
    common, goal, client, navigation, notices,
    onRevisionEdited: () => revision.markRevisionEdited(),
  });
  const scenarios = createLegacyScenarios({
    common, client,
    onCatalogLoaded: () => tasks.refreshTaskListBadges(),
  });
  const tasks = createLegacyTasks({ common, client, scenarios, navigation, issues });
  const revision = createEngineRevision({
    notices, common, compiler, navigation, client, tasks,
  });
  const controls = createEngineControls({
    client, navigation, common, notices, tasks, renderRunControls,
  });
  const steer = createEngineSteer({
    common, controls, preview, navigation, notices, client, tasks,
  });
  const takeover = createEngineTakeover({
    controls, common, navigation, client, preview, handoff, notices, tasks,
  });
  const taskDetails = createLegacyTaskDetails({ common, issues, scenarios, navigation });
  const approval = createLegacyApproval({
    taskDetails, client, navigation, tasks, common, preview, issues,
    decideApproval: (choice) => submit.decideApproval(choice),
  });
  const overview = createLegacyOverview({ common, scenarios, issues, navigation, client });
  const selection = createEngineSelection({
    common, links, notices, approval, client, taskDetails, steer, takeover, revision,
    controls, handoff, audit, overview, renderRunControls,
    onSelectionChanged: () => ACBridge.emit("state", ACBridge.snapshot()),
  });
  const refresh = createEngineRefresh({ overview, selection, tasks, common });
  const submit = createEngineSubmit({
    selection, common, notices, client, tasks, scenarios, approval,
  });

  function registerServiceWorker() {
    const serviceWorker = globalThis.navigator?.serviceWorker;
    if (!serviceWorker) return;
    serviceWorker.register("/sw.js").catch((error) => {
      common.logOnce("sw", `Offline shell unavailable: ${error.message}`);
    });
  }

  document.addEventListener("DOMContentLoaded", async () => {
    $("sampleGoal").addEventListener("click", scenarios.sampleGoal);
    $("loadNodes").addEventListener("click", tasks.loadNodes);
    $("loadTasks").addEventListener("click", () =>
      tasks.loadTasks({ approverQueue: false })
    );
    $("loadApproverQueue").addEventListener("click", () =>
      tasks.loadTasks({ approverQueue: true })
    );
    $("createTask").addEventListener("click", submit.createTask);
    if ($("harness")) {
      $("harness").addEventListener("input", scenarios.syncLegacyHarnessState);
      scenarios.syncLegacyHarnessState();
    }
    $("createMakerChecker").addEventListener("change", scenarios.onCreateMakerCheckerChange);
    $("createRequiredApprovals").addEventListener(
      "change",
      scenarios.onRequiredApprovalsChange
    );
    $("scenarioPackSelect").addEventListener("change", scenarios.onScenarioPackChange);
    $("refreshScenarioPacksButton").addEventListener("click", () =>
      scenarios.loadScenarioPacks({ manual: true })
    );
    $("goal").addEventListener("input", scenarios.onGoalEditorInput);
    $("newClientTaskId").addEventListener("click", () => {
      const next = common.rotateClientTaskId();
      common.log(`New clientTaskId: ${next}`);
    });
    $("loadTask").addEventListener("click", () => selection.loadTask());
    $("holdTask").addEventListener("click", submit.holdTask);
    $("requestStopButton").addEventListener("click", () =>
      controls.requestTaskControl("REQUEST_STOP")
    );
    $("cancelRunButton").addEventListener("click", () =>
      controls.requestTaskControl("CANCEL_RUN")
    );
    $("replanButton").addEventListener("click", () =>
      controls.requestTaskControl("REQUEST_REPLAN")
    );
    $("retryStopButton").addEventListener("click", () =>
      controls.requestRetryControl("REQUEST_STOP")
    );
    $("retryCancelButton").addEventListener("click", () =>
      controls.requestRetryControl("CANCEL_RUN")
    );
    $("controlConfirmButton").addEventListener("click", controls.confirmPendingControl);
    $("controlConfirmCancelButton").addEventListener(
      "click",
      controls.cancelPendingControl
    );
    $("refreshContextAuditButton").addEventListener("click", () =>
      audit.loadContextAudit({ reset: true, manual: true, task: selection.getCurrentTask() })
    );
    $("loadMoreContextAuditButton").addEventListener("click", () =>
      audit.loadContextAudit({ reset: false, manual: true, task: selection.getCurrentTask() })
    );
    $("sendSteerButton").addEventListener("click", steer.sendSteer);
    $("clearSteerButton").addEventListener("click", () =>
      steer.clearSteerForm({ logClear: true })
    );
    $("steerInstruction").addEventListener("input", steer.onSteerInput);
    $("takeoverButton").addEventListener("click", takeover.openTakeoverConfirm);
    $("takeoverConfirmButton").addEventListener("click", takeover.confirmTakeover);
    $("takeoverCancelButton").addEventListener(
      "click",
      takeover.cancelTakeoverConfirm
    );
    $("takeoverTargetNode").addEventListener("change", takeover.onTakeoverTargetChange);
    $("takeoverRefreshNodesButton").addEventListener("click", takeover.refreshTakeoverNodes);
    $("takeoverConfirmCheckbox").addEventListener("change", () => {
      const alertEl = $("takeoverAlert");
      if (alertEl && alertEl.dataset.kind === "validation") {
        takeover.clearTakeoverError();
      }
    });
    $("takeoverReason").addEventListener("input", () => {
      const alertEl = $("takeoverAlert");
      if (alertEl && alertEl.dataset.kind === "validation") {
        takeover.clearTakeoverError();
      }
    });
    $("reviseGoalButton").addEventListener("click", revision.reviseGoal);
    $("resetRevisionForm").addEventListener("click", revision.resetRevisionForm);
    $("compileGoalButton").addEventListener("click", compiler.compileGoalCandidates);
    $("goalCompilerRequirement").addEventListener(
      "input",
      compiler.onGoalCompilerRequirementInput
    );
    $("applySelectedClausesButton").addEventListener(
      "click",
      compiler.applySelectedCompilerClauses
    );
    $("loadSuggestedGoalButton").addEventListener(
      "click",
      compiler.loadSuggestedGoalIntoEditor
    );
    $("loadTaskEvents").addEventListener("click", selection.loadTaskEvents);
    $("loadApproval").addEventListener("click", () => selection.loadApproval());
    $("copyApprovalLink").addEventListener("click", links.copyApprovalLink);
    $("copyTaskLink").addEventListener("click", links.copyTaskLink);
    $("taskId").addEventListener("input", selection.onDeepLinkInputChanged);
    $("approvalId").addEventListener("input", selection.onDeepLinkInputChanged);
    $("refreshOverviewButton").addEventListener("click", () =>
      overview.loadOverview({ silent: false })
    );
    $("projectId").addEventListener("change", () => {
      overview.loadOverview({ silent: false });
    });
    $("autoRefresh").addEventListener("change", refresh.syncTaskRefresh);
    $("actor").addEventListener("input", approval.onActorChanged);
    $("actor").addEventListener("change", approval.onActorChanged);
    if (!$("goal").value) scenarios.sampleGoal();
    scenarios.renderMakerCheckerControls();
    await client.loadIdentity();
    tasks.initializeQueue();
    const deepLink = selection.applyDeepLinkPrefill();
    await Promise.all([
      tasks.loadTasks(),
      scenarios.loadScenarioPacks(),
      overview.loadOverview({ silent: true, initial: true }),
    ]);
    await selection.loadDeepLink(deepLink);
    registerServiceWorker();
    if ($("autoRefresh").checked) refresh.syncTaskRefresh();
    if (typeof acBridgeReadyResolve === "function") acBridgeReadyResolve();
  });

  /*
   * Stage 1 console bridge (ADR-001).
   *
   * Minimal, VM-safe surface consumed by clients/web/console/*. The legacy
   * operation engine remains the single API client and state owner; the console
   * only reads snapshots and invokes these actions. No browser globals beyond
   * guarded location/history access are assumed here.
   */
  let acBridgeReadyResolve = null;
  const acBridgeReady = new Promise((resolve) => {
    acBridgeReadyResolve = resolve;
  });
  const acBridgeListeners = new Map();
  const ACBridge = {
    version: "1.0",
    ready: () => acBridgeReady,
    on(type, listener) {
      if (typeof listener !== "function") return () => {};
      const entries = acBridgeListeners.get(type) || [];
      entries.push(listener);
      acBridgeListeners.set(type, entries);
      return () => {
        const next = (acBridgeListeners.get(type) || []).filter(
          (entry) => entry !== listener
        );
        acBridgeListeners.set(type, next);
      };
    },
    emit(type, payload) {
      for (const listener of (acBridgeListeners.get(type) || []).slice()) {
        try {
          listener(payload);
        } catch {
          // Listener errors must never break legacy operations.
        }
      }
    },
    getIdentity() {
      return { ...client.getWebIdentity() };
    },
    getCurrentTask() {
      return selection.getCurrentTask();
    },
    getCurrentApproval() {
      return selection.getCurrentApproval();
    },
    getTaskList() {
      return tasks.getTaskListItems().slice();
    },
    getOverview() {
      return { ...overview.getOverviewState() };
    },
    getScenarioPacks() {
      return {
        ...scenarios.getScenarioPackState(),
        items: scenarios.getScenarioPackState().items.slice(),
      };
    },
    getProject() {
      return ($("projectId") && $("projectId").value.trim()) || "";
    },
    getActor() {
      return client.actor();
    },
    getDeepLink() {
      return links.parseDeepLinkFromLocation();
    },
    buildDeepLinkUrl(options = {}) {
      return links.buildDeepLinkUrl(options);
    },
    parseDeepLinkFromLocation() {
      return links.parseDeepLinkFromLocation();
    },
    normalizeGoalCompilerResponse(raw) {
      return goal.normalizeGoalCompilerResponse(raw);
    },
    scenarioPrefill: scenarios.scenarioPrefill,
    scenarioPrefillDraft(pack) {
      return ACBridge.scenarioPrefill(pack);
    },
    rotateClientTaskId() {
      return common.rotateClientTaskId();
    },
    nextClientTaskId(previous = "") {
      return common.freshClientTaskId(String(previous || ""));
    },
    getCreateDefaults: submit.getCreateDefaults,
    buildCreateTaskRequest: submit.buildCreateTaskRequest,
    async api(path, options) {
      return client.api(path, options);
    },
    async refreshAll() {
      await refresh.refreshTaskView({ silent: true });
      return ACBridge.snapshot();
    },
    async refreshTaskView(options = {}) {
      await refresh.refreshTaskView({ silent: true, ...options });
      return ACBridge.snapshot();
    },
    async loadTasks(options = {}) {
      await tasks.loadTasks(options);
      return ACBridge.getTaskList();
    },
    getTaskListPage() {
      return { ...tasks.getTaskListPage() };
    },
    async loadMoreTasks() {
      const page = ACBridge.getTaskListPage();
      if (!page.hasMore || !page.nextCursor) {
        return {
          ok: false,
          reason: "no-more",
          page,
          tasks: ACBridge.getTaskList(),
        };
      }
      await tasks.loadTasks({
        silent: true,
        afterCursor: page.nextCursor,
        append: true,
      });
      return {
        ok: true,
        page: ACBridge.getTaskListPage(),
        tasks: ACBridge.getTaskList(),
      };
    },
    async loadApproverQueue(projectId = null) {
      await tasks.loadTasks({ approverQueue: true, projectId });
      return ACBridge.getTaskList();
    },
    async loadMyTasks() {
      await tasks.loadTasks({ approverQueue: false });
      return ACBridge.getTaskList();
    },
    async loadOverview(options = {}) {
      await overview.loadOverview(options);
      return ACBridge.getOverview();
    },
    async loadScenarioPacks(options = {}) {
      await scenarios.loadScenarioPacks(options);
      return ACBridge.getScenarioPacks();
    },
    async loadNodes() {
      const rawProject = ACBridge.getProject() || "";
      if (!rawProject) return [];
      const project = encodeURIComponent(rawProject);
      const result = await client.api(`/v1/projects/${project}/nodes`);
      return Array.isArray(result.nodes) ? result.nodes : [];
    },
    async setProject(value) {
      const project = links.safeDeepLinkId(String(value || "").trim(), {
        project: true,
      });
      if (!project || !$("projectId")) {
        return { ok: false, error: "invalid project id" };
      }
      $("projectId").value = project;
      await Promise.all([
        tasks.loadTasks({ silent: true }),
        overview.loadOverview({ silent: true, projectId: project }),
      ]);
      ACBridge.emit("state", ACBridge.snapshot());
      return { ok: true, project };
    },
    async setActor(value) {
      if (client.getWebIdentity().mode !== "dev") {
        return { ok: false, error: "actor is read-only in trusted mode" };
      }
      const next = String(value || "").trim().slice(0, 128);
      if (!next || !$("actor")) {
        return { ok: false, error: "invalid actor id" };
      }
      $("actor").value = next;
      if (typeof approval.onActorChanged === "function") approval.onActorChanged();
      // Actor-scoped overview/queue must be reloaded with the task list so the
      // console never shows the previous actor's Needs-you queue or metrics.
      await Promise.all([
        tasks.loadTasks({ silent: true }),
        overview.loadOverview({ silent: true }),
      ]);
      ACBridge.emit("state", ACBridge.snapshot());
      return { ok: true, actor: next };
    },
    setAutoRefresh(enabled) {
      const checkbox = $("autoRefresh");
      if (!checkbox) return { ok: false };
      checkbox.checked = enabled === true;
      refresh.syncTaskRefresh();
      return { ok: true, enabled: checkbox.checked };
    },
    legacyUrl() {
      const params = new URLSearchParams();
      params.set("legacy", "1");
      const project = ACBridge.getProject();
      if (project) params.set("project", project);
      const task = ($("taskId") && $("taskId").value.trim()) || "";
      const approval = ($("approvalId") && $("approvalId").value.trim()) || "";
      if (task) params.set("task", task);
      if (approval) params.set("approval", approval);
      const base = links.deepLinkOriginPath() || "/";
      return `${base}?${params.toString()}`;
    },
    openLegacy() {
      const url = ACBridge.legacyUrl();
      try {
        if (globalThis.location && typeof globalThis.location === "object") {
          if (typeof globalThis.location.assign === "function") {
            globalThis.location.assign(url);
          } else {
            globalThis.location.href = url;
          }
        }
      } catch {
        // Returning the URL still lets callers navigate without location access.
      }
      return url;
    },
    clearSelection: selection.clearSelection,
    updateCountdowns() {
      taskDetails.updateLegacyCountdowns();
      return { ok: true };
    },
    openTask: selection.openTask,
    openApproval: selection.openApproval,
    refreshTask: selection.refreshTask,
    snapshot() {
      return {
        identity: ACBridge.getIdentity(),
        project: ACBridge.getProject(),
        actor: ACBridge.getActor(),
        taskList: ACBridge.getTaskList(),
        currentTask: selection.getCurrentTask(),
        currentApproval: selection.getCurrentApproval(),
        overview: ACBridge.getOverview(),
        scenarioPacks: ACBridge.getScenarioPacks(),
      };
    },
  };

  globalThis.ACBridge = ACBridge;
})();
