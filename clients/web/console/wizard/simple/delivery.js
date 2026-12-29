/*
 * Simple-mode delivery profile catalog: validation, normalization and localized
 * directive rendering for contracts/delivery_profiles/v1.json.
 *
 * Pure module (no DOM/network/storage). `simple.js` re-exports this API and
 * owns the fetch/state wiring; an unreachable or invalid catalog falls back to
 * the safe built-in profiles defined here.
 */

// Delivery profiles are loaded read-only from GET /api/v1/delivery-profiles
// (served from contracts/delivery_profiles/v1.json). The constants below are
// only the safe fallback used when that request fails or returns an invalid
// catalog; in that case the fixed i18n analysis directive is used as before.
export const DELIVERY_PROFILES_ENDPOINT = "/v1/delivery-profiles";
export const DELIVERY_FALLBACK_OUTPUT_PATH = "docs/analysis.md";
const DELIVERY_FALLBACK_OUTPUT_PATTERN =
  "^(?:(?!\\.{1,2}/)[A-Za-z0-9._-]+/)+[A-Za-z0-9._-]+\\.[mM][dD]$";
const DELIVERY_MAX_PATH_CHARS = 512;
const DELIVERY_CONTROL_RE = /[\u0000-\u001f\u007f]/;
const DELIVERY_FALLBACK_MATERIAL_ID_PATTERN = "material:[0-9a-f]{16}";
const DELIVERY_FALLBACK_MATERIAL_POLICY = Object.freeze({
  attachResolvedMaterials: true,
  maxMaterials: 8,
  promptBudgetChars: 7400,
  instructionMaxChars: 8000,
  excerptMaxChars: 500,
  appendixLimitChars: 7400,
});

