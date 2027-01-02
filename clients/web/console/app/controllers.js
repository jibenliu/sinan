/*
 * Console controller wiring. Assembles the existing shell, panel, review and
 * action factories in their original order and returns the live controller
 * callbacks used by the entry lifecycle, events, history, project switching
 * and boot modules. The factories receive the entry module's late-bound
 * lifecycle callbacks as closures, matching the original assembly order.
 */

import { createAcceptanceReport } from "../actions/acceptance.js";
import { createApprovalActions } from "../actions/approval.js";
import { createSimpleAutoAdvance } from "../actions/auto.js";
import { createControlActions } from "../actions/control.js";
import { createTaskHandlers } from "../actions/dispatch.js";
import { createTaskDrafts } from "../actions/drafts.js";
import { createGoalDrafts } from "../actions/goal-draft.js";
import { createGoalActions } from "../actions/goal.js";
import { createHoldActions } from "../actions/hold.js";
import { createWorkbenchRefresh } from "../actions/refresh.js";
import { createSteerActions } from "../actions/steer.js";
import { createNodeLoader } from "../actions/takeover-nodes.js";
import { createTakeoverActions } from "../actions/takeover.js";
import { createActivityPanels } from "../panels/activity.js";
import { createApprovalDetail } from "../panels/approval-detail.js";
import { createApprovalsPanel } from "../panels/approvals.js";
import { createControlPanel } from "../panels/control.js";
import { createGoalPanel } from "../panels/goal.js";
import { createHandoffPanel } from "../panels/handoff.js";
import { createHoldPanel } from "../panels/hold.js";
import { createOverviewPanel } from "../panels/overview.js";
import { createSteerPanel } from "../panels/steer.js";
import { createTakeoverPanel } from "../panels/takeover.js";
import { createReviewActions } from "../review/actions.js";
import { createReviewContext } from "../review/context.js";
import { createDiffPanel } from "../review/diff.js";
import { createNoteActions } from "../review/note-actions.js";
import { createReviewNotes } from "../review/notes.js";
import { createChrome } from "../shell/chrome.js";
import { createWorkbenchCountdowns } from "../shell/countdowns.js";
import { createRootHandlers } from "../shell/events.js";
import { createNavigation } from "../shell/navigation.js";
import { createOverlays } from "../shell/overlays.js";
import { createPalette } from "../shell/palette.js";
import { createPreferences } from "../shell/preferences.js";
import { createProjectionController } from "../shell/projections.js";
import { createProjectManager } from "../shell/projects.js";
import { createRefreshController } from "../shell/refresh.js";
import { createTaskSelectors } from "../shell/session.js";
import { createShortcuts } from "../shell/shortcuts.js";
import { createWorkspaceTabs } from "../shell/tabs.js";
import { createTaskLists } from "../shell/tasks.js";
import { createTaskTitles } from "../shell/titles.js";
import { createUrls } from "../shell/url.js";
import { createViews } from "../shell/views.js";
import { createWizardHost } from "../shell/wizard.js";
import { createWorkbenchState } from "../shell/workbench-state.js";
import { createWorkbench } from "../shell/workbench.js";
import { createWorkspaceHeader } from "../shell/workspace.js";

