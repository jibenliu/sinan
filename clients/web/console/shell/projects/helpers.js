/*
 * Shared copy and DOM helpers for the project switcher and add-project modal.
 * i18n keys stay here so the panel and modal always render identical text.
 */

import { projectKindLabelKey } from "../../core/projects.js";
import { t } from "../language.js";

export function appendNodes(parent, ...items) {
  for (const item of items) {
    if (Array.isArray(item)) {
      appendNodes(parent, ...item);
    } else if (item !== null && item !== undefined && item !== false) {
      parent.append(item);
    }
  }
}

export function kindLabel(kind) {
  return t(projectKindLabelKey(kind));
}

export function blockingErrorMessage(item) {
  switch (item.code) {
    case "PROJECT_PATH_ALREADY_REGISTERED":
      return item.projectId
        ? t("projectAlreadyRegistered", { project: item.projectId })
        : t("projectAlreadyRegisteredGeneric");
    case "PROJECT_PATH_OVERLAP":
      return item.projectId
        ? t("projectPathOverlap", { project: item.projectId })
        : t("projectPathOverlapGeneric");
    case "HOST_DATA_OVERLAP":
      return t("projectHostDataOverlap");
    default:
      return item.message || item.code;
  }
}

export function warningMessage(item) {
  switch (item.code) {
    case "GIT_SUBDIRECTORY_FOLDER_MODE":
      return null;
    case "FOLDER_GIT_OVERRIDE":
      return t("projectFolderOverride");
    case "FOLDER_CONTAINS_GIT_REPOS":
      return t("projectNestedRepos", { names: item.repositories.join(", ") });
    case "GIT_DIRTY":
      return t("projectGitDirty");
    default:
      return item.message || item.code;
  }
}
