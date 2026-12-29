import {
  approvalDefaultHeading, changeSummaryParts, approverPositionKey,
  defaultBlockedReasonKey, partitionApprovalChoices, isNonEmptyChoiceSet,
} from "../core/defaultview.js";
import { byId, el } from "../core/dom.js";
import { requirementReview } from "../core/requirement-review.js";
import { persistedAnnotationEntries } from "../core/review.js";
import { goalRevisionEligibility, steerEligibility } from "../core/stage3b.js";
import { uiButton } from "../core/ui.js";
import {
  approvalGovernance, previewSignature, approvalDeadlineMs, singleLine as wbSingleLine,
} from "../core/workbench.js";
import {
  wbApprovalPreviewFor, gvkIsFinal, approvalLatestDecision, persistedAnnotationsBlock,
  approvalDefaultChoiceButton, wbDecisionDenialText, renderApprovalPreflightSection,
  approvalDecisionsList, wbDecisionErrorText, wbDecisionNoticeText,
} from "./approval-detail.js";
import {
  wbKindText, wbBadge, wbStateText, wbCountdownNode, wbPanelButton, wbChoiceText,
} from "./common.js";
import { capturePanelsSnapshot, restorePanelsSnapshot } from "./focus.js";
import { renderReviewQueue } from "../review/comments.js";
import { reviewIsNarrow } from "../review/context.js";
import { locale, t } from "../shell/language.js";