export function createConsoleControllers(deps) {
  const {
    bridge, state, readWorkspace, readView, readTaskList, readConnection,
    isBooted, dismissDeepLinkNotice, invalidateWorkspace, selectWorkspaceApproval,
    activateWorkspaceTab, updateWorkspace, openWorkspace, enterCreate, leaveWorkspace,
    switchView, applyProjectInput, handleWizardCreated, handleWizardCancel,
    bindGlobalEvents, configureScheduler,
  } = deps;

  const { scenarioLabelFor, workbenchTask, wbTaskListRow } = createTaskSelectors({
    bridge, readWorkspace, readTaskList,
  });

  const { workspaceUrl, listUrl, createUrl } = createUrls({
    readWorkspace,
  });

  const { ensureWizard, destroyWizard } = createWizardHost({
    readWorkspace, bridge, handleWizardCreated, handleWizardCancel,
  });

  const { resolveRowTitle, needsTitleTask, scheduleTitlesForView, initializeTitleCache } = createTaskTitles({
    bridge, readView,
    renderView: (options) => renderView(options),
  });

  const acceptance = createAcceptanceReport({
    bridge, readWorkspace, workbenchTask,
    updateApprovals: () => {
      const task = workbenchTask();
      if (task) renderWorkbenchApprovals(task);
    },
    openTab: (tab) => setWorkspaceTab(tab, { userInitiated: true }),
    refresh: () => refreshWorkbenchAfterMutation(),
  });

  const {
    readProjections, loadWorkspacePanels, renderWorkspacePanels, resetWorkspacePanels,
    workspacePanelTaskId, fetchSopProjection, fetchEvidenceBundles, panelRefreshKey,
    lastPanelKey,
  } = createProjectionController({
    readWorkspace, workbenchTask, bridge, acceptance,
  });

  const { updateWorkbenchCountdownsInPlace } = createWorkbenchCountdowns({
    readWorkspace, workbenchTask, updateWorkspace,
  });

  const { renderCreateWorkspaceDetails, renderTaskWorkspaceDetails } = createWorkspaceHeader({
    readWorkspace, resolveRowTitle, scenarioLabelFor, readTaskList,
  });

  const { needsViewContent, taskViewsContent } = createTaskLists({
    resolveRowTitle, scenarioLabelFor, needsTitleTask, readView,
  });

  // Overlays, page refresh and preferences.

  const {
    buildStage4Overlays, stage4State, updateStage4OfflineBanner, peekStage4,
    closeStage4Overlays, overlayController, hasOpenStage4Overlay, openConfirmDialog,
    stageOverlayActive, cancelConfirmDialog, setOverlayOpenClass,
    cancelOpenStage3bConfirmations,
  } = createOverlays({
    readConnection,
    closePalette: (options) => closePalette(options),
    closeNeedsDock: (options) => closeNeedsDock(options),
    closeShortcuts: (options) => closeShortcuts(options),
    cancelReviewComposer: (options) => cancelReviewComposer(options),
    clearShortcutPrefix: () => clearShortcutPrefix(),
  });

  const { updateChrome, setNotice } = createChrome({
    readView, stage4State, updateStage4OfflineBanner,
    paletteDataSignature: () => paletteDataSignature(),
    renderPaletteResults: (options) => renderPaletteResults(options),
    renderNeedsDock: () => renderNeedsDock(),
    bridge,
  });

  const {
    syncCountdownDeadlines, updateCountdownsInPlace, updateGeneratedAtLabel, loadNodes,
    refreshStateFromBridge, manualRefresh, refreshCycle, refreshOverviewManual,
    loadMoreTasks, pollNow,
  } = createRefreshController({
    bridge, state,
    renderView: (options) => renderView(options),
    updateChrome, setNotice, resolveRowTitle, isBooted, updateWorkbenchCountdownsInPlace,
    updateWorkspace, workspacePanelTaskId, panelRefreshKey, lastPanelKey,
    loadWorkspacePanels, scheduleTitlesForView,
    ensureWorkbenchExtras: (options) => ensureWorkbenchExtras(options),
  });

  const { renderView, invalidateView } = createViews({
    readView, bridge, resolveRowTitle, needsTitleTask, updateWorkspace, ensureWizard,
    needsViewContent, taskViewsContent, syncCountdownDeadlines, updateCountdownsInPlace,
    updateGeneratedAtLabel, isBooted, loadNodes, scheduleTitlesForView,
  });

  const {
    toggleTheme, toggleLanguage, setLanguage, setThemePreference, toggleApproverQueue,
    applyDevActor, clearPreferences, setAutoRefresh, setApproverQueue, applyTheme,
    loadPreferencesForScope,
  } = createPreferences({
    state, bridge, setNotice, refreshStateFromBridge, updateChrome, renderView,
    buildTopbar: () => buildTopbar(),
    updateWorkspace, configureScheduler, refreshCycle, scheduleTitlesForView,
  });

  const { autoAdvanceSimpleTask } = createSimpleAutoAdvance({
    bridge, setNotice,
  });

  // Task drafts and workbench state.

  const {
    getDraftState, ensureDraftState, stage3bTaskState, rememberTaskPanel,
    stage3bTaskProject, reconcileTakeoverTarget,
  } = createTaskDrafts({
    readWorkspace,
  });

  const { goalDraftFor } = createGoalDrafts({
    ensureDraftState,
  });

  const { getWorkbench, rememberPanel, resetWorkbenchState } = createWorkbenchState({
    peekStage4, closeStage4Overlays, getDraftState,
    updateLegacyCardsToggle: () => updateLegacyCardsToggle(),
  });

  // Approval detail, diff and review memory.

  const {
    wbApprovalEntries, wbCurrentApprovalDetail, wbSelectedApprovalId, wbActiveDecision,
    renderApprovalTechnicalDetails,
  } = createApprovalDetail({
    readWorkspace, getWorkbench, wbTaskListRow, resolveRowTitle, scenarioLabelFor,
  });

  const {
    reviewMemoryFor, reviewContextFor, reviewUiState, reviewActiveApprovalId,
    reviewDecisionAnnotationsFor,
  } = createReviewContext({
    getWorkbench, workbenchTask, wbCurrentApprovalDetail, wbSelectedApprovalId, readWorkspace,
  });

  const { renderApprovalPreviewSection } = createDiffPanel({
    workbenchTask, reviewActiveApprovalId, reviewContextFor, reviewMemoryFor,
  });

  const {
    applyReviewNoteControls, renderApprovalReviewNoteSection, reviewDecisionBatchFor,
    reviewNoteApprovalState, reviewNoteCommentsFor, renderReviewNoteRefs,
    reviewNoteComposedFor,
  } = createReviewNotes({
    stage4State, reviewContextFor, reviewMemoryFor, workbenchTask, reviewActiveApprovalId,
  });

  const { renderWorkbenchApprovals } = createApprovalsPanel({
    acceptance, readWorkspace, getWorkbench, wbApprovalEntries, wbCurrentApprovalDetail,
    wbSelectedApprovalId, reviewMemoryFor, reviewContextFor, reviewUiState,
    wbActiveDecision, scenarioLabelFor, renderApprovalPreviewSection,
    renderApprovalReviewNoteSection, renderApprovalTechnicalDetails, rememberPanel,
  });

  // Task sections and takeover candidates.

  const { renderWorkbenchHold } = createHoldPanel({
    getWorkbench,
  });

  const { renderWorkbenchActivity, renderWorkbenchContext } = createActivityPanels({
    getWorkbench, rememberPanel,
  });

  const { renderWorkbenchHandoff } = createHandoffPanel({
    getWorkbench, rememberPanel,
  });

  const { renderWorkbenchGoal, refreshGoalDerivedDom } = createGoalPanel({
    getDraftState, goalDraftFor, stage3bTaskState, readWorkspace, scenarioLabelFor,
    rememberTaskPanel, getWorkbench,
  });

  const { renderWorkbenchControls } = createControlPanel({
    readWorkspace, getDraftState, stage3bTaskState, rememberTaskPanel,
  });

  const { renderWorkbenchSteer } = createSteerPanel({
    readWorkspace, getDraftState, stage3bTaskState, rememberTaskPanel,
  });

  const { renderWorkbenchTakeover } = createTakeoverPanel({
    readWorkspace, getDraftState, stage3bTaskState, stage3bTaskProject,
    reconcileTakeoverTarget, rememberTaskPanel, workbenchTask,
    loadStage3bNodes: (task, options) => loadStage3bNodes(task, options),
  });

  const { loadStage3bNodes } = createNodeLoader({
    getDraftState, stage3bTaskProject, renderWorkbenchTakeover, bridge, workbenchTask,
  });

  // Approval and review actions.

  const {
    refreshWorkbenchAfterMutation, loadWorkbenchActivity, loadWorkbenchContextAudit,
    refreshStage3bAfterMutation, ensureWorkbenchExtras,
  } = createWorkbenchRefresh({
    readWorkspace, bridge, workbenchTask, getWorkbench,
    renderWorkbench: () => renderWorkbench(),
    refreshStateFromBridge, invalidateWorkspace, loadWorkspacePanels, updateChrome,
    updateWorkspace, loadStage3bNodes,
  });

  const {
    selectWorkbenchApproval, openDecisionVetoConfirm, submitWorkbenchDecision,
  } = createApprovalActions({
    acceptance, workbenchTask, getWorkbench, readWorkspace,
    renderWorkbench: () => renderWorkbench(),
    bridge, refreshStateFromBridge, selectWorkspaceApproval, workspaceUrl,
    invalidateWorkspace, loadWorkspacePanels, updateWorkspace, wbCurrentApprovalDetail,
    reviewDecisionAnnotationsFor, refreshWorkbenchAfterMutation, reviewDecisionBatchFor,
    scenarioLabelFor, openConfirmDialog,
  });

  const { openHoldConfirm } = createHoldActions({
    getWorkbench,
    renderWorkbench: () => renderWorkbench(),
    bridge, refreshWorkbenchAfterMutation, openConfirmDialog, workbenchTask,
  });

  const {
    onStage6DisclosureToggle, handleOverviewAction, currentWorkspaceTab,
    updateWorkspaceTabs, maybeSelectDefaultApproval, setWorkspaceTab, focusWorkbenchSection,
    applyWorkspaceTabDom,
  } = createWorkspaceTabs({
    readWorkspace, workbenchTask, getWorkbench, activateWorkspaceTab, loadWorkbenchActivity,
    loadWorkbenchContextAudit, wbApprovalEntries, selectWorkbenchApproval,
  });

  const { renderWorkbenchOverview, renderOverviewHandoffSummary } = createOverviewPanel({
    bridge, canRecheck: () => projectManager.getCapabilities().canAddProject,
    readWorkspace, getWorkbench, readProjections, resolveRowTitle, scenarioLabelFor,
    handleOverviewAction, rememberPanel, wbTaskListRow,
  });

  const { handleReviewBatchSend, handleReviewNoteAction, handleReviewUiAction } = createNoteActions({
    workbenchTask, reviewNoteApprovalState, reviewNoteCommentsFor, applyReviewNoteControls,
    handleReviewCommentAction: (element, event) => handleReviewCommentAction(element, event),
    renderReviewNoteRefs, reviewNoteComposedFor, goalDraftFor, setWorkspaceTab,
    renderWorkbenchGoal, stage3bTaskState, renderWorkbenchSteer,
  });

  const {
    cancelReviewComposer, reviewCanUseShortcut, navigateReviewChange, rerenderReviewView,
    openReviewCommentForShortcut, handleReviewCommentAction,
  } = createReviewActions({
    getWorkbench, workbenchTask, renderWorkbenchApprovals, reviewContextFor,
    reviewActiveApprovalId, reviewMemoryFor, overlayController, reviewUiState,
    selectWorkbenchApproval, handleReviewBatchSend, handleReviewNoteAction,
    applyReviewNoteControls, currentWorkspaceTab, hasOpenStage4Overlay,
  });

  // Goal revision, control commands and workbench routing.

  const {
    goalDraftMutated, compileGoalCandidate, applyGoalJson, resetGoalDraft, openGoalConfirm,
  } = createGoalActions({
    goalDraftFor, stage3bTaskState, renderWorkbenchGoal, bridge, workbenchTask,
    readWorkspace, refreshGoalDerivedDom, refreshStage3bAfterMutation, getDraftState,
    renderWorkbenchOverview, openConfirmDialog,
  });

  const { openControlConfirmDialog } = createControlActions({
    stage3bTaskState, renderWorkbenchControls, openConfirmDialog, workbenchTask,
    refreshStage3bAfterMutation, bridge,
  });

  const { openSteerConfirm } = createSteerActions({
    stage3bTaskState, renderWorkbenchSteer, bridge, workbenchTask,
    refreshStage3bAfterMutation, openConfirmDialog,
  });

  const { openTakeoverConfirm } = createTakeoverActions({
    stage3bTaskState, renderWorkbenchTakeover, stage3bTaskProject, getDraftState,
    openConfirmDialog, workbenchTask, refreshStage3bAfterMutation, bridge,
    renderWorkbenchHandoff, stageOverlayActive, cancelConfirmDialog,
  });

  const {
    onStage3bToggle, renderWorkbenchStage3b, handleStage3bAction, onStage3bInput,
    onStage3bChange,
  } = createTaskHandlers({
    readWorkspace, workbenchTask, ensureDraftState, getDraftState, renderWorkbenchGoal,
    renderWorkbenchControls, renderWorkbenchSteer, renderWorkbenchTakeover, goalDraftFor,
    goalDraftMutated, compileGoalCandidate, stage3bTaskState, applyGoalJson, resetGoalDraft,
    openGoalConfirm, openControlConfirmDialog, openSteerConfirm, loadStage3bNodes,
    openTakeoverConfirm, refreshGoalDerivedDom, getWorkbench,
  });

  const { updateLegacyCardsToggle, renderWorkbench, handleWorkbenchAction } = createWorkbench({
    readWorkspace, getWorkbench, workbenchTask, renderWorkbenchStage3b, updateWorkspaceTabs,
    renderWorkbenchOverview, renderWorkbenchApprovals, renderWorkbenchActivity,
    renderWorkbenchContext, renderWorkbenchHandoff, renderOverviewHandoffSummary,
    renderWorkbenchHold, maybeSelectDefaultApproval, handleStage3bAction, openHoldConfirm,
    wbCurrentApprovalDetail, selectWorkbenchApproval, openDecisionVetoConfirm,
    reviewDecisionBatchFor, submitWorkbenchDecision, loadWorkbenchActivity,
    loadWorkbenchContextAudit,
  });

  // Global navigation and delegated input.

  const {
    openPalette, paletteDataSignature, renderPaletteResults, closePalette,
    selectPaletteItem, movePaletteActive,
  } = createPalette({
    readView, resolveRowTitle, scenarioLabelFor, needsTitleTask, workbenchTask, stage4State,
    enterCreate, closeStage4Overlays,
    clearShortcutPrefix: () => clearShortcutPrefix(),
    setOverlayOpenClass, overlayController, manualRefresh, toggleTheme, toggleLanguage,
    bridge,
    openShortcuts: () => openShortcuts(),
    switchView, setWorkspaceTab, focusWorkbenchSection, openWorkspace,
  });

  const {
    openNeedsDock, openShortcuts, renderNeedsDock, closeNeedsDock, closeShortcuts,
    clearShortcutPrefix, onStage4Keydown,
  } = createShortcuts({
    stage4State, closeStage4Overlays, setOverlayOpenClass, overlayController,
    needsTitleTask, resolveRowTitle, readView, manualRefresh, switchView, closePalette,
    openPalette, reviewCanUseShortcut, navigateReviewChange, selectPaletteItem,
    currentWorkspaceTab, reviewUiState, cancelReviewComposer, rerenderReviewView,
    movePaletteActive, enterCreate, openReviewCommentForShortcut,
  });

  const { onRootClick, onRootInput, onRootChange, onRootKeydown } = createRootHandlers({
    openWorkspace, readView, renderView, switchView, handleReviewUiAction,
    handleWorkbenchAction, setWorkspaceTab, setLanguage, setThemePreference,
    dismissDeepLinkNotice, renderTaskWorkspaceDetails, peekStage4, stage4State,
    closeNeedsDock, leaveWorkspace, enterCreate, openNeedsDock, fetchSopProjection,
    fetchEvidenceBundles, manualRefresh, refreshOverviewManual, loadNodes, toggleLanguage,
    toggleTheme, loadMoreTasks, toggleApproverQueue, applyDevActor, clearPreferences,
    onStage3bInput, reviewUiState, workbenchTask, reviewNoteApprovalState,
    applyReviewNoteControls, onStage3bChange, rerenderReviewView, applyProjectInput,
    setAutoRefresh, setApproverQueue, hasOpenStage4Overlay, cancelOpenStage3bConfirmations,
    bridge, refreshStage3bAfterMutation,
  });

  const projectManager = createProjectManager({
    bridge,
    readState: () => state,
    onSelectProject: (projectId) => applyProjectInput(projectId),
    setNotice,
  });

  const { buildTopbar, mountShell } = createNavigation({
    readView, openNeedsDock, openShortcuts, openPalette, buildStage4Overlays, onRootClick,
    onRootInput, onRootChange, onStage3bToggle, onStage6DisclosureToggle, onRootKeydown,
    bindGlobalEvents, projectManager,
  });

  return {
    scenarioLabelFor, workbenchTask, wbTaskListRow, workspaceUrl, listUrl, createUrl, ensureWizard,
    destroyWizard, resolveRowTitle, needsTitleTask, scheduleTitlesForView, initializeTitleCache,
    readProjections, loadWorkspacePanels, renderWorkspacePanels, resetWorkspacePanels,
    workspacePanelTaskId, fetchSopProjection, fetchEvidenceBundles, panelRefreshKey, lastPanelKey,
    updateWorkbenchCountdownsInPlace, renderCreateWorkspaceDetails, renderTaskWorkspaceDetails,
    needsViewContent, taskViewsContent, buildStage4Overlays, stage4State,
    updateStage4OfflineBanner, peekStage4, closeStage4Overlays, overlayController,
    hasOpenStage4Overlay, openConfirmDialog, stageOverlayActive, cancelConfirmDialog,
    setOverlayOpenClass, cancelOpenStage3bConfirmations, updateChrome, setNotice,
    syncCountdownDeadlines, updateCountdownsInPlace, updateGeneratedAtLabel, loadNodes,
    refreshStateFromBridge, manualRefresh, refreshCycle, refreshOverviewManual, loadMoreTasks,
    pollNow, renderView, invalidateView, toggleTheme, toggleLanguage, setLanguage,
    setThemePreference, toggleApproverQueue, applyDevActor, clearPreferences, setAutoRefresh,
    setApproverQueue, applyTheme, loadPreferencesForScope, autoAdvanceSimpleTask, getDraftState,
    ensureDraftState, stage3bTaskState, rememberTaskPanel, stage3bTaskProject,
    reconcileTakeoverTarget, goalDraftFor, getWorkbench, rememberPanel, resetWorkbenchState,
    wbApprovalEntries, wbCurrentApprovalDetail, wbSelectedApprovalId, wbActiveDecision,
    renderApprovalTechnicalDetails, reviewMemoryFor, reviewContextFor, reviewUiState,
    reviewActiveApprovalId, reviewDecisionAnnotationsFor, renderApprovalPreviewSection,
    applyReviewNoteControls, renderApprovalReviewNoteSection, reviewDecisionBatchFor,
    reviewNoteApprovalState, reviewNoteCommentsFor, renderReviewNoteRefs, reviewNoteComposedFor,
    renderWorkbenchApprovals, renderWorkbenchHold, renderWorkbenchActivity, renderWorkbenchContext,
    renderWorkbenchHandoff, renderWorkbenchGoal, refreshGoalDerivedDom, renderWorkbenchControls,
    renderWorkbenchSteer, renderWorkbenchTakeover, loadStage3bNodes, refreshWorkbenchAfterMutation,
    loadWorkbenchActivity, loadWorkbenchContextAudit, refreshStage3bAfterMutation,
    ensureWorkbenchExtras, selectWorkbenchApproval, openDecisionVetoConfirm,
    submitWorkbenchDecision, openHoldConfirm, onStage6DisclosureToggle, handleOverviewAction,
    currentWorkspaceTab, updateWorkspaceTabs, maybeSelectDefaultApproval, setWorkspaceTab,
    focusWorkbenchSection, applyWorkspaceTabDom, renderWorkbenchOverview,
    renderOverviewHandoffSummary, handleReviewBatchSend, handleReviewNoteAction,
    handleReviewUiAction, cancelReviewComposer, reviewCanUseShortcut, navigateReviewChange,
    rerenderReviewView, openReviewCommentForShortcut, handleReviewCommentAction, goalDraftMutated,
    compileGoalCandidate, applyGoalJson, resetGoalDraft, openGoalConfirm, openControlConfirmDialog,
    openSteerConfirm, openTakeoverConfirm, onStage3bToggle, renderWorkbenchStage3b,
    handleStage3bAction, onStage3bInput, onStage3bChange, updateLegacyCardsToggle, renderWorkbench,
    handleWorkbenchAction, openPalette, paletteDataSignature, renderPaletteResults, closePalette,
    selectPaletteItem, movePaletteActive, openNeedsDock, openShortcuts, renderNeedsDock,
    closeNeedsDock, closeShortcuts, clearShortcutPrefix, onStage4Keydown, onRootClick, onRootInput,
    onRootChange, onRootKeydown, buildTopbar, mountShell, acceptance, projectManager,
  };
}
