/*
 * Stage 23 (B9 code health): frozen registry of stable console DOM ids.
 *
 * Semantic key -> existing DOM id. This is a documentation + reuse boundary
 * for new code and tests; it is NOT a query framework, does not scan/modify
 * the DOM, and does not change any behavior. Values are unique and are the
 * real ids that main.js renders (Stage 19/21 render helpers import this map).
 *
 * Add new stable ids here (and use SELECTORS.<key> in new render code); keep
 * the object frozen. Existing ids stay literal in older render code until a
 * safe incremental extraction — do not mass-rename or query via the map.
 */
export const SELECTORS = Object.freeze({
  // Stage 19: DONE delivery guidance (inside Overview Technical details).
  deliveryGuidance: "consoleDeliveryGuidance",
  deliveryGuidanceTitle: "consoleDeliveryGuidanceTitle",
  deliveryCommand: "consoleDeliveryCommand",
  deliveryCommandCopy: "consoleDeliveryCommandCopy",
  deliveryCommandCopyStatus: "consoleDeliveryCommandCopyStatus",
  deliveryGuidanceLimits: "consoleDeliveryGuidanceLimits",
  deliveryGuidanceDocs: "consoleDeliveryGuidanceDocs",

  // Stage 21: takeover FAILED → BLOCKED guidance (Overview blocked area).
  takeoverBlockedGuidance: "consoleTakeoverBlockedGuidance",
  takeoverBlockedGuidanceTitle: "consoleTakeoverBlockedGuidanceTitle",
  takeoverBlockedError: "consoleTakeoverBlockedError",
  takeoverBlockedSource: "consoleTakeoverBlockedSource",
  takeoverBlockedTarget: "consoleTakeoverBlockedTarget",
  takeoverBlockedNoRetry: "consoleTakeoverBlockedNoRetry",
  takeoverBlockedNextSteps: "consoleTakeoverBlockedNextSteps",
  takeoverBlockedDocs: "consoleTakeoverBlockedDocs",
  takeoverBlockedOperatorNote: "consoleTakeoverBlockedOperatorNote",
  takeoverBlockedCopy: "consoleTakeoverBlockedCopy",
  takeoverBlockedCopyStatus: "consoleTakeoverBlockedCopyStatus",

  // Overview hero + Technical details (Stage 8 default layer / Stage 16).
  overviewHero: "consoleOverviewHero",
  overviewTechnicalDetails: "consoleOverviewTechnicalDetails",
  overviewTechnicalDetailsSummary: "consoleOverviewTechnicalDetailsSummary",
  overviewTechnicalJson: "consoleOverviewTechnicalJson",
  overviewPrimary: "consoleOverviewPrimary",
  overviewAdvisory: "consoleOverviewAdvisory",
  workbenchOverview: "consoleWorkbenchOverview",

  // Stage 16: approval attention badge + Jump Palette.
  needsCount: "consoleNeedsCount",
  topbarNeeds: "consoleTopbarNeeds",
  needsQueueGap: "consoleNeedsQueueGap",
  palette: "consolePalette",
  paletteInput: "consolePaletteInput",
  paletteResults: "consolePaletteResults",
  paletteTabs: "consolePaletteTabs",
  paletteNote: "consolePaletteNote",
  paletteSeeMore: "consolePaletteSeeMore",
  paletteNewTaskFallback: "consolePaletteNewTaskFallback",

  // Stage 15: review-note / persisted annotation touchpoints.
  reviewNoteTitle: "consoleReviewNoteTitle",
  reviewNoteInput: "consoleReviewNoteInput",
  reviewNoteFiles: "consoleReviewNoteFiles",
  reviewPersistedAnnotations: "consoleReviewPersistedAnnotations",
  reviewBatchTitle: "consoleReviewBatchTitle",
});

export const SELECTOR_KEYS = Object.freeze(Object.keys(SELECTORS));
