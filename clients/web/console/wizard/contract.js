import { el } from "../core/dom.js";
import { cleanTextLocal, badge } from "./text.js";

// Advanced step 2. Review the clauses, open questions and acceptance criteria.
export function createContractStep({ ui, store, editor, compiler, fields, checks }) {
  const { T } = ui;
  const { agentAssumptionsBlock, stepErrorBlock } = fields;
  const { preflightBlock } = checks;

  function sourceForClause(clauseId) {
    const { draft } = store;
    const candidate = (draft.compilerCandidates || []).find(
      (item) => item && item.candidateId === clauseId
    );
    if (candidate && candidate.source) return candidate;
    return null;
  }

  function clauseQuoteBlock(clauseId) {
    const candidate = sourceForClause(clauseId);
    if (!candidate) return null;
    const source = candidate.source || {};
    const kind =
      source.kind === "EXPLICIT"
        ? "EXPLICIT"
        : source.kind === "IMPLIED"
          ? "IMPLIED"
          : String(source.kind || "UNKNOWN");
    const details = [];
    details.push(
      el("p", {
        className: "ac-clause-quote",
        text: T("wizardClauseSource", {
          kind,
          quote: source.quote ? cleanTextLocal(source.quote, 600) : T("wizardClauseSourceMissing"),
        }),
      })
    );
    const meta = el("div", { className: "ac-clause-meta" });
    meta.append(badge(kind, kind === "EXPLICIT" ? "done" : kind === "IMPLIED" ? "waiting" : "idle"));
    if (candidate.confidence) meta.append(badge(T("wizardClauseConfidence", { confidence: candidate.confidence }), "idle"));
    if (source.start !== null && source.start !== undefined) {
      meta.append(
        badge(`span ${source.start}–${source.end ?? "?"}`, "idle", {
          sourceStart: source.start,
          sourceEnd: source.end,
        })
      );
    }
    details.push(meta);
    if (candidate.rationale) {
      details.push(
        el("p", { className: "ac-clause-detail", text: T("wizardClauseRationale", { rationale: candidate.rationale }) })
      );
    }
    if (Array.isArray(source.derivedFrom) && source.derivedFrom.length) {
      details.push(
        el("p", {
          className: "ac-clause-detail",
          text: T("wizardClauseDerived", { ids: source.derivedFrom.join(", ") }),
        })
      );
    }
    return details;
  }

  function clauseEditorForm() {
    const { editing, editorDraft } = editor;
    if (!editing || !editorDraft) return null;
    const values = editorDraft.values || {};
    const isRequirement = editing.group === "requirements";
    const form = el("div", { className: "ac-clause-form", attrs: { "data-clause-editor": editing.group } });
    const input = (name, label, value, options = {}) =>
      el("label", { className: "ac-wizard-label", attrs: { "data-span": options.span || "1" } }, [
        el("span", { text: label }),
        options.select
          ? el(
              "select",
              {
                className: "ac-wizard-select",
                attrs: { "data-clause-field": name, "aria-label": label },
              },
              options.options.map((option) =>
                el("option", {
                  attrs: { value: option, selected: String(value) === option ? "selected" : undefined },
                  text: option,
                })
              )
            )
          : el("input", {
              className: "ac-wizard-input",
              attrs: {
                type: "text",
                value: value === undefined || value === null ? "" : String(value),
                "data-clause-field": name,
                "aria-label": label,
                autocomplete: "off",
                spellcheck: "false",
              },
            }),
      ]);
    if (isRequirement) {
      form.append(
        input("statement", T("wizardClauseStatementLabel"), values.statement || "", { span: "2" }),
        input("conditions", T("wizardClauseConditionsLabel"), values.conditions || "", { span: "2" })
      );
    } else {
      form.append(
        input("clauseId", T("wizardClauseIdLabel"), values.clauseId || ""),
        input("subject", T("wizardClauseSubjectLabel"), values.subject || "DEVELOPMENT", {
          select: true,
          options: ["DEVELOPMENT", "RUNTIME", "AGENT", "USER"],
        }),
        input("objectRef", T("wizardClauseObjectLabel"), values.objectRef || "", { span: "2" }),
        input("action", T("wizardClauseActionLabel"), values.action || "write"),
        input("phase", T("wizardClausePhaseLabel"), values.phase || "IMPLEMENT"),
        input("sourceRef", T("wizardClauseSourceLabel"), values.sourceRef || "requirement#chars:0-0", { span: "2" }),
        input("conditions", T("wizardClauseConditionsLabel"), values.conditions || "", { span: "2" }),
        input("exceptions", T("wizardClauseExceptionsLabel"), values.exceptions || "", { span: "2" })
      );
    }
    form.append(
      el("div", { className: "ac-wizard-row-start", attrs: { "data-span": "2" } }, [
        el("button", {
          className: "ac-button ac-primary",
          attrs: { type: "button", "data-action": "wizard-save-clause" },
          text: T("wizardSave"),
        }),
        el("button", {
          className: "ac-button ac-subtle",
          attrs: { type: "button", "data-action": "wizard-cancel-edit" },
          text: T("wizardCancelEdit"),
        }),
      ])
    );
    return form;
  }

  function clauseCard(side, index, clause) {
    const clauseId = clause.clauseId || `${side}[${index}]`;
    const card = el("article", {
      className: "ac-clause-card",
      attrs: {
        "data-clause-id": clauseId,
        "data-clause-card": "true",
        "data-clause-index": String(index),
        "data-clause-side": side,
      },
    });
    const head = el("div", { className: "ac-clause-head" }, [
      el("div", {}, [
        el("h4", { className: "ac-clause-title", text: clauseId }),
        el("span", { className: "ac-row-id", text: clause.objectRef || "" }),
      ]),
      el("div", { className: "ac-clause-actions" }, [
        el("button", {
          className: "ac-button ac-subtle",
          attrs: {
            type: "button",
            "data-action": "wizard-edit-clause",
            "data-group": side,
            "data-index": String(index),
            "data-clause-target": clauseId,
          },
          text: T("wizardEdit"),
        }),
        el("button", {
          className: "ac-button ac-subtle",
          attrs: {
            type: "button",
            "data-action": "wizard-delete-clause",
            "data-group": side,
            "data-index": String(index),
            "data-clause-target": clauseId,
          },
          text: T("wizardDelete"),
        }),
      ]),
    ]);
    const meta = el("div", { className: "ac-clause-meta" });
    meta.append(
      badge(clause.polarity || side.toUpperCase(), side === "allow" ? "running" : "blocked"),
      badge(`subject ${clause.subject || "?"}`, "idle"),
      badge(`action ${clause.action || "?"}`, "idle")
    );
    if (clause.phase) meta.append(badge(`phase ${clause.phase}`, "idle"));
    if (clause.confirmedBy) meta.append(badge(`confirmedBy ${clause.confirmedBy}`, "idle"));
    if (clause.verification) meta.append(badge(`verification ${clause.verification}`, "idle"));
    card.append(head, meta);
    const detailParts = [];
    if (Array.isArray(clause.conditions) && clause.conditions.length) {
      detailParts.push(
        el("p", {
          className: "ac-clause-detail",
          text: T("wizardClauseConditions", { conditions: clause.conditions.join("; ") }),
        })
      );
    }
    if (Array.isArray(clause.exceptions) && clause.exceptions.length) {
      detailParts.push(
        el("p", {
          className: "ac-clause-detail",
          text: T("wizardClauseExceptions", { exceptions: clause.exceptions.join("; ") }),
        })
      );
    }
    if (clause.sourceRef) {
      detailParts.push(
        el("p", { className: "ac-clause-detail", text: `sourceRef: ${clause.sourceRef}` })
      );
    }
    for (const item of clauseQuoteBlock(clauseId) || []) detailParts.push(item);
    card.append(...detailParts);
    return card;
  }

  function clauseGroup(side, titleKey, hintKey, emptyKey, addAction, addLabelKey) {
    const { draft } = store;
    const { editing } = editor;
    const list = Array.isArray(draft.goal[side]) ? draft.goal[side] : [];
    const group = el("section", {
      className: "ac-clause-group",
      attrs: { "data-clause-group": side },
    });
    group.append(
      el("div", { className: "ac-clause-group-head" }, [
        el("h3", { className: "ac-clause-group-title" }, [
          el("span", { text: T(titleKey) }),
          el("span", { className: "ac-section-count", text: String(list.length) }),
        ]),
        el("button", {
          className: "ac-button ac-subtle",
          attrs: {
            type: "button",
            "data-action": addAction,
            "data-group": side,
          },
          text: T(addLabelKey),
        }),
      ]),
      el("p", { className: "ac-hint", text: T(hintKey) })
    );
    if (editing && editing.group === side && editing.index === null) {
      group.append(clauseEditorForm());
    }
    if (!list.length) {
      group.append(el("p", { className: "ac-hint", text: T(emptyKey) }));
    }
    for (const [index, clause] of list.entries()) {
      const editingThis =
        editing && editing.group === side && editing.index === index;
      if (editingThis) {
        group.append(clauseEditorForm());
      } else {
        group.append(clauseCard(side, index, clause));
      }
    }
    return group;
  }

  function requirementsGroup() {
    const { draft } = store;
    const { editing } = editor;
    const list = Array.isArray(draft.requirements) ? draft.requirements : [];
    const group = el("section", {
      className: "ac-clause-group",
      attrs: { "data-clause-group": "requirements" },
    });
    group.append(
      el("div", { className: "ac-clause-group-head" }, [
        el("h3", { className: "ac-clause-group-title" }, [
          el("span", { text: T("wizardGroupRequirements") }),
          el("span", { className: "ac-section-count", text: String(list.length) }),
        ]),
        el("button", {
          className: "ac-button ac-subtle",
          attrs: { type: "button", "data-action": "wizard-add-requirement", "data-group": "requirements" },
          text: T("wizardAddRequirement"),
        }),
      ]),
      el("p", { className: "ac-hint", text: T("wizardGroupRequirementsHint") })
    );
    if (editing && editing.group === "requirements" && editing.index === null) {
      group.append(clauseEditorForm());
    }
    if (!list.length) {
      group.append(el("p", { className: "ac-hint", text: T("wizardClauseEmptyRequirements") }));
    }
    for (const [index, requirement] of list.entries()) {
      const editingThis =
        editing && editing.group === "requirements" && editing.index === index;
      if (editingThis) {
        group.append(clauseEditorForm());
        continue;
      }
      const card = el("article", {
        className: "ac-clause-card",
        attrs: {
          "data-clause-id": requirement.candidateId || `req-${index + 1}`,
          "data-clause-card": "requirement",
          "data-requirement-index": String(index),
        },
      });
      card.append(
        el("div", { className: "ac-clause-head" }, [
          el("h4", {
            className: "ac-clause-title",
            text: requirement.candidateId || `req-${index + 1}`,
          }),
          el("div", { className: "ac-clause-actions" }, [
            el("button", {
              className: "ac-button ac-subtle",
              attrs: {
                type: "button",
                "data-action": "wizard-edit-requirement",
                "data-group": "requirements",
                "data-index": String(index),
              },
              text: T("wizardEdit"),
            }),
            el("button", {
              className: "ac-button ac-subtle",
              attrs: {
                type: "button",
                "data-action": "wizard-delete-requirement",
                "data-index": String(index),
              },
              text: T("wizardDelete"),
            }),
          ]),
        ]),
        el("p", { className: "ac-clause-detail", text: requirement.statement || "" })
      );
      if (Array.isArray(requirement.conditions) && requirement.conditions.length) {
        card.append(
          el("p", {
            className: "ac-clause-detail",
            text: T("wizardClauseConditions", { conditions: requirement.conditions.join("; ") }),
          })
        );
      }
      const meta = el("div", { className: "ac-clause-meta" });
      if (requirement.confidence) meta.append(badge(T("wizardClauseConfidence", { confidence: requirement.confidence }), "idle"));
      if (requirement.source && requirement.source.kind) {
        meta.append(badge(String(requirement.source.kind), requirement.source.kind === "EXPLICIT" ? "done" : "waiting"));
      }
      if (meta.children.length) card.append(meta);
      if (requirement.source && requirement.source.quote) {
        card.append(
          el("p", {
            className: "ac-clause-quote",
            text: T("wizardClauseSource", {
              kind: requirement.source.kind || "UNKNOWN",
              quote: cleanTextLocal(requirement.source.quote, 600),
            }),
          })
        );
      }
      if (requirement.rationale) {
        card.append(
          el("p", {
            className: "ac-clause-detail",
            text: T("wizardClauseRationale", { rationale: requirement.rationale }),
          })
        );
      }
      group.append(card);
    }
    return group;
  }

  function acceptanceGroup() {
    const { draft } = store;
    const { acceptanceInput } = editor;
    const refs = Array.isArray(draft.goal.acceptanceRefs) ? draft.goal.acceptanceRefs : [];
    const candidates = Array.isArray(draft.acceptanceCandidates)
      ? draft.acceptanceCandidates
      : [];
    const group = el("section", {
      className: "ac-clause-group",
      attrs: { "data-clause-group": "acceptance" },
    });
    group.append(
      el("div", { className: "ac-clause-group-head" }, [
        el("h3", { className: "ac-clause-group-title" }, [
          el("span", { text: T("wizardGroupAcceptance") }),
          el("span", { className: "ac-section-count", text: String(refs.length) }),
        ]),
      ]),
      el("p", { className: "ac-hint", text: T("wizardGroupAcceptanceHint") })
    );
    if (!refs.length) {
      group.append(el("p", { className: "ac-hint", text: T("wizardClauseEmptyAcceptance") }));
    }
    for (const [index, ref] of refs.entries()) {
      const card = el("article", {
        className: "ac-clause-card",
        attrs: { "data-clause-id": ref, "data-clause-card": "acceptance", "data-acceptance-ref": ref },
      });
      card.append(
        el("div", { className: "ac-clause-head" }, [
          el("h4", { className: "ac-clause-title", text: ref }),
          el("div", { className: "ac-clause-actions" }, [
            el("button", {
              className: "ac-button ac-subtle",
              attrs: {
                type: "button",
                "data-action": "wizard-remove-acceptance",
                "data-index": String(index),
                "data-ref": ref,
              },
              text: T("wizardDelete"),
            }),
          ]),
        ])
      );
      const candidate = candidates.find(
        (item) => item && (item.statement || "").includes(ref)
      );
      if (candidate) {
        if (candidate.source && candidate.source.quote) {
          card.append(
            el("p", {
              className: "ac-clause-quote",
              text: T("wizardClauseSource", {
                kind: candidate.source.kind || "UNKNOWN",
                quote: cleanTextLocal(candidate.source.quote, 500),
              }),
            })
          );
        }
        if (candidate.confidence) {
          card.append(
            el("div", { className: "ac-clause-meta" }, [
              badge(T("wizardClauseConfidence", { confidence: candidate.confidence }), "idle"),
            ])
          );
        }
        if (candidate.rationale) {
          card.append(
            el("p", {
              className: "ac-clause-detail",
              text: T("wizardClauseRationale", { rationale: candidate.rationale }),
            })
          );
        }
      }
      group.append(card);
    }
    const addInput = el("input", {
      className: "ac-wizard-input",
      id: "wizardAddAcceptanceInput",
      attrs: {
        type: "text",
        placeholder: T("wizardAddAcceptancePlaceholder"),
        "aria-label": T("wizardAddAcceptance"),
        autocomplete: "off",
        maxlength: "64",
      },
    });
    addInput.value = acceptanceInput;
    group.append(
      el("div", { className: "ac-wizard-row-start" }, [
        addInput,
        el("button", {
          className: "ac-button",
          attrs: { type: "button", "data-action": "wizard-add-acceptance" },
          text: T("wizardAddAcceptance"),
        }),
      ])
    );
    return group;
  }

  function questionsBlock() {
    const { draft } = store;
    const questions = Array.isArray(draft.questions) ? draft.questions : [];
    const section = el("section", {
      className: "ac-wizard-section",
      id: "wizardQuestions",
      attrs: { "data-wizard-questions": "true" },
    });
    section.append(
      el("h3", { className: "ac-wizard-section-title", text: T("wizardQuestionTitle") }),
      el("p", { className: "ac-hint", text: T("wizardQuestionHint") })
    );
    if (!questions.length) {
      section.append(el("p", { className: "ac-hint", text: T("wizardQuestionNone") }));
      return section;
    }
    const list = el("div", { className: "ac-question-list" });
    for (const question of questions) {
      const card = el("article", {
        className: "ac-question-card",
        attrs: {
          "data-question-id": question.questionId || "",
          "data-related": (question.relatedCandidateIds || []).join(","),
        },
      });
      card.append(
        ...[
          el("p", { className: "ac-question-text", text: question.question || "" }),
          question.reason
            ? el("p", { className: "ac-question-reason", text: question.reason })
            : null,
          question.relatedCandidateIds && question.relatedCandidateIds.length
            ? el("p", {
                className: "ac-question-reason",
                text: T("wizardQuestionRelated", {
                  ids: question.relatedCandidateIds.join(", "),
                }),
              })
            : null,
          el("div", { className: "ac-wizard-row-start" }, [
            el("button", {
              className: "ac-button ac-subtle",
              attrs: { type: "button", "data-action": "wizard-edit-requirement" },
              text: T("wizardAnswerQuestion"),
            }),
          ]),
        ].filter(Boolean)
      );
      list.append(card);
    }
    section.append(list);
    return section;
  }

  function compilerWarningsBlock() {
    const { draft } = store;
    const allWarnings = Array.isArray(draft.warnings) ? draft.warnings : [];
    // Agent assumptions are rendered in a compact, neutral review block below
    // (agentAssumptionsBlock), not as compiler warning cards.
    const warnings = allWarnings.filter(
      (warning) =>
        typeof warning === "string" &&
        !warning.startsWith("AGENT_ASSUMPTION:") &&
        !warning.startsWith("AGENT_AC_DEFAULT:")
    );
    if (!warnings.length) {
      return el("span", { hidden: true, attrs: { "data-compiler-warnings": "empty" } });
    }
    const section = el("section", {
      className: "ac-wizard-section",
      id: "wizardCompilerWarnings",
      attrs: { "data-compiler-warnings": "true" },
    });
    section.append(
      el("h3", { className: "ac-wizard-section-title", text: T("wizardWarningsTitle") }),
      el(
        "ul",
        { className: "ac-preflight-list" },
        warnings.map((warning) =>
          el("li", {
            className: "ac-preflight-item",
            attrs: { "data-severity": "warning", "data-compiler-warning": "true" },
            text: warning,
          })
        )
      )
    );
    return section;
  }

  function renderStep2() {
    const { draft } = store;
    const { editing } = editor;
    const { compileState } = compiler;
    const panel = el("section", {
      className: "ac-wizard-panel",
      id: "wizardPanel2",
      attrs: { "data-wizard-panel": "2", tabindex: "-1" },
    });
    panel.append(
      el("h2", {
        className: "ac-wizard-section-title",
        id: "wizardStepHeading2",
        attrs: { tabindex: "-1" },
        text: T("wizardStep2Title"),
      }),
      el("p", { className: "ac-wizard-intro", text: T("wizardStep2Subtitle") }),
      el("p", {
        className: "ac-inline-note",
        attrs: { "data-tone": "info" },
        text: T("wizardRequirementsGuidance"),
      })
    );
    if (draft.fallback || (draft.compiler && draft.compiler.fallback)) {
      panel.append(
        el("div", {
          className: "ac-inline-note",
          attrs: {
            "data-tone": "warning",
            "data-compiler-fallback": "true",
            tabindex: "-1",
          },
          text: `${T("wizardFallbackTitle")}: ${T("wizardFallbackBody")}`,
        })
      );
    }
    panel.append(
      clauseGroup(
        "allow",
        "wizardGroupAllow",
        "wizardGroupAllowHint",
        "wizardClauseEmptyAllow",
        "wizard-add-allow",
        "wizardAddAllow"
      ),
      clauseGroup(
        "deny",
        "wizardGroupDeny",
        "wizardGroupDenyHint",
        "wizardClauseEmptyDeny",
        "wizard-add-deny",
        "wizardAddDeny"
      ),
      requirementsGroup(),
      acceptanceGroup(),
      questionsBlock(),
      ...(agentAssumptionsBlock() ? [agentAssumptionsBlock()] : []),
      compilerWarningsBlock(),
      preflightBlock(),
      stepErrorBlock(),
      el("div", { className: "ac-wizard-actions" }, [
        el("button", {
          className: "ac-button ac-subtle",
          id: "wizardBack2",
          attrs: { type: "button", "data-action": "wizard-back" },
          text: T("wizardBack"),
        }),
        el("div", { className: "ac-wizard-actions-primary" }, [
          el("button", {
            className: "ac-button",
            id: "wizardRecompileButton",
            attrs: {
              type: "button",
              "data-action": "wizard-recompile",
              disabled: editing || compileState.inFlight ? "disabled" : undefined,
            },
            text: T("wizardRecompileButton"),
          }),
          el("button", {
            className: "ac-button ac-primary",
            id: "wizardNext2",
            attrs: { type: "button", "data-action": "wizard-next" },
            text: T("wizardNext"),
          }),
        ]),
      ])
    );
    return panel;
  }

  return { renderStep2 };
}
