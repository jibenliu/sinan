// Bound, redact and display the approval workspace preview.
const createLegacyPreview = ({ common }) => {
  const { isPlainObject, makeBadge, $, summaryItem } = common;

  const APPROVAL_PREVIEW_MAX_FILES = 24;
  const APPROVAL_PREVIEW_MAX_DIFF_LINES = 60;
  const APPROVAL_PREVIEW_MAX_DIFF_CHARS = 12000;
  const APPROVAL_PREVIEW_MAX_TOTAL_DIFF_CHARS = 48000;
  const APPROVAL_PREVIEW_NOTE =
    "Advisory only: this workspace preview is UI/audit information, not execution proof or approval. A4 revalidates the workspace and approval boundDigest before applying; preview content may be truncated or redacted by the node. Decision buttons remain gated by approval state and executability.";

  function truncatePreviewField(value, max = 512) {
    if (typeof value !== "string") return value;
    return value.length > max ? `${value.slice(0, max - 3)}…` : value;
  }

  function previewRedactionCount(value) {
    if (typeof value === "number" && Number.isFinite(value) && value >= 0) {
      return Math.floor(value);
    }
    if (typeof value === "string" && value.trim()) {
      const parsed = Number(value);
      if (Number.isFinite(parsed) && parsed >= 0) return Math.floor(parsed);
    }
    if (Array.isArray(value)) return value.length;
    if (isPlainObject(value)) {
      if (typeof value.count === "number" && Number.isFinite(value.count) && value.count >= 0) {
        return Math.floor(value.count);
      }
      if (Array.isArray(value.patterns)) return value.patterns.length;
      return Object.keys(value).length;
    }
    return 0;
  }

  function boundPreviewDiff(diff) {
    const source = typeof diff === "string" ? diff : "";
    const hardLimit = APPROVAL_PREVIEW_MAX_DIFF_CHARS * 2;
    let working = source;
    let truncated = false;
    if (working.length > hardLimit) {
      working = working.slice(0, hardLimit);
      truncated = true;
    }
    const lines = working.split(/\r\n|\r|\n/);
    let shown = lines.slice(0, APPROVAL_PREVIEW_MAX_DIFF_LINES).join("\n");
    if (lines.length > APPROVAL_PREVIEW_MAX_DIFF_LINES) truncated = true;
    if (shown.length > APPROVAL_PREVIEW_MAX_DIFF_CHARS) {
      shown = shown.slice(0, APPROVAL_PREVIEW_MAX_DIFF_CHARS);
      truncated = true;
    }
    return {
      text: shown,
      truncated,
      sourceLineCount: lines.length,
      shownLineCount: shown ? shown.split("\n").length : 0,
    };
  }

  function normalizePreviewFile(entry) {
    if (!isPlainObject(entry)) return null;
    let issues = 0;
    let path = "(missing path)";
    if (typeof entry.path === "string" && entry.path) {
      path = truncatePreviewField(entry.path);
    } else {
      issues += 1;
    }
    let status = "UNKNOWN";
    if (typeof entry.status === "string" && entry.status.trim()) {
      status = truncatePreviewField(entry.status.trim(), 64);
    } else {
      issues += 1;
    }
    let additions = 0;
    if (
      typeof entry.additions === "number" &&
      Number.isFinite(entry.additions) &&
      entry.additions >= 0
    ) {
      additions = Math.floor(entry.additions);
    } else {
      issues += 1;
    }
    let deletions = 0;
    if (
      typeof entry.deletions === "number" &&
      Number.isFinite(entry.deletions) &&
      entry.deletions >= 0
    ) {
      deletions = Math.floor(entry.deletions);
    } else {
      issues += 1;
    }
    let diff = "";
    if (typeof entry.diff === "string") {
      diff = entry.diff;
    } else if (entry.diff !== undefined && entry.diff !== null) {
      issues += 1;
    }
    const bounded = boundPreviewDiff(diff);
    return {
      path,
      status,
      additions,
      deletions,
      binary: Boolean(entry.binary),
      protected: Boolean(entry.protected),
      outsideAllow: Boolean(entry.outsideAllow),
      truncated: Boolean(entry.truncated),
      diffText: bounded.text,
      diffTruncated: bounded.truncated,
      issues,
    };
  }

  function normalizeWorkspacePreview(
    raw,
    boundFacts = {},
    { requireDigest = false } = {}
  ) {
    if (!isPlainObject(raw)) {
      return {
        status: "malformed",
        reason: "preview is not an object",
      };
    }
    if (!Array.isArray(raw.files)) {
      return {
        status: "malformed",
        reason: "preview.files is missing or not an array",
      };
    }
    const warnings = [];
    const fileCountValid =
      typeof raw.fileCount === "number" &&
      Number.isInteger(raw.fileCount) &&
      raw.fileCount >= 0;
    const preview = {
      schemaVersion:
        typeof raw.schemaVersion === "string"
          ? truncatePreviewField(raw.schemaVersion, 128)
          : "",
      workspaceRev:
        typeof raw.workspaceRev === "string"
          ? truncatePreviewField(raw.workspaceRev)
          : "",
      baselineDigest:
        typeof raw.baselineDigest === "string"
          ? truncatePreviewField(raw.baselineDigest)
          : "",
      generatedAt:
        typeof raw.generatedAt === "string"
          ? truncatePreviewField(raw.generatedAt)
          : "",
      previewDigest:
        typeof raw.previewDigest === "string"
          ? truncatePreviewField(raw.previewDigest)
          : "",
      truncated: Boolean(raw.truncated),
      fileCount: fileCountValid ? raw.fileCount : raw.files.length,
      redactions: previewRedactionCount(raw.redactions),
      providedFileEntries: raw.files.length,
      files: [],
      additions: 0,
      deletions: 0,
      malformedFiles: 0,
      fieldIssues: 0,
      filesCapped: raw.files.length > APPROVAL_PREVIEW_MAX_FILES,
      diffCappedFiles: 0,
    };
    if (preview.schemaVersion && preview.schemaVersion !== "1") {
      warnings.push(
        `Unsupported preview schemaVersion "${preview.schemaVersion}"; rendering best-effort.`
      );
    }
    if (!preview.workspaceRev) {
      warnings.push("Preview workspaceRev is missing or not a string.");
    }
    if (!preview.previewDigest && requireDigest) {
      warnings.push("Preview previewDigest is missing or not a string.");
    }
    if (!preview.generatedAt) {
      warnings.push("Preview generatedAt is missing or not a string.");
    }
    if (!fileCountValid) {
      warnings.push(
        "Preview fileCount is missing or invalid; using the number of file entries."
      );
    } else if (raw.fileCount !== raw.files.length) {
      warnings.push(
        `Preview fileCount ${raw.fileCount} differs from ${raw.files.length} file entries.`
      );
    }
    let totalDiffChars = 0;
    let diffBudgetSkipped = 0;
    for (const entry of raw.files.slice(0, APPROVAL_PREVIEW_MAX_FILES)) {
      const normalized = normalizePreviewFile(entry);
      if (!normalized) {
        preview.malformedFiles += 1;
        continue;
      }
      if (normalized.issues > 0) preview.fieldIssues += normalized.issues;
      if (normalized.diffTruncated) preview.diffCappedFiles += 1;
      if (
        normalized.diffText &&
        totalDiffChars + normalized.diffText.length >
          APPROVAL_PREVIEW_MAX_TOTAL_DIFF_CHARS
      ) {
        normalized.diffText = "";
        normalized.diffTruncated = true;
        normalized.diffBudgetOmitted = true;
        diffBudgetSkipped += 1;
      } else {
        totalDiffChars += normalized.diffText.length;
      }
      preview.files.push(normalized);
      preview.additions += normalized.additions;
      preview.deletions += normalized.deletions;
    }
    if (preview.malformedFiles) {
      warnings.push(
        `${preview.malformedFiles} malformed file entr${
          preview.malformedFiles === 1 ? "y was" : "ies were"
        } omitted.`
      );
    }
    if (preview.fieldIssues) {
      warnings.push(
        `${preview.fieldIssues} malformed file field(s) were rendered best-effort.`
      );
    }
    if (preview.filesCapped) {
      warnings.push(
        `File list bounded to the first ${APPROVAL_PREVIEW_MAX_FILES} of ${raw.files.length} entries.`
      );
    }
    if (preview.diffCappedFiles) {
      warnings.push(
        `Diff excerpt truncated for display in ${preview.diffCappedFiles} file(s) (limit ${APPROVAL_PREVIEW_MAX_DIFF_LINES} lines / ${APPROVAL_PREVIEW_MAX_DIFF_CHARS} characters).`
      );
    }
    if (diffBudgetSkipped) {
      warnings.push(
        `Diff display budget reached (${APPROVAL_PREVIEW_MAX_TOTAL_DIFF_CHARS} characters); ${diffBudgetSkipped} diff excerpt(s) omitted.`
      );
    }
    if (preview.truncated) {
      warnings.push(
        "Preview is marked truncated; file list or diff excerpts may be incomplete."
      );
    }
    const boundWorkspaceRev =
      typeof boundFacts.workspaceRev === "string" ? boundFacts.workspaceRev : "";
    if (
      preview.workspaceRev &&
      boundWorkspaceRev &&
      preview.workspaceRev !== boundWorkspaceRev
    ) {
      warnings.push(
        `Preview workspaceRev ${preview.workspaceRev} differs from approval boundFacts.workspaceRev ${boundWorkspaceRev}; A4 revalidation remains authoritative.`
      );
    }
    if (preview.redactions > 0) {
      warnings.push(
        `${preview.redactions} credential-like value(s) were redacted in diff excerpts by the node.`
      );
    }
    const protectedCount = preview.files.filter((file) => file.protected).length;
    const outsideCount = preview.files.filter((file) => file.outsideAllow).length;
    if (protectedCount || outsideCount) {
      warnings.push(
        `Preview flags: ${protectedCount} protected file(s), ${outsideCount} outsideAllow file(s). These flags are advisory and do not grant permissions.`
      );
    }
    return { status: "ok", preview, warnings };
  }

  function previewStatusBadgeClass(status) {
    if (status === "ADDED") return "badge phase done";
    if (status === "DELETED") return "badge phase warn";
    if (status === "MODIFIED") return "badge pending";
    if (status === "RENAMED") return "badge goal";
    return "badge muted";
  }

  function renderApprovalPreviewFile(file) {
    const row = document.createElement("div");
    row.className = `node preview-file${
      file.protected || file.outsideAllow ? " warning-file" : ""
    }`;
    row.dataset.path = file.path;
    row.dataset.status = file.status;
    row.dataset.additions = String(file.additions);
    row.dataset.deletions = String(file.deletions);
    row.dataset.binary = String(file.binary);
    row.dataset.protected = String(file.protected);
    row.dataset.outsideAllow = String(file.outsideAllow);
    row.dataset.truncated = String(file.truncated);
    row.dataset.diffTruncated = file.diffTruncated ? "true" : "";
    const head = document.createElement("div");
    head.className = "preview-file-head";
    const pathEl = document.createElement("strong");
    pathEl.className = "preview-file-path";
    pathEl.textContent = file.path;
    head.appendChild(pathEl);
    head.appendChild(makeBadge(file.status, previewStatusBadgeClass(file.status)));
    head.appendChild(makeBadge(`+${file.additions}`, "badge muted"));
    head.appendChild(makeBadge(`-${file.deletions}`, "badge muted"));
    if (file.binary) head.appendChild(makeBadge("binary", "badge muted"));
    if (file.protected) head.appendChild(makeBadge("protected", "badge phase warn"));
    if (file.outsideAllow) {
      head.appendChild(makeBadge("outsideAllow", "badge phase warn"));
    }
    if (file.truncated || file.diffTruncated) {
      head.appendChild(makeBadge("truncated", "badge pending"));
    }
    row.appendChild(head);
    if (file.binary) {
      const note = document.createElement("p");
      note.className = "hint";
      note.textContent = "Binary file — no diff excerpt displayed.";
      row.appendChild(note);
      return row;
    }
    if (!file.diffText) {
      const note = document.createElement("p");
      note.className = "hint";
      note.textContent = file.diffBudgetOmitted
        ? "Diff excerpt omitted: preview display budget reached."
        : file.truncated
          ? "No diff excerpt available (truncated by the node)."
          : "No diff excerpt available for this file.";
      row.appendChild(note);
      return row;
    }
    const details = document.createElement("details");
    details.className = "preview-diff";
    const summary = document.createElement("summary");
    summary.textContent = `Diff excerpt (+${file.additions} / -${file.deletions})${
      file.diffTruncated ? " · bounded" : ""
    }`;
    details.appendChild(summary);
    const pre = document.createElement("pre");
    pre.className = "preview-diff-text";
    pre.textContent = file.diffText;
    details.appendChild(pre);
    row.appendChild(details);
    if (file.diffTruncated) {
      const note = document.createElement("p");
      note.className = "hint";
      note.textContent = `Diff excerpt truncated for display at ${APPROVAL_PREVIEW_MAX_DIFF_LINES} lines / ${APPROVAL_PREVIEW_MAX_DIFF_CHARS} characters.`;
      row.appendChild(note);
    } else if (file.truncated) {
      const note = document.createElement("p");
      note.className = "hint";
      note.textContent = "The node marked this diff excerpt as truncated.";
      row.appendChild(note);
    }
    return row;
  }

  function renderApprovalPreview(approval) {
    const card = $("approvalPreviewCard");
    if (!card) return;
    const badgesEl = $("approvalPreviewBadges");
    const alertEl = $("approvalPreviewAlert");
    const summaryEl = $("approvalPreviewSummary");
    const warningsEl = $("approvalPreviewWarnings");
    const filesEl = $("approvalPreviewFiles");
    const noteEl = $("approvalPreviewNote");
    const reset = () => {
      if (badgesEl) badgesEl.replaceChildren();
      if (alertEl) {
        alertEl.hidden = true;
        alertEl.className = "alert warning";
        alertEl.textContent = "";
      }
      if (summaryEl) summaryEl.replaceChildren();
      if (warningsEl) {
        warningsEl.hidden = true;
        warningsEl.replaceChildren();
      }
      if (filesEl) filesEl.replaceChildren();
    };
    if (!approval) {
      reset();
      card.hidden = true;
      return;
    }
    card.hidden = false;
    if (noteEl) noteEl.textContent = APPROVAL_PREVIEW_NOTE;
    reset();
    const boundFacts = isPlainObject(approval.boundFacts) ? approval.boundFacts : {};
    const rawPreview = boundFacts.preview;
    if (rawPreview === undefined || rawPreview === null) {
      if (summaryEl) {
        const empty = document.createElement("p");
        empty.className = "hint";
        empty.textContent =
          "No preview available. The approval does not include a workspace preview; decisions and authorization are unchanged.";
        summaryEl.appendChild(empty);
      }
      return;
    }
    const normalized = normalizeWorkspacePreview(rawPreview, boundFacts, {
      requireDigest: approval.kind === "FINAL",
    });
    if (normalized.status === "malformed") {
      if (alertEl) {
        alertEl.hidden = false;
        alertEl.className = "alert warning";
        alertEl.textContent = `Preview unavailable: malformed preview data (${normalized.reason}) — No preview available. Decision buttons and authorization are unchanged.`;
      }
      if (summaryEl) {
        const empty = document.createElement("p");
        empty.className = "hint";
        empty.textContent = "No preview available.";
        summaryEl.appendChild(empty);
      }
      return;
    }
    const preview = normalized.preview;
    const displayTruncated =
      preview.truncated ||
      preview.filesCapped ||
      preview.diffCappedFiles > 0;
    if (badgesEl) {
      if (preview.schemaVersion) {
        badgesEl.appendChild(
          makeBadge(`schema v${preview.schemaVersion}`, "badge muted")
        );
      }
      if (displayTruncated) {
        badgesEl.appendChild(makeBadge("truncated", "badge pending"));
      }
      if (preview.redactions > 0) {
        badgesEl.appendChild(
          makeBadge(`redactions: ${preview.redactions}`, "badge pending")
        );
      }
      const warningFiles = preview.files.filter(
        (file) => file.protected || file.outsideAllow
      ).length;
      if (warningFiles) {
        badgesEl.appendChild(
          makeBadge(`${warningFiles} warning file(s)`, "badge phase warn")
        );
      }
    }
    if (summaryEl) {
      const displayed = preview.files.length;
      const fileCountText =
        preview.fileCount === displayed
          ? String(preview.fileCount)
          : `${preview.fileCount} (showing ${displayed})`;
      summaryEl.append(
        summaryItem("workspaceRev", preview.workspaceRev || "—"),
        summaryItem("previewDigest", preview.previewDigest || "—"),
        summaryItem("generatedAt", preview.generatedAt || "—"),
        summaryItem("fileCount", fileCountText),
        summaryItem("additions", String(preview.additions)),
        summaryItem("deletions", String(preview.deletions)),
        summaryItem("truncated", displayTruncated ? "true" : "false"),
        summaryItem("redactions", String(preview.redactions))
      );
      if (preview.baselineDigest) {
        summaryEl.appendChild(
          summaryItem("baselineDigest", preview.baselineDigest)
        );
      }
      if (preview.schemaVersion) {
        summaryEl.appendChild(
          summaryItem("schemaVersion", preview.schemaVersion)
        );
      }
    }
    if (warningsEl && normalized.warnings.length) {
      warningsEl.hidden = false;
      warningsEl.className = "alert warning preview-warnings";
      const title = document.createElement("strong");
      title.textContent = "Preview notices";
      const list = document.createElement("ul");
      for (const warning of normalized.warnings) {
        const item = document.createElement("li");
        item.textContent = warning;
        list.appendChild(item);
      }
      warningsEl.append(title, list);
    }
    if (filesEl) {
      if (!preview.files.length) {
        const empty = document.createElement("p");
        empty.className = "hint";
        empty.textContent =
          "No file entries were provided in the workspace preview.";
        filesEl.appendChild(empty);
      } else {
        for (const file of preview.files) {
          filesEl.appendChild(renderApprovalPreviewFile(file));
        }
      }
    }
  }

  return { truncatePreviewField, renderApprovalPreview };
};