function isPlainObject(value) {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function deliveryLocale(locale) {
  return typeof locale === "string" && locale.trim().toLowerCase().startsWith("zh") ? "zh" : "en";
}

function localizedProfileText(value, required = false) {
  if (!isPlainObject(value)) return null;
  if (typeof value.en !== "string" || typeof value.zh !== "string") return null;
  if (required && (!value.en.trim() || !value.zh.trim())) return null;
  return { en: value.en, zh: value.zh };
}

function pickLocalized(value, locale) {
  if (typeof value === "string") return value;
  if (!isPlainObject(value)) return "";
  const language = deliveryLocale(locale);
  return String(value[language] || value.en || value.zh || "");
}

function normalizeMaterialPolicy(value) {
  if (value === undefined || value === null) {
    return { ...DELIVERY_FALLBACK_MATERIAL_POLICY };
  }
  if (!isPlainObject(value)) return null;
  const fallback = DELIVERY_FALLBACK_MATERIAL_POLICY;
  const attach = value.attachResolvedMaterials === undefined
    ? fallback.attachResolvedMaterials
    : value.attachResolvedMaterials;
  if (typeof attach !== "boolean") return null;
  const integer = (raw, low, high, defaultValue) => {
    if (raw === undefined) return defaultValue;
    if (!Number.isInteger(raw) || raw < low || raw > high) return null;
    return raw;
  };
  const maxMaterials = integer(value.maxMaterials, 1, 32, fallback.maxMaterials);
  const promptBudgetChars = integer(value.promptBudgetChars, 128, 8000, fallback.promptBudgetChars);
  const instructionMaxChars = integer(value.instructionMaxChars, 256, 8000, fallback.instructionMaxChars);
  const excerptMaxChars = integer(value.excerptMaxChars, 0, 4000, fallback.excerptMaxChars);
  const appendixLimitChars = integer(value.appendixLimitChars, 0, 8000, fallback.appendixLimitChars);
  if (
    maxMaterials === null ||
    promptBudgetChars === null ||
    instructionMaxChars === null ||
    excerptMaxChars === null ||
    appendixLimitChars === null
  ) return null;
  if (promptBudgetChars > instructionMaxChars || appendixLimitChars > promptBudgetChars) return null;
  return {
    attachResolvedMaterials: attach,
    maxMaterials,
    promptBudgetChars,
    instructionMaxChars,
    excerptMaxChars,
    appendixLimitChars,
  };
}

function normalizeDeliveryProfileEntry(item) {
  if (!isPlainObject(item)) return null;
  const deliveryType = item.deliveryType;
  if (deliveryType !== "analysis" && deliveryType !== "code") return null;
  const id = typeof item.id === "string" && item.id.trim() ? item.id.trim() : "";
  const version = typeof item.version === "string" && item.version.trim()
    ? item.version.trim()
    : typeof item.version === "number" && Number.isFinite(item.version)
      ? String(item.version)
      : "";
  if (!id || !version) return null;
  const analysis = deliveryType === "analysis";
  const template = localizedProfileText(item.instructionTemplate, analysis);
  if (!template) return null;
  if (analysis) {
    const requiredPlaceholders = ["{path}", "{sections}"];
    if (
      requiredPlaceholders.some((placeholder) => !template.en.includes(placeholder) || !template.zh.includes(placeholder))
    ) return null;
  }
  const citation = item.citationPolicy;
  if (!isPlainObject(citation)) return null;
  const citationMode = citation.mode;
  if (citationMode !== "none" && citationMode !== "required") return null;
  if (analysis && citationMode !== "required") return null;
  if (!analysis && citationMode !== "none") return null;
  const materialIdPattern = typeof citation.materialIdPattern === "string" && citation.materialIdPattern
    ? citation.materialIdPattern
    : DELIVERY_FALLBACK_MATERIAL_ID_PATTERN;
  try {
    new RegExp(materialIdPattern);
  } catch {
    return null;
  }
  const citationInstruction = localizedProfileText(
    citation.instruction === undefined ? { en: "", zh: "" } : citation.instruction,
    citationMode === "required"
  );
  if (!citationInstruction) return null;
  const requiredSections = Array.isArray(item.requiredSections) ? item.requiredSections : [];
  if (requiredSections.some((section) => typeof section !== "string" || !section.trim())) return null;
  if (analysis && !requiredSections.length) return null;
  const allowedWriteScopes = Array.isArray(item.allowedWriteScopes) ? item.allowedWriteScopes : [];
  if (allowedWriteScopes.some((scope) => typeof scope !== "string" || !scope.trim())) return null;
  const defaultAcceptanceChecks = Array.isArray(item.defaultAcceptanceChecks)
    ? item.defaultAcceptanceChecks
    : [];
  if (defaultAcceptanceChecks.some((check) => typeof check !== "string" || !check.trim())) return null;
  const materialPolicy = normalizeMaterialPolicy(item.materialPolicy);
  if (!materialPolicy) return null;
  const defaultOutputPath = analysis ? item.defaultOutputPath : null;
  const outputPattern = analysis ? item.outputPattern : null;
  if (analysis) {
    if (typeof defaultOutputPath !== "string" || !defaultOutputPath) return null;
    if (typeof outputPattern !== "string" || !outputPattern) return null;
    if (!outputPattern.startsWith("^") || !outputPattern.endsWith("$")) return null;
    let patternRegex = null;
    try {
      patternRegex = new RegExp(outputPattern);
    } catch {
      return null;
    }
    if (!patternRegex.test(defaultOutputPath)) return null;
    const validated = isValidDeliveryOutputPath(defaultOutputPath, { outputPattern });
    if (!validated || validated !== defaultOutputPath) return null;
  } else if (item.defaultOutputPath !== null && item.defaultOutputPath !== undefined) {
    return null;
  } else if (item.outputPattern !== null && item.outputPattern !== undefined) {
    return null;
  }
  return {
    id,
    version,
    deliveryType,
    source: "profile",
    defaultOutputPath,
    outputPattern,
    allowedWriteScopes,
    instructionTemplate: template,
    requiredSections,
    citationPolicy: {
      mode: citationMode,
      materialIdPattern,
      instruction: citationInstruction,
    },
    defaultAcceptanceChecks,
    materialPolicy,
  };
}

// Validate and index the shared delivery-profile payload by deliveryType.
export function normalizeDeliveryProfiles(payload) {
  if (
    !isPlainObject(payload) ||
    payload.schemaVersion !== "1" ||
    !Array.isArray(payload.profiles)
  ) {
    return { ok: false, profiles: {}, error: "invalid delivery profiles payload" };
  }
  const profiles = {};
  for (const item of payload.profiles) {
    const profile = normalizeDeliveryProfileEntry(item);
    if (!profile) continue;
    if (!profiles[profile.deliveryType]) profiles[profile.deliveryType] = profile;
  }
  if (!profiles.analysis) {
    return { ok: false, profiles: {}, error: "analysis delivery profile is missing or invalid" };
  }
  return { ok: true, profiles, error: "" };
}

// Built-in safe fallback when the profile request fails. The analysis directive
// then falls back to the fixed i18n key; path/limits stay as before.
export function deliveryProfileFor(profiles, deliveryType = "code") {
  const loaded = isPlainObject(profiles) ? profiles[deliveryType] : null;
  if (isPlainObject(loaded)) return loaded;
  if (deliveryType === "analysis") {
    return {
      id: "analysis-doc",
      version: "1",
      deliveryType: "analysis",
      source: "fallback",
      defaultOutputPath: DELIVERY_FALLBACK_OUTPUT_PATH,
      outputPattern: DELIVERY_FALLBACK_OUTPUT_PATTERN,
      allowedWriteScopes: [DELIVERY_FALLBACK_OUTPUT_PATH],
      instructionTemplate: null,
      requiredSections: [],
      citationPolicy: {
        mode: "required",
        materialIdPattern: DELIVERY_FALLBACK_MATERIAL_ID_PATTERN,
        instruction: null,
      },
      defaultAcceptanceChecks: [],
      materialPolicy: { ...DELIVERY_FALLBACK_MATERIAL_POLICY },
    };
  }
  return {
    id: "code",
    version: "1",
    deliveryType: "code",
    source: "fallback",
    defaultOutputPath: null,
    outputPattern: null,
    allowedWriteScopes: [],
    instructionTemplate: null,
    requiredSections: [],
    citationPolicy: {
      mode: "none",
      materialIdPattern: DELIVERY_FALLBACK_MATERIAL_ID_PATTERN,
      instruction: null,
    },
    defaultAcceptanceChecks: [],
    materialPolicy: { ...DELIVERY_FALLBACK_MATERIAL_POLICY },
  };
}

export function deliveryMaterialPolicy(profile) {
  const policy = profile && isPlainObject(profile.materialPolicy) ? profile.materialPolicy : {};
  const fallback = DELIVERY_FALLBACK_MATERIAL_POLICY;
  const integer = (raw, low, high, defaultValue) =>
    Number.isInteger(raw) && raw >= low && raw <= high ? raw : defaultValue;
  const maxMaterials = integer(policy.maxMaterials, 1, 32, fallback.maxMaterials);
  const promptBudgetChars = integer(policy.promptBudgetChars, 128, 8000, fallback.promptBudgetChars);
  const instructionMaxChars = integer(policy.instructionMaxChars, 256, 8000, fallback.instructionMaxChars);
  const excerptMaxChars = integer(policy.excerptMaxChars, 0, 4000, fallback.excerptMaxChars);
  const appendixLimitChars = integer(policy.appendixLimitChars, 0, 8000, fallback.appendixLimitChars);
  return {
    attachResolvedMaterials:
      typeof policy.attachResolvedMaterials === "boolean"
        ? policy.attachResolvedMaterials
        : fallback.attachResolvedMaterials,
    maxMaterials,
    promptBudgetChars,
    instructionMaxChars,
    excerptMaxChars,
    appendixLimitChars,
  };
}

// Repo-relative Markdown output path validated by the profile's outputPattern.
export function isValidDeliveryOutputPath(value, profile) {
  const raw = String(value || "").trim().replace(/^\.\//, "");
  if (!raw || raw.length > DELIVERY_MAX_PATH_CHARS) return "";
  if (raw.startsWith("/") || raw.includes("\\") || /^[A-Za-z]:/.test(raw)) return "";
  if (DELIVERY_CONTROL_RE.test(raw)) return "";
  const candidates = [
    profile && typeof profile.outputPattern === "string" && profile.outputPattern
      ? profile.outputPattern
      : DELIVERY_FALLBACK_OUTPUT_PATTERN,
    DELIVERY_FALLBACK_OUTPUT_PATTERN,
  ];
  let regex = null;
  for (const pattern of candidates) {
    try {
      regex = new RegExp(pattern);
      break;
    } catch {
      regex = null;
    }
  }
  if (!regex || !regex.test(raw)) return "";
  const parts = raw.split("/");
  if (parts.length < 2 || parts.some((part) => !part || part === "." || part === "..")) return "";
  return raw;
}

// Render the localized profile instruction; falls back to the fixed i18n text.
export function renderDeliveryDirective(profile, options = {}) {
  const { path = "", locale = "en", fallbackText = "" } = options;
  const template = profile && profile.instructionTemplate;
  if (!template || typeof template !== "object") return fallbackText;
  const base = pickLocalized(template, locale);
  if (!base) return fallbackText;
  const target = path || profile.defaultOutputPath || DELIVERY_FALLBACK_OUTPUT_PATH;
  const sections = Array.isArray(profile.requiredSections) ? profile.requiredSections : [];
  const language = deliveryLocale(locale);
  const sectionsText = sections
    .map((item) => String(item).replace(/\|/g, "/"))
    .join(language === "zh" ? "、" : ", ");
  let text = base.replace(/\{path\}/g, target).replace(/\{sections\}/g, sectionsText);
  if (profile.citationPolicy && profile.citationPolicy.mode === "required") {
    const citation = pickLocalized(profile.citationPolicy.instruction, locale);
    if (citation && !text.includes(citation)) {
      text = language === "zh" ? `${text}${citation}` : `${text} ${citation}`;
    }
  }
  return text.trim();
}

export function deliveryProfileSourceRef(profile) {
  const id = profile && typeof profile.id === "string" && profile.id ? profile.id : "analysis-doc";
  const version = profile && profile.version !== undefined && profile.version !== null
    ? String(profile.version)
    : "1";
  return `delivery-profile:${id}@v${version}`;
}