export function createApprovalsPanel({
  acceptance, readWorkspace, getWorkbench, wbApprovalEntries, wbCurrentApprovalDetail,
  wbSelectedApprovalId, reviewMemoryFor, reviewContextFor, reviewUiState,
  wbActiveDecision, scenarioLabelFor, renderApprovalPreviewSection,
  renderApprovalReviewNoteSection, renderApprovalTechnicalDetails, rememberPanel,
}) {
  function approvalsRenderSignature(task) {
    const state = readWorkspace();
    const wb = getWorkbench();
    const now = Date.now();
    const entries = wbApprovalEntries(task, now);
    const detail = wbCurrentApprovalDetail(task);
    const selectedId = wbSelectedApprovalId(task);
    const detailGov = detail
      ? approvalGovernance(detail, { task, actor: state.actor, now })
      : null;
    const previewInfo = detail ? wbApprovalPreviewFor(detail) : null;
    const reviewMem = detail && detailGov ? reviewMemoryFor(reviewContextFor(task, selectedId || detailGov.approvalId, { raw: detail, gov: detailGov })) : reviewUiState();
    const decision = wbActiveDecision(selectedId || wb.decision.approvalId);
    const selectError = wb.approvalSelectError;
    return JSON.stringify({
      locale: locale,
      actor: state.actor,
      taskId: task.taskId,
      taskRev: task.rev,
      acceptance: acceptance.version(),
      requirementReview: task.requirementReview,
      creator: task.creator || "",
      approvalPolicy: task.approvalPolicy || null,
      reviewAvailability: [
        goalRevisionEligibility(task).available,
        steerEligibility(task).eligible,
        String(task.phase || ""),
      ],
      list: entries.map(({ gov }) => [
        gov.approvalId,
        gov.kind,
        gov.state,
        gov.effectiveState,
        gov.approvalRev,
        gov.taskRev,
        gov.executable,
        gov.required,
        gov.count,
        gov.remaining,
        gov.selfApproval,
        gov.actorAlreadyDecided,
        gov.canDecide,
        gov.denialCode,
        gov.choices,
        gov.decisions.map((d) => [
          d.decisionId,
          d.actor,
          d.choice,
          d.decidedAt,
          d.reason || "",
          (Array.isArray(d.annotations) ? d.annotations : []).map((a) => [
            a.path,
            a.side,
            a.line,
            a.endLine,
            a.hunk || "",
            a.body,
            a.previewDigest || "",
          ]),
        ]),
      ]),
      selectedId,
      disclosures: wb.disclosures || {},
      review: {
        key: reviewMem.key || "",
        narrow: reviewIsNarrow(),
        wrap: Boolean(reviewMem.wrap),
        whitespace: Boolean(reviewMem.whitespace),
        mode: reviewMem.mode || "unified",
        comments: (reviewMem.comments || []).map((c) => [c.id, c.text, c.resolved, c.kind, c.path, c.hunkIndex, c.endRow, c.startLine, c.endLine]),
        viewed: reviewMem.viewed || [],
        collapsedFiles: reviewMem.collapsedFiles || [],
        expandedFolds: reviewMem.expandedFolds || [],
      },
      approvalLoading: wb.approvalLoading || "",
      selectError: selectError ? [selectError.targetId || "", selectError.code || "", selectError.message || ""] : null,
      detail:
        detail && detailGov
          ? {
              approvalId: detailGov.approvalId,
              kind: detailGov.kind,
              state: detailGov.state,
              effectiveState: detailGov.effectiveState,
              approvalRev: detailGov.approvalRev,
              taskRev: detailGov.taskRev,
              boundDigest: detailGov.boundDigest,
              executable: detailGov.executable,
              selfApproval: detailGov.selfApproval,
              actorAlreadyDecided: detailGov.actorAlreadyDecided,
              canDecide: detailGov.canDecide,
              denialCode: detailGov.denialCode,
              required: detailGov.required,
              count: detailGov.count,
              remaining: detailGov.remaining,
              makerChecker: detailGov.makerChecker,
              creator: detailGov.creator,
              actor: detailGov.actor,
              choices: detailGov.choices,
              decisions: detailGov.decisions,
              preview: previewInfo ? [previewInfo.hasPreview, previewSignature(previewInfo.normalized)] : null,
            }
          : null,
      decision,
    });
  }

  function renderWorkbenchApprovals(task) {
    const state = readWorkspace();
    const wb = getWorkbench();
    const container = byId("consoleApprovals");
    if (!container) return;
    const signature = approvalsRenderSignature(task);
    if (container.childElementCount && wb.sectionKeys.approvals === signature) {
      container.hidden = false;
      return;
    }
    const snapshot = capturePanelsSnapshot(container);
    const now = Date.now();
    const entries = wbApprovalEntries(task, now);
    const detailRaw = wbCurrentApprovalDetail(task);
    const selectedId = wbSelectedApprovalId(task);
    const detail = detailRaw && detailRaw.approvalId === selectedId ? detailRaw : null;
    const detailGov = detail ? approvalGovernance(detail, { task, actor: state.actor, now }) : null;
    const activeDecision = wbActiveDecision(selectedId || wb.decision.approvalId);
    const anyApprovalInFlight = wb.decision.inFlight === true;
    const disclosures = wb.disclosures || {};
    const body = [];
    body.push(
      el("div", { className: "ac-wb-head ac8-page-head" }, [
        el("h2", {
          className: "ac-wb-title ac-sr-only",
          id: "consoleApprovalsTitle",
          attrs: { "data-visually-hidden": "true", "data-heading-dedupe": "approvals-tab", hidden: true },
          text: t("wbApprovalsTitle"),
        }),
      ])
    );
    const reviewQueue = renderReviewQueue(entries, now, selectedId);
    if (reviewQueue) body.push(reviewQueue);

    // Approval selector list is no longer default-visible: it moves into the
    // Approval details disclosure (single pending has the card; >1 has Next pending).
    let approvalList = null;
    if (!entries.length) {
      body.push(
        el("div", { className: "ac8-empty", id: "consoleApprovalsEmpty", attrs: { "data-state": "empty", role: "status" } }, [
          el("h3", { className: "ac8-empty-title", text: t("wbApprovalsEmptyHuman") }),
          el("p", { className: "ac8-empty-body", text: t("wbApprovalsEmptyHint") }),
          uiButton({
            id: "consoleApprovalsEmptyTasks",
            label: t("wbApprovalsEmptyViewTasks"),
            variant: "secondary",
            size: "md",
            attrs: { "data-nav": "tasks", "data-focus-key": "approvals-empty-tasks" },
          }),
        ])
      );
    } else {
      approvalList = el("ul", {
        className: "ac-wb-list ac-approval-selector",
        id: "consoleApprovalList",
        attrs: { "aria-label": t("wbApprovalsTitle") },
      });
      for (const { raw, gov } of entries) {
        const isSelected = gov.approvalId === selectedId;
        const deadline = approvalDeadlineMs(raw, now);
        const row = el("li", {
          className: "ac-wb-approval-row ac-approval-row-compact",
          attrs: {
            "data-approval-row": "true",
            "data-approval-id": gov.approvalId,
            "data-kind": gov.kind,
            "data-state": gov.state,
            "data-effective-state": gov.effectiveState,
            "data-executable": gov.executable ? "true" : "false",
            "data-selected": isSelected ? "true" : "false",
            "aria-current": isSelected ? "true" : undefined,
          },
        });
        const titleLine = el("div", { className: "ac-wb-approval-title" }, [
          el("strong", { text: wbKindText(gov.kind) }),
          wbBadge(wbStateText(gov.effectiveState), gov.effectiveState === "PENDING" ? "waiting" : gov.effectiveState === "DECIDED" ? "done" : "blocked"),
          gov.executable ? null : wbBadge(t("wbApprovalNotExecutable"), "idle"),
          el("code", { className: "ac-wb-mono", text: gov.approvalId }),
        ].filter(Boolean));
        const meta = el("div", { className: "ac-wb-approval-meta" }, [
          el("span", { attrs: { "data-wb-approval": "kindLabel", "data-kind": gov.kind }, text: wbKindText(gov.kind) }),
          el("span", { attrs: { "data-wb-approval": "stateLabel", "data-state": gov.effectiveState }, text: wbStateText(gov.effectiveState) }),
          el("span", { attrs: { "data-wb-approval": "quorum" }, text: t("wbApprovalQuorum", { required: gov.required, count: gov.count, remaining: gov.remaining }) }),
          el("span", { attrs: { "data-wb-approval": "expiry" } }, [wbCountdownNode(`approval:${gov.approvalId}`, deadline, gov.approvalId)]),
        ]);
        const main = el("div", { className: "ac-wb-approval-main" }, [titleLine, meta]);
        const selectDisabled = Boolean(anyApprovalInFlight || wb.approvalLoading);
        const selectButton = uiButton({
          label: isSelected ? t("wbApprovalSelected") : t("wbApprovalSelect"),
          variant: isSelected ? "secondary" : "ghost",
          size: "sm",
          disabled: selectDisabled,
          attrs: {
            "data-wb-action": "select-approval",
            "data-approval-id": gov.approvalId,
            "data-focus-key": `approval-select:${gov.approvalId}`,
            "aria-current": isSelected ? "true" : undefined,
            "data-selected": isSelected ? "true" : "false",
          },
        });
        row.append(main, selectButton);
        approvalList.append(row);
      }
    }

    const detailAttrs = {};
    if (detail && detailGov) {
      detailAttrs["data-approval-id"] = detailGov.approvalId;
      detailAttrs["data-kind"] = detailGov.kind;
      detailAttrs["data-state"] = detailGov.effectiveState;
      detailAttrs["data-executable"] = detailGov.executable ? "true" : "false";
      detailAttrs["data-can-decide"] = detailGov.canDecide ? "true" : "false";
    }
    const detailBox = el("div", {
      className: "ac-wb-detail ac8-decision",
      id: "consoleApprovalDetail",
      attrs: { ...detailAttrs, tabindex: "-1" },
    });

    if (!(detail && detailGov)) {
      detailBox.append(
        el("div", { className: "ac-wb-detail-head" }, [
          el("h3", { id: "consoleApprovalDetailTitle", text: t("wbApprovalDetailTitle") }),
        ])
      );
      if (wb.approvalLoading) {
        detailBox.append(el("p", { className: "ac-wb-hint", id: "consoleApprovalDetailLoading", text: t("wbApprovalDetailLoading") }));
      } else if (wb.approvalSelectError && wb.approvalSelectError.targetId === selectedId && !detail) {
        detailBox.append(
          el("div", {
            className: "ac-wb-alert",
            id: "consoleApprovalDetailError",
            attrs: { role: "alert", "data-code": wb.approvalSelectError.code || "", tabindex: "-1" },
          }, [
            el("strong", { text: t("wbApprovalDetailError") }),
            el("span", { text: wbSingleLine(wb.approvalSelectError.message || t("wbApprovalDetailError"), 240) }),
            wbPanelButton(t("wbApprovalDetailRetry"), "select-approval", {
              "data-approval-id": wb.approvalSelectError.targetId || selectedId,
              id: "consoleApprovalDetailRetry",
            }),
          ])
        );
      } else if (!detail || !detailGov) {
        detailBox.append(el("p", { className: "ac-wb-empty", id: "consoleApprovalNoDetail", text: t("wbApprovalNoDetail") }));
      }
    } else {
      const raw = detail;
      const gov = detailGov;
      const deadline = approvalDeadlineMs(raw, now);
      const heading = approvalDefaultHeading(gov);
      const previewInfo = wbApprovalPreviewFor(raw);
      const normalizedPreview = previewInfo.normalized || null;
      const previewOk = previewInfo.hasPreview && normalizedPreview && normalizedPreview.status === "ok";
      const summaryParts = changeSummaryParts(previewInfo);
      const scenarioName = scenarioLabelFor(task) || t("wbDefaultNoScenario");
      const summaryText = summaryParts.hasPreview
        ? t("wbDefaultChangeSummary", {
            scenario: scenarioName,
            files: String(summaryParts.files),
            additions: String(summaryParts.additions),
            deletions: String(summaryParts.deletions),
          })
        : summaryParts.malformed
          ? t("wbDefaultChangeSummaryMalformed", { scenario: scenarioName })
          : t("wbDefaultChangeSummaryNoPreview", { scenario: scenarioName });

      // --- Decision card header: human title/status + one human countdown ---
      const countdown = gov.effectiveState === "PENDING"
        ? el("span", { className: "ac8-countdown", id: "consoleApprovalCountdown" }, [
            wbCountdownNode("detail", deadline, gov.approvalId),
          ])
        : null;
      detailBox.append(
        el("div", { className: "ac8-card-head", id: "consoleApprovalCardHead" }, [
          el("div", { className: "ac8-card-title-row" }, [
            el("h3", { className: "ac8-card-title", id: "consoleApprovalDetailTitle", text: t(heading.titleKey) }),
            wbBadge(t(heading.statusKey), heading.tone, { id: "consoleApprovalStatus", "data-approval-status": "true" }),
            countdown,
          ].filter(Boolean)),
          el("p", { className: "ac8-summary", id: "consoleApprovalChangeSummary", attrs: { "data-summary-has-preview": summaryParts.hasPreview ? "true" : "false" }, text: summaryText }),
        ])
      );

      // --- Who: creator sentence, reviewer position, quorum, latest (if any) ---
      const creatorText = wbSingleLine(gov.creator, 128) || "—";
      const whoChildren = [
        el("p", {
          className: "ac8-who-line",
          attrs: { "data-who": "creator" },
          text: gvkIsFinal(gov.kind)
            ? t("wbDefaultWhoFinal", { creator: creatorText })
            : t("wbDefaultWhoCorrection", { creator: creatorText }),
        }),
      ];
      const posKey = gov.effectiveState === "PENDING"
        ? approverPositionKey(gov, { actor: state.actor, creator: gov.creator })
        : "";
      if (posKey) whoChildren.push(el("p", { className: "ac8-who-line", attrs: { "data-who": "position" }, text: t(posKey) }));
      let quorumText = "";
      if (gov.required > 1 || gov.count > 0) {
        quorumText = gov.required > 0 && gov.count >= gov.required
          ? t("wbDefaultQuorumComplete", { required: String(gov.required) })
          : t("wbDefaultQuorum", { required: String(gov.required), recorded: String(gov.count), remaining: String(gov.remaining) });
      } else if (gov.required === 1) {
        quorumText = t("wbDefaultQuorumOne");
      }
      if (quorumText) {
        whoChildren.push(el("p", { className: "ac8-who-line ac8-quorum", id: "consoleApprovalQuorum", text: quorumText }));
      }
      if (gov.effectiveState === "PENDING" && gov.count > 0) {
        const latest = approvalLatestDecision(gov, raw);
        if (latest) {
          whoChildren.push(el("p", { className: "ac8-who-line", id: "consoleApprovalLatestDecision", text: t("wbDefaultLatestDecision", { choice: latest.choice, actor: latest.actor }) }));
        }
      }
      detailBox.append(el("div", { className: "ac8-who", id: "consoleApprovalWho" }, whoChildren));

      // Stage 8 Gate P1: one plain consequence sentence answers what the primary
      // and the other choices do (visible default; no tokens/advisory added).
      if (gov.effectiveState === "PENDING") {
        detailBox.append(
          el("p", {
            className: "ac8-consequence",
            id: "consoleApprovalConsequence",
            attrs: { "data-consequence": gvkIsFinal(gov.kind) ? "accept" : "approve" },
            text: gvkIsFinal(gov.kind)
              ? t("wbDefaultConsequenceFinal")
              : t("wbDefaultConsequenceCorrection"),
          })
        );
      }

      // --- Blocked one-line reason / outcome (no choices if unavailable) ---
      const blockedKey = defaultBlockedReasonKey(gov);
      const blockedText = gov.effectiveState === "DECIDED" ? "" : blockedKey ? t(blockedKey) : "";
      if (blockedText) {
        detailBox.append(el("p", { className: "ac8-blocked", id: "consoleApprovalBlockedReason", attrs: { role: "status", "data-blocked": "true" }, text: blockedText }));
      }
      if (gov.effectiveState === "DECIDED") {
        const latest = approvalLatestDecision(gov, raw);
        if (latest) {
          detailBox.append(el("p", { className: "ac8-outcome", id: "consoleApprovalOutcome", attrs: { "data-outcome": latest.choiceRaw }, text: t("wbDefaultOutcome", { choice: latest.choice, actor: latest.actor }) }));
        }
      }

      // --- Review changes on-demand region (always in DOM; hidden by default) ---
      const reviewChangesOpen = Boolean(disclosures[`${gov.approvalId}:review-changes`]);
      const previewDisclosure = disclosures[`${gov.approvalId}:preview`];
      const previewOpen = reviewChangesOpen ? previewDisclosure !== false : previewDisclosure === true;
      // Stage 15 / 5B: persisted annotations from ALL server-confirmed decisions
      // are also listed in the diff review area (read-only; no drafts here).
      const persistedReviewEntries = persistedAnnotationEntries(gov.decisions);
      const reviewChangesChildren = [];
      if (persistedReviewEntries.length) {
        reviewChangesChildren.push(
          persistedAnnotationsBlock(persistedReviewEntries, {
            id: "consoleReviewPersistedAnnotations",
            headingKey: "wbPersistedAnnotationsReviewHeading",
            context: "review-changes",
            rowIdPrefix: "consoleReviewPersistedAnnotation",
          })
        );
      }
      reviewChangesChildren.push(
        el("details", {
          className: "ac-disclosure ac8-review-diff",
          id: "consoleApprovalPreviewDetails",
          attrs: {
            "data-wb-disclosure": "preview",
            "data-approval-id": gov.approvalId,
            ...(previewOpen ? { open: "" } : {}),
          },
        }, [
          el("summary", { className: "ac-disclosure-summary", id: "consoleApprovalPreviewSummary", text: t("wbPreviewDisclosureSummary") }),
          el("div", { className: "ac-disclosure-body" }, [renderApprovalPreviewSection(raw)]),
        ])
      );
      const reviewChangesRegion = el("section", {
        className: "ac8-review-changes",
        id: "consoleReviewChanges",
        attrs: {
          "data-wb-disclosure": "review-changes",
          "data-approval-id": gov.approvalId,
          "data-open": reviewChangesOpen ? "true" : "false",
        },
        hidden: !reviewChangesOpen,
      }, reviewChangesChildren);

      // --- Actions: primary + Review changes + Other choices (or FINAL RETURN) ---
      if (gvkIsFinal(gov.kind) && gov.effectiveState === "PENDING" &&
          task.requirementReview && raw.runId === task.currentRunId) {
        detailBox.append(requirementReview(t, task.requirementReview, task.goal?.instructionRef, false));
      }
      const review = acceptance.decision(task, raw);
      acceptance.renderReview(detailBox, review, gov, activeDecision.inFlight);
      const serverChoices = Array.isArray(raw.choices) ? raw.choices : [];
      const plan = partitionApprovalChoices(serverChoices, gov.kind, { canDecide: gov.canDecide });
      const actions = el("div", { className: "ac8-card-actions", id: "consoleApprovalActions" });
      if (gov.canDecide && !review?.blocked) {
        const choicesBox = el("div", {
          className: "ac-wb-choices ac8-choices",
          id: "consoleApprovalChoices",
          attrs: {
            role: "group",
            "aria-label": t("wbApprovalChoicesTitle"),
            "aria-busy": activeDecision.inFlight ? "true" : "false",
          },
        });
        if (isNonEmptyChoiceSet(plan)) {
          for (const choice of plan.primary) choicesBox.append(approvalDefaultChoiceButton(choice, { gov, activeDecision }));
          for (const choice of plan.secondary) choicesBox.append(approvalDefaultChoiceButton(choice, { gov, activeDecision }));
          if (plan.other.length) {
            const otherDetails = el("details", {
              className: "ac8-other-choices",
              id: "consoleApprovalOtherChoices",
              attrs: { "data-other-choices": "true" },
            }, [
              el("summary", { className: "ac8-other-summary", id: "consoleApprovalOtherChoicesSummary", text: t("wbDefaultOtherChoices") }),
              el("div", { className: "ac8-other-body" }, plan.other.map((choice) => approvalDefaultChoiceButton(choice, { gov, activeDecision }))),
            ]);
            choicesBox.append(otherDetails);
          }
        } else {
          choicesBox.append(el("p", { className: "ac-wb-empty", id: "consoleApprovalChoicesEmpty", text: t("wbApprovalChoicesEmpty") }));
        }
        if (review && !review.complete) {
          const accept = choicesBox.querySelector('[data-choice="ACCEPT"]');
          if (accept) accept.disabled = true;
        }
        actions.append(choicesBox);
      } else {
        actions.append(el("div", { className: "ac-wb-choices", id: "consoleApprovalChoices", attrs: { hidden: "hidden" } }));
      }
      if (previewInfo.hasPreview) {
        actions.append(
          uiButton({
            id: "consoleReviewChangesToggle",
            label: t("wbDefaultReviewChanges"),
            variant: "secondary",
            size: "md",
            attrs: {
              "data-wb-action": "toggle-review-changes",
              "data-focus-key": "review-changes-toggle",
              "aria-controls": "consoleReviewChanges",
              "aria-expanded": reviewChangesOpen ? "true" : "false",
            },
          })
        );
      }
      if (actions.childElementCount) detailBox.append(actions);

      // --- Optional note (default-closed disclosure, right under the card actions) ---
      const reviewNoteSection = renderApprovalReviewNoteSection(raw, gov, task);
      if (reviewNoteSection) {
        const noteOpen = Boolean(disclosures[`${gov.approvalId}:review-note`]);
        detailBox.append(
          el("details", {
            className: "ac-disclosure ac8-note",
            id: "consoleReviewNoteDetails",
            attrs: {
              "data-wb-disclosure": "review-note",
              "data-approval-id": gov.approvalId,
              ...(noteOpen ? { open: "" } : {}),
            },
          }, [
            el("summary", { className: "ac-disclosure-summary", id: "consoleReviewNoteSummary", text: t("wbReviewNoteDisclosureSummary") }),
            el("div", { className: "ac-disclosure-body" }, [
              reviewNoteSection,
              el("p", { className: "ac-wb-hint", id: "consoleApprovalChoicesHint", text: t("wbApprovalVetoDirectHint") }),
            ]),
          ])
        );
      }

      detailBox.append(reviewChangesRegion);
      detailBox.append(
        el("p", { className: "ac8-advisory", id: "consoleApprovalAdvisory", attrs: { "data-advisory": "true" }, text: t("wbDefaultAdvisory") })
      );

      // --- Approval details (preflight/eligibility/maker-checker original text + all approvals list) ---
      const approvalDetailChildren = [];
      if (approvalList) approvalDetailChildren.push(approvalList);
      const actorText = wbSingleLine(state.actor, 128) || "—";
      if (gov.makerChecker && !gov.selfApproval) {
        const denialReason = gov.canDecide ? "" : wbDecisionDenialText(gov, "", false) || t("wbApprovalDecisionsDisabled");
        approvalDetailChildren.push(
          el("div", {
            className: "ac-wb-alert",
            id: "consoleApprovalMakerCheckerNote",
            attrs: {
              "data-tone": "warning",
              "data-maker-checker": "true",
              "data-can-decide": gov.canDecide ? "true" : "false",
              "data-self-blocked": "false",
            },
            text: gov.canDecide
              ? t("wbApprovalMakerCheckerNoteEnabled", { actor: actorText, creator: creatorText })
              : t("wbApprovalMakerCheckerNoteBlocked", { actor: actorText, creator: creatorText, reason: denialReason }),
          })
        );
      }
      if (gov.selfApproval) {
        approvalDetailChildren.push(
          el("div", {
            className: "ac-wb-alert",
            id: "consoleApprovalSelfWarning",
            attrs: { "data-tone": "warning", "data-self-blocked": "true", "data-maker-checker": "true", role: "status" },
            text: t("wbApprovalSelfWarningMerged", { actor: actorText, creator: creatorText }),
          })
        );
      }
      if (gov.actorAlreadyDecided) {
        approvalDetailChildren.push(
          el("div", {
            className: "ac-wb-alert",
            id: "consoleApprovalAlreadyDecided",
            attrs: { "data-tone": "warning", "data-already-decided": "true", role: "status" },
            text: t("wbApprovalAlreadyDecided"),
          })
        );
      }
      if (!gov.executable && gov.effectiveState !== "DECIDED") {
        approvalDetailChildren.push(
          el("div", {
            className: "ac-wb-alert",
            id: "consoleApprovalNotExecutable",
            attrs: { "data-tone": "warning", "data-executable": "false", role: "status" },
            text: t("wbApprovalNotExecutableWarning", { state: wbStateText(gov.effectiveState), executable: String(gov.executable) }),
          })
        );
      }
      approvalDetailChildren.push(renderApprovalPreflightSection(gov, raw, now));
      detailBox.append(
        el("details", {
          className: "ac-disclosure ac8-approval-details",
          id: "consoleApprovalDetails",
          attrs: {
            "data-wb-disclosure": "approval-details",
            "data-approval-id": gov.approvalId,
            ...(disclosures[`${gov.approvalId}:approval-details`] ? { open: "" } : {}),
          },
        }, [
          el("summary", { className: "ac-disclosure-summary", id: "consoleApprovalDetailsSummary", text: t("wbDefaultApprovalDetails") }),
          el("div", { className: "ac-disclosure-body" }, approvalDetailChildren),
        ])
      );

      // --- Technical details (all raw ids/digests/enums/flags; default closed) ---
      detailBox.append(
        el("details", {
          className: "ac-disclosure ac8-technical-details",
          id: "consoleApprovalTechnicalDetails",
          attrs: {
            "data-wb-disclosure": "technical-details",
            "data-approval-id": gov.approvalId,
            ...(disclosures[`${gov.approvalId}:technical-details`] ? { open: "" } : {}),
          },
        }, [
          el("summary", { className: "ac-disclosure-summary", id: "consoleApprovalTechnicalDetailsSummary", text: t("wbDefaultTechnicalDetails") }),
          el("div", { className: "ac-disclosure-body" }, [renderApprovalTechnicalDetails(task, raw, gov)]),
        ])
      );

      // --- Decisions (7B history/reasons + 5B persisted annotations; closed by
      // default, auto-opened after a successful decision, and auto-opened when
      // any decision carries persisted annotations so another approver sees them
      // immediately) ---
      const hasPersistedAnnotations = gov.decisions.some(
        (item) => item && Array.isArray(item.annotations) && item.annotations.length > 0
      );
      const decisionsOpen = Boolean(disclosures[`${gov.approvalId}:decisions`]) || hasPersistedAnnotations;
      const decisionsChildren = [
        el("h4", { className: "ac-wb-subtitle", text: t("wbApprovalDecisionsTitle") }),
        approvalDecisionsList(gov),
      ];
      const decisionsSummary = gov.decisions.length
        ? t("wbDefaultDecisionsCount", { count: String(gov.decisions.length) })
        : t("wbDefaultDecisions");
      detailBox.append(
        el("details", {
          className: "ac-disclosure ac8-decisions",
          id: "consoleApprovalDecisionsDetails",
          attrs: {
            "data-wb-disclosure": "decisions",
            "data-approval-id": gov.approvalId,
            ...(decisionsOpen ? { open: "" } : {}),
          },
        }, [
          el("summary", { className: "ac-disclosure-summary", id: "consoleApprovalDecisionsSummary", text: decisionsSummary }),
          el("div", { className: "ac-disclosure-body" }, decisionsChildren),
        ])
      );
    }

    // Decision status/error/notice live in the default layer (outside every
    // disclosure) so 422/409/stale/in-flight feedback is always visible.
    detailBox.append(
      el("p", {
        className: "ac-wb-status",
        id: "consoleDecisionStatus",
        attrs: { role: "status", "aria-live": "polite", tabindex: "-1", "data-approval-id": activeDecision.approvalId || "" },
        text: activeDecision.inFlight ? t("wbDecisionSubmitting", { choice: wbChoiceText(activeDecision.choice) }) : "",
      })
    );
    if (activeDecision.error) {
      detailBox.append(
        el("div", {
          className: "ac-wb-alert",
          id: "consoleDecisionError",
          attrs: { role: "alert", "data-code": activeDecision.error.code || "", "data-approval-id": activeDecision.approvalId || "", tabindex: "-1" },
        }, [
          el("strong", { text: t("wbDecisionErrorTitle") }),
          el("span", { text: wbDecisionErrorText(activeDecision.error) }),
        ])
      );
    }
    if (activeDecision.notice) {
      detailBox.append(
        el("div", {
          className: "ac-wb-notice",
          id: "consoleDecisionNotice",
          attrs: {
            role: "status",
            "aria-live": "polite",
            "data-partial": activeDecision.notice.partial ? "true" : "false",
            "data-approval-id": activeDecision.approvalId || "",
            tabindex: "-1",
          },
          text: wbDecisionNoticeText(activeDecision.notice),
        })
      );
    }
    if (entries.length) body.push(detailBox);
    container.hidden = false;
    container.replaceChildren(...body);
    rememberPanel("approvals", signature);
    restorePanelsSnapshot(container, snapshot);
  }

  return { renderWorkbenchApprovals };
}
