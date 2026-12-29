// Normalize and display handoff evidence from the previous run.
const createLegacyHandoff = ({ common }) => {
  const { isPlainObject, $, makeBadge, summaryItem } = common;

  const HANDOFF_MAX_APPROVALS = 16;
  const HANDOFF_MAX_MANIFEST_DIGESTS = 32;
  const HANDOFF_MAX_MISSING_ASSERTIONS = 16;
  const HANDOFF_MAX_UNRESOLVED_EFFECTS = 32;
  const HANDOFF_MAX_REF_CHARS = 256;
  const HANDOFF_NOTE =
    "Advisory prior-run context only: this handoff never grants write permission, expands allow policy or overrides P0, hard guard or deny rules. P0 and the current goal remain authoritative; approval and A4 still govern execution.";

  function boundHandoffText(value, max = 512) {
    if (value === null || value === undefined || value === "") {
      return { text: "—", cut: false };
    }
    const text = String(value);
    if (text.length > max) {
      return { text: `${text.slice(0, max - 3)}…`, cut: true };
    }
    return { text, cut: false };
  }

  function handoffNumber(value, fallback = 0) {
    return typeof value === "number" && Number.isFinite(value) && value >= 0
      ? Math.floor(value)
      : fallback;
  }

  function normalizeHandoff(raw) {
    if (!isPlainObject(raw)) {
      return { status: "malformed", reason: "handoff summary is not an object" };
    }
    const warnings = [];
    let displayTruncated = false;
    let cutText = false;
    let missingFields = 0;
    const text = (value, max = 512) => {
      const bounded = boundHandoffText(value, max);
      if (bounded.cut) {
        displayTruncated = true;
        cutText = true;
      }
      return bounded.text;
    };
    const requiredText = (value, max = 512) => {
      if (value === null || value === undefined || value === "") {
        missingFields += 1;
      }
      return text(value, max);
    };

    const assertionsSource = isPlainObject(raw.assertions)
      ? raw.assertions
      : isPlainObject(raw.assertionSummary)
        ? raw.assertionSummary
        : null;
    if (!assertionsSource) missingFields += 1;
    const assertions = assertionsSource || {};
    const missingIdsRaw = Array.isArray(assertions.missingAssertionIds)
      ? assertions.missingAssertionIds
      : [];
    let missingIdsCapped = false;
    if (missingIdsRaw.length > HANDOFF_MAX_MISSING_ASSERTIONS) {
      missingIdsCapped = true;
      displayTruncated = true;
    }
    const missingIds = missingIdsRaw
      .slice(0, HANDOFF_MAX_MISSING_ASSERTIONS)
      .map((item) => text(item, HANDOFF_MAX_REF_CHARS));
    const assertionSummary = {
      total: handoffNumber(assertions.total, missingIdsRaw.length),
      pass: handoffNumber(assertions.PASS ?? assertions.pass, 0),
      fail: handoffNumber(assertions.FAIL ?? assertions.fail, 0),
      unknown: handoffNumber(assertions.UNKNOWN ?? assertions.unknown, 0),
      missing: handoffNumber(assertions.missing, missingIdsRaw.length),
      missingAssertionIds: missingIds,
    };

    const approvalsRaw = Array.isArray(raw.priorApprovals)
      ? raw.priorApprovals
      : [];
    if (raw.priorApprovals !== undefined && !Array.isArray(raw.priorApprovals)) {
      warnings.push("priorApprovals was not an array; no approvals displayed.");
    }
    let approvalsCapped = false;
    if (approvalsRaw.length > HANDOFF_MAX_APPROVALS) {
      approvalsCapped = true;
      displayTruncated = true;
    }
    let malformedApprovals = 0;
    const priorApprovals = [];
    for (const item of approvalsRaw.slice(0, HANDOFF_MAX_APPROVALS)) {
      if (!isPlainObject(item)) {
        malformedApprovals += 1;
        continue;
      }
      priorApprovals.push({
        approvalId: requiredText(item.approvalId, 128),
        kind: requiredText(item.kind, 64),
        state: requiredText(item.state, 64),
        choice: text(item.choice, 128),
        decisionRef: text(item.decisionRef, 128),
        approvalRev: requiredText(item.approvalRev, 32),
        createdAt: text(item.createdAt, 64),
        updatedAt: text(item.updatedAt, 64),
      });
    }
    if (malformedApprovals) {
      warnings.push(
        `${malformedApprovals} malformed prior approval entr${
          malformedApprovals === 1 ? "y was" : "ies were"
        } omitted.`
      );
    }
    const priorApprovalCountRaw = handoffNumber(
      raw.priorApprovalCount,
      priorApprovals.length
    );
    const priorApprovalCount = Math.max(
      priorApprovalCountRaw,
      priorApprovals.length
    );
    if (priorApprovalCount > priorApprovals.length) {
      displayTruncated = true;
      warnings.push(
        `Showing ${priorApprovals.length} of ${priorApprovalCount} prior approvals (bounded display).`
      );
    }

    const manifestsSource = isPlainObject(raw.priorManifests)
      ? raw.priorManifests
      : {};
    const digestSource = Array.isArray(manifestsSource.digests)
      ? manifestsSource.digests
      : Array.isArray(raw.priorManifestDigests)
        ? raw.priorManifestDigests
        : [];
    if (
      raw.priorManifests !== undefined &&
      !isPlainObject(raw.priorManifests)
    ) {
      warnings.push("priorManifests was not an object; digest list used best-effort.");
    }
    let digestsCapped = false;
    if (digestSource.length > HANDOFF_MAX_MANIFEST_DIGESTS) {
      digestsCapped = true;
      displayTruncated = true;
    }
    const manifestDigests = digestSource
      .slice(0, HANDOFF_MAX_MANIFEST_DIGESTS)
      .map((item) => text(item, 128));
    const manifestCountRaw = handoffNumber(
      manifestsSource.count ?? raw.priorManifestCount,
      manifestDigests.length
    );
    const manifestCount = Math.max(manifestCountRaw, manifestDigests.length);
    const manifestTruncated =
      Boolean(manifestsSource.truncated) ||
      manifestCount > manifestDigests.length ||
      digestsCapped;
    if (manifestTruncated) {
      displayTruncated = true;
    }
    if (manifestCount > manifestDigests.length) {
      warnings.push(
        `Showing ${manifestDigests.length} of ${manifestCount} prior manifest digests (bounded display).`
      );
    }

    const instructionSource = isPlainObject(raw.instructionRefs)
      ? raw.instructionRefs
      : {};
    if (raw.instructionRefs !== undefined && !isPlainObject(raw.instructionRefs)) {
      warnings.push("instructionRefs was not an object; refs rendered best-effort.");
    }
    const instructionRefs = {
      prior: text(instructionSource.prior, HANDOFF_MAX_REF_CHARS),
      new: text(instructionSource.new, HANDOFF_MAX_REF_CHARS),
    };

    const effectsRaw = Array.isArray(raw.unresolvedEffects)
      ? raw.unresolvedEffects
      : [];
    if (raw.unresolvedEffects !== undefined && !Array.isArray(raw.unresolvedEffects)) {
      warnings.push("unresolvedEffects was not an array; none displayed.");
    }
    let effectsCapped = false;
    if (effectsRaw.length > HANDOFF_MAX_UNRESOLVED_EFFECTS) {
      effectsCapped = true;
      displayTruncated = true;
    }
    const unresolvedEffects = effectsRaw
      .slice(0, HANDOFF_MAX_UNRESOLVED_EFFECTS)
      .map((item) => text(item, HANDOFF_MAX_REF_CHARS));
    if (effectsCapped) {
      warnings.push(
        `Showing the first ${HANDOFF_MAX_UNRESOLVED_EFFECTS} of ${effectsRaw.length} unresolved effects (bounded display).`
      );
    }
    if (missingIdsCapped) {
      warnings.push(
        `Showing the first ${HANDOFF_MAX_MISSING_ASSERTIONS} of ${missingIdsRaw.length} missing assertion ids (bounded display).`
      );
    }
    if (approvalsCapped) {
      warnings.push(
        `Approval list bounded to ${HANDOFF_MAX_APPROVALS} entries for display.`
      );
    }
    if (digestsCapped) {
      warnings.push(
        `Manifest digest list bounded to ${HANDOFF_MAX_MANIFEST_DIGESTS} entries for display.`
      );
    }
    if (cutText) {
      warnings.push("Long handoff text fields were truncated for display.");
    }
    if (missingFields) {
      warnings.push(
        `${missingFields} handoff field(s) were missing or malformed and displayed as —.`
      );
    }
    if (raw.truncated === true) {
      displayTruncated = true;
      warnings.push(
        "The handoff summary is marked truncated; lists/refs may be incomplete."
      );
    }
    if (manifestTruncated && manifestsSource.truncated) {
      warnings.push("The prior manifest list was marked truncated by the coordinator.");
    }
    return {
      status: "ok",
      preview: {
        handoffId: requiredText(raw.handoffId, 128),
        fromRunId: requiredText(raw.fromRunId, 128),
        fromEpoch: requiredText(raw.fromEpoch, 32),
        fromGoalVersion: requiredText(raw.fromGoalVersion, 32),
        toRunId: requiredText(raw.toRunId, 128),
        toEpoch: requiredText(raw.toEpoch, 32),
        toGoalVersion: requiredText(raw.toGoalVersion, 32),
        priorWorkspaceRev: text(raw.priorWorkspaceRev, 128),
        priorBundleId: text(raw.priorBundleId, 128),
        priorBundleRef: text(raw.priorBundleRef, 128),
        priorArtifactRef: text(raw.priorArtifactRef, 128),
        priorBundleEligible:
          raw.priorBundleEligible === null || raw.priorBundleEligible === undefined
            ? "—"
            : String(Boolean(raw.priorBundleEligible)),
        priorBundleDigest: text(raw.priorBundleDigest, 128),
        assertions: assertionSummary,
        priorApprovals,
        priorApprovalCount,
        manifestCount,
        manifestDigests,
        manifestTruncated,
        instructionRefs,
        unresolvedEffects,
        handoffDigest: requiredText(raw.handoffDigest, 128),
        createdAt: requiredText(raw.createdAt, 64),
        truncated: displayTruncated,
      },
      warnings,
    };
  }

  function renderHandoffSection(container, title, contentNodes) {
    if (!container) return;
    container.replaceChildren();
    const heading = document.createElement("h3");
    heading.textContent = title;
    container.appendChild(heading);
    for (const node of contentNodes) container.appendChild(node);
  }

  function handoffParagraph(text) {
    const paragraph = document.createElement("p");
    paragraph.className = "hint";
    paragraph.textContent = text;
    return paragraph;
  }

  function renderHandoff(task) {
    const card = $("handoffCard");
    if (!card) return;
    const badgesEl = $("handoffBadges");
    const alertEl = $("handoffAlert");
    const summaryEl = $("handoffSummary");
    const warningsEl = $("handoffWarnings");
    const bodyEl = $("handoffBody");
    const bundleEl = $("handoffBundle");
    const assertionsEl = $("handoffAssertions");
    const approvalsEl = $("handoffApprovals");
    const manifestsEl = $("handoffManifests");
    const instructionsEl = $("handoffInstructions");
    const effectsEl = $("handoffEffects");
    const noteEl = $("handoffNote");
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
      if (bundleEl) bundleEl.replaceChildren();
      if (assertionsEl) assertionsEl.replaceChildren();
      if (approvalsEl) approvalsEl.replaceChildren();
      if (manifestsEl) manifestsEl.replaceChildren();
      if (instructionsEl) instructionsEl.replaceChildren();
      if (effectsEl) effectsEl.replaceChildren();
    };
    if (!task || task.latestHandoff === undefined || task.latestHandoff === null) {
      reset();
      card.hidden = true;
      return;
    }
    card.hidden = false;
    if (noteEl) noteEl.textContent = HANDOFF_NOTE;
    reset();
    const normalized = normalizeHandoff(task.latestHandoff);
    if (normalized.status === "malformed") {
      if (alertEl) {
        alertEl.hidden = false;
        alertEl.textContent = `Run handoff unavailable: malformed handoff data (${normalized.reason}). No handoff fields are shown; task controls are unaffected.`;
      }
      if (bodyEl) bodyEl.hidden = true;
      return;
    }
    if (bodyEl) bodyEl.hidden = false;
    const handoff = normalized.preview;
    if (
      task.currentRunId &&
      handoff.toRunId !== "—" &&
      handoff.toRunId !== task.currentRunId
    ) {
      normalized.warnings.push(
        `Handoff toRunId ${handoff.toRunId} differs from currentRunId ${task.currentRunId}; shown as advisory prior-run context only.`
      );
    }
    if (badgesEl) {
      badgesEl.appendChild(
        makeBadge(`${handoff.fromRunId} → ${handoff.toRunId}`, "badge goal")
      );
      if (handoff.truncated) {
        badgesEl.appendChild(makeBadge("truncated", "badge pending"));
      }
      badgesEl.appendChild(
        makeBadge(`approvals: ${handoff.priorApprovalCount}`, "badge muted")
      );
      badgesEl.appendChild(
        makeBadge(`manifests: ${handoff.manifestCount}`, "badge muted")
      );
      if (handoff.unresolvedEffects.length) {
        badgesEl.appendChild(
          makeBadge(
            `unresolved: ${handoff.unresolvedEffects.length}`,
            "badge pending"
          )
        );
      }
    }
    if (summaryEl) {
      summaryEl.append(
        summaryItem("handoffId", handoff.handoffId),
        summaryItem("fromRunId", handoff.fromRunId),
        summaryItem("fromEpoch", handoff.fromEpoch),
        summaryItem("fromGoalVersion", handoff.fromGoalVersion),
        summaryItem("toRunId", handoff.toRunId),
        summaryItem("toEpoch", handoff.toEpoch),
        summaryItem("toGoalVersion", handoff.toGoalVersion),
        summaryItem("priorWorkspaceRev", handoff.priorWorkspaceRev),
        summaryItem("priorBundleEligible", handoff.priorBundleEligible),
        summaryItem("priorApprovalCount", String(handoff.priorApprovalCount)),
        summaryItem("priorManifestCount", String(handoff.manifestCount)),
        summaryItem("unresolvedEffects", String(handoff.unresolvedEffects.length)),
        summaryItem("handoffDigest", handoff.handoffDigest),
        summaryItem("createdAt", handoff.createdAt),
        summaryItem("truncated", handoff.truncated ? "true" : "false")
      );
    }
    if (warningsEl && normalized.warnings.length) {
      warningsEl.hidden = false;
      const title = document.createElement("strong");
      title.textContent = "Handoff notices";
      const list = document.createElement("ul");
      for (const warning of normalized.warnings) {
        const item = document.createElement("li");
        item.textContent = warning;
        list.appendChild(item);
      }
      warningsEl.append(title, list);
    }
    if (bundleEl) {
      const bundleFields = [
        summaryItem("priorBundleId", handoff.priorBundleId),
        summaryItem("priorBundleRef", handoff.priorBundleRef),
        summaryItem("priorArtifactRef", handoff.priorArtifactRef),
        summaryItem("priorBundleDigest", handoff.priorBundleDigest),
        summaryItem("priorWorkspaceRev", handoff.priorWorkspaceRev),
      ];
      renderHandoffSection(
        bundleEl,
        "Prior bundle",
        handoff.priorBundleId === "—" && handoff.priorBundleRef === "—"
          ? [handoffParagraph("No prior bundle recorded.")]
          : bundleFields
      );
    }
    if (assertionsEl) {
      const a = handoff.assertions;
      const nodes = [
        handoffParagraph(
          `total ${a.total} · PASS ${a.pass} · FAIL ${a.fail} · UNKNOWN ${a.unknown} · missing ${a.missing}`
        ),
      ];
      if (a.missingAssertionIds.length) {
        const list = document.createElement("ul");
        for (const id of a.missingAssertionIds) {
          const item = document.createElement("li");
          const code = document.createElement("code");
          code.textContent = id;
          item.appendChild(code);
          list.appendChild(item);
        }
        nodes.push(list);
      }
      renderHandoffSection(assertionsEl, "Prior assertions", nodes);
    }
    if (approvalsEl) {
      const nodes = [];
      if (!handoff.priorApprovals.length) {
        nodes.push(handoffParagraph("No prior approvals recorded."));
      } else {
        for (const approval of handoff.priorApprovals) {
          const row = document.createElement("div");
          row.className = "handoff-approval";
          row.dataset.approvalId = approval.approvalId;
          row.dataset.kind = approval.kind;
          row.dataset.state = approval.state;
          row.dataset.choice = approval.choice;
          const main = document.createElement("div");
          main.textContent = `${approval.kind} · ${approval.state} · choice ${approval.choice} · ${approval.approvalId}`;
          const detail = document.createElement("small");
          detail.textContent = `decisionRef ${approval.decisionRef} · approvalRev ${approval.approvalRev} · created ${approval.createdAt} · updated ${approval.updatedAt}`;
          row.append(main, detail);
          nodes.push(row);
        }
      }
      renderHandoffSection(
        approvalsEl,
        `Prior approvals (${handoff.priorApprovalCount})`,
        nodes
      );
    }
    if (manifestsEl) {
      const nodes = [];
      if (!handoff.manifestDigests.length) {
        nodes.push(
          handoffParagraph(
            handoff.manifestCount
              ? `No manifest digests available (count ${handoff.manifestCount}).`
              : "No prior manifests recorded."
          )
        );
      } else {
        for (const digest of handoff.manifestDigests) {
          const row = document.createElement("div");
          row.className = "handoff-digest";
          row.textContent = digest;
          nodes.push(row);
        }
        if (handoff.manifestTruncated) {
          nodes.push(
            handoffParagraph(
              `Showing ${handoff.manifestDigests.length} of ${handoff.manifestCount} prior manifest digests.`
            )
          );
        }
      }
      renderHandoffSection(
        manifestsEl,
        `Prior context manifests (${handoff.manifestCount})`,
        nodes
      );
    }
    if (instructionsEl) {
      renderHandoffSection(instructionsEl, "Instruction refs", [
        summaryItem("prior", handoff.instructionRefs.prior),
        summaryItem("new", handoff.instructionRefs.new),
      ]);
    }
    if (effectsEl) {
      const nodes = [];
      if (!handoff.unresolvedEffects.length) {
        nodes.push(handoffParagraph("No unresolved effects recorded."));
      } else {
        const list = document.createElement("ul");
        for (const effect of handoff.unresolvedEffects) {
          const item = document.createElement("li");
          const code = document.createElement("code");
          code.textContent = effect;
          item.appendChild(code);
          list.appendChild(item);
        }
        nodes.push(list);
      }
      renderHandoffSection(
        effectsEl,
        `Unresolved effects (${handoff.unresolvedEffects.length})`,
        nodes
      );
    }
  }

  return { boundHandoffText, renderHandoff };
};
