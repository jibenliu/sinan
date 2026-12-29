/*
 * Stage 1B natural-language create wizard model (pure, no DOM/storage/network).
 *
 * Responsibilities:
 *  - lossless Goal draft model + strict contract preflight (mirrors P3/P2 Goal
 *    constraints without silently dropping fields);
 *  - mapping GoalCompiler responses / scenario pack templates into editable
 *    clause groups (allow / deny / requirements / acceptance);
 *  - deterministic preflight blocking conflicts, unsafe/out-of-scope paths,
 *    duplicate objects, missing acceptance and unknown strict fields;
 *  - create body + idempotency key matrix shared with the legacy engine;
 *  - draft serialization for the limited prefs storage.
 *
 * Implementation is split by responsibility into the core/goal/ modules
 * (constants, normalize, compiler, draft, validation, request, scenarios).
 * This facade keeps the public import surface stable for every consumer.
 */

export {
  CLAUSE_KEYS,
  GOAL_KEYS,
  GOAL_POLARITIES,
  GOAL_SUBJECTS,
  KNOWN_PACK_IDS,
  MAX_ACCEPTANCE_REFS,
  MAX_CLAUSES_PER_SIDE,
  MAX_CONDITIONS,
  MAX_REF_CHARS,
  MAX_REQUIREMENTS,
  MAX_SOURCE_REFS,
  MAX_STATEMENT,
  MAX_TEXT,
  REQUIREMENT_MAX_CHARS,
  SOURCE_REF_KEYS,
  WIZARD_STEPS,
} from "./goal/constants.js";

export {
  clampRequiredApprovals,
  clampText,
  cloneJson,
  hasForbiddenMultilineControl,
  inferAcceptanceRefs,
  inferSourceRefs,
  isPlainObject,
  normalizeMultilineText,
} from "./goal/normalize.js";

export {
  applyCompilerResult,
  compileBaseGoal,
  hasPermissionClauses,
  normalizeCompilerResponse,
} from "./goal/compiler.js";

export {
  createEmptyDraft,
  draftFromScenarioPack,
  emptyGoalForManual,
  fallbackDraft,
  restoreDraft,
  serializeDraft,
  summarizeDraft,
} from "./goal/draft.js";

export {
  classifyObjectRef,
  draftNeedsAcceptance,
  preflight,
} from "./goal/validation.js";

export {
  buildCreateRequest,
  defaultRandomToken,
  mergeManualRequirements,
  nextClientTaskId,
} from "./goal/request.js";

export {
  scenarioPolicy,
  scopeGoalToScenario,
} from "./goal/scenarios.js";
