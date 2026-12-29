// Own hard control confirmation, retry keys, command tracking and run epochs.
// Implementation is split into classic engine modules under engine/controls/
// (specs.js, model.js, view.js, actions.js) loaded before this facade; the
// public createEngineControls API is unchanged.
const createEngineControls = ({
  client, navigation, common, notices, tasks, renderRunControls,
}) => {
  const state = {
    trackedControl: null,
    pendingControl: null,
    retryQueued: null,
    controlRequestInFlight: false,
    controlEpochCache: new Map(),
  };
  const specs = createEngineControlSpecs();
  const model = createEngineControlModel({
    client, navigation, common, notices, tasks, renderRunControls, specs, state,
  });
  const view = createEngineControlView({ common, specs, model, state });
  const actions = createEngineControlActions({
    client, navigation, common, notices, tasks, renderRunControls, specs, model, view, state,
  });

  return {
    runEpochFor: model.runEpochFor,
    controlReceiptDetails: model.controlReceiptDetails,
    STEER_PHASES: specs.STEER_PHASES,
    latestSteerControlFor: model.latestSteerControlFor,
    latestHardControlFor: model.latestHardControlFor,
    controlCommandBusy: model.controlCommandBusy,
    isControlInFlight: model.isControlInFlight,
    controlKindLabel: specs.controlKindLabel,
    STEER_KIND: specs.STEER_KIND,
    renderTaskControl: view.renderTaskControl,
    trackControl: model.trackControl,
    trackedControlFallbackFor: model.trackedControlFallbackFor,
    syncTrackedControls: model.syncTrackedControls,
    loadControlContext: model.loadControlContext,
    requestTaskControl: actions.requestTaskControl,
    requestRetryControl: actions.requestRetryControl,
    confirmPendingControl: actions.confirmPendingControl,
    cancelPendingControl: actions.cancelPendingControl,
  };
};
