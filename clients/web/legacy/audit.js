// Own the paged context audit and discard out-of-date responses.
const createLegacyAudit = ({ client, common, navigation }) => {
  const { api } = client;
  const { makeBadge, $, log } = common;
  const { getCurrentTask } = navigation;

  const CONTEXT_AUDIT_PAGE_SIZE = 100;
  const CONTEXT_AUDIT_MAX_PAGES = 5;
  let contextAudit = {
    taskId: null,
    records: [],
    pages: 0,
    nextCursor: "",
    hasMore: false,
    canLoadMore: false,
    loading: false,
    loadingMode: "refresh",
    error: null,
    updatedAt: null,
    generation: 0,
  };

  function resetContextAudit(taskId) {
    const previous = contextAudit;
    const sameTask = previous.taskId === taskId;
    contextAudit = {
      taskId,
      records: sameTask ? previous.records : [],
      pages: sameTask ? previous.pages : 0,
      nextCursor: sameTask ? previous.nextCursor : "",
      hasMore: sameTask ? previous.hasMore : false,
      canLoadMore: sameTask ? previous.canLoadMore : false,
      loading: true,
      loadingMode: "refresh",
      error: null,
      updatedAt: sameTask ? previous.updatedAt : null,
      generation: previous.generation + 1,
    };
  }

  async function fetchContextAuditBatch(taskId, startCursor, maxPages) {
    const items = [];
    let cursor = startCursor || "";
    let pages = 0;
    let requests = 0;
    let nextCursor = cursor;
    let hasMore = false;
    let cursorStuck = false;
    const seen = new Set();
    if (cursor) seen.add(cursor);
    while (requests < maxPages) {
      const params = new URLSearchParams();
      params.set("limit", String(CONTEXT_AUDIT_PAGE_SIZE));
      if (cursor) params.set("afterCursor", cursor);
      const requestCursor = cursor;
      const page = await api(
        `/v1/tasks/${encodeURIComponent(
          taskId
        )}/context-manifests?${params.toString()}`
      );
      requests += 1;
      const pageItems = Array.isArray(page?.items) ? page.items : [];
      const pageNextCursor =
        typeof page?.nextCursor === "string" ? page.nextCursor : "";
      const pageHasMore = Boolean(page?.hasMore);
      const nonAdvancing =
        pageHasMore && (!pageNextCursor || seen.has(pageNextCursor));
      if (nonAdvancing) {
        cursorStuck = true;
        hasMore = true;
        nextCursor = pageNextCursor;
        // First page items are real; a repeated cursor page is a duplicate.
        if (!requestCursor) {
          items.push(...pageItems);
          pages += 1;
        }
        break;
      }
      items.push(...pageItems);
      pages += 1;
      nextCursor = pageNextCursor;
      hasMore = pageHasMore;
      if (!hasMore) break;
      seen.add(nextCursor);
      cursor = nextCursor;
    }
    return { items, pages, nextCursor, hasMore, cursorStuck };
  }

  function summarizeContextManifest(record) {
    const manifest =
      record && typeof record.manifest === "object" && record.manifest
        ? record.manifest
        : {};
    const included = Array.isArray(manifest.includedEvidence)
      ? manifest.includedEvidence
      : [];
    const omitted = Array.isArray(manifest.omittedEntries)
      ? manifest.omittedEntries
      : [];
    const summarySources = Array.isArray(manifest.summarySources)
      ? manifest.summarySources
      : [];
    const countsByKind = {};
    for (const entry of included) {
      const kind =
        entry && typeof entry.kind === "string" && entry.kind
          ? entry.kind
          : "OTHER";
      countsByKind[kind] = (countsByKind[kind] || 0) + 1;
    }
    const orderedKinds = [
      "GOAL",
      "CONSTRAINT",
      "EVIDENCE",
      "HISTORY",
      "POLICY",
    ];
    const includedByKind = {};
    for (const kind of orderedKinds) {
      if (countsByKind[kind]) includedByKind[kind] = countsByKind[kind];
    }
    for (const kind of Object.keys(countsByKind).sort()) {
      if (!includedByKind[kind]) includedByKind[kind] = countsByKind[kind];
    }
    let tokenEstimate = "not reported";
    if (
      manifest.tokenEstimate &&
      typeof manifest.tokenEstimate === "object" &&
      manifest.tokenEstimate.value != null
    ) {
      const method =
        typeof manifest.tokenEstimate.method === "string"
          ? manifest.tokenEstimate.method.trim()
          : "";
      tokenEstimate = `${manifest.tokenEstimate.value} tokens${
        method ? ` (${method})` : ""
      }`;
    }
    let renderer = "—";
    if (manifest.renderer && typeof manifest.renderer === "object") {
      const name =
        typeof manifest.renderer.name === "string"
          ? manifest.renderer.name.trim()
          : "";
      const version =
        typeof manifest.renderer.version === "string"
          ? manifest.renderer.version.trim()
          : "";
      renderer = [name, version].filter(Boolean).join(" ") || "—";
    }
    return {
      manifestId: record?.manifestId || "—",
      goalVersion: record?.goalVersion || manifest.goalVersion || "?",
      runId: record?.runId || "—",
      commandId: record?.commandId || "—",
      p0Digest: record?.p0Digest || manifest.p0Digest || "—",
      manifestDigest: record?.manifestDigest || "—",
      planRef: manifest.planRef || "—",
      tokenEstimate,
      renderer,
      includedCount: included.length,
      includedByKind,
      omittedCount: omitted.length,
      summarySourcesCount: summarySources.length,
      createdAt: record?.createdAt || manifest.createdAt || "—",
    };
  }

  function contextEvidenceCountText(summary) {
    const breakdown = Object.entries(summary.includedByKind)
      .map(([kind, count]) => `${kind} ${count}`)
      .join(", ");
    return `included ${summary.includedCount}${
      breakdown ? ` (${breakdown})` : ""
    } · omitted ${summary.omittedCount} · summary sources ${
      summary.summarySourcesCount
    }`;
  }

  function contextAuditErrorText(error, taskId) {
    const status = error?.status;
    const code = error?.code || "";
    const message = error?.message || "request failed";
    if (status === 403 || code === "FORBIDDEN") {
      return `Context audit unavailable — ${message}. Q6 requires the task creator, a matching project claim, or the assigned node. In trusted deployments the web/edge allowlist must also expose GET /api/v1/tasks/${taskId}/context-manifests.`;
    }
    if (status === 404 || code === "NOT_FOUND") {
      return `Context audit unavailable — ${message}. The task may have been removed, or the web/edge allowlist or proxy does not expose GET /api/v1/tasks/${taskId}/context-manifests (dev mode proxies all /api/* routes).`;
    }
    return `Context audit failed — ${message}`;
  }

  function addAuditField(fields, label, value, { mono = false } = {}) {
    const row = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = label;
    const detail = document.createElement("dd");
    detail.textContent =
      value === undefined || value === null || value === "" ? "—" : String(value);
    if (mono) detail.className = "mono";
    row.append(term, detail);
    fields.appendChild(row);
  }

  function renderContextManifestRow(record) {
    const summary = summarizeContextManifest(record);
    const row = document.createElement("div");
    row.className = "node audit-row context-manifest-row";
    row.dataset.manifestId = summary.manifestId;
    row.dataset.goalVersion = summary.goalVersion;
    row.dataset.runId = summary.runId;
    row.dataset.commandId = summary.commandId === "—" ? "" : summary.commandId;
    row.dataset.p0Digest = summary.p0Digest;
    row.dataset.manifestDigest = summary.manifestDigest;
    row.dataset.tokenEstimate = summary.tokenEstimate;
    row.dataset.renderer = summary.renderer;
    row.dataset.includedCount = String(summary.includedCount);
    row.dataset.omittedCount = String(summary.omittedCount);
    row.dataset.summarySourcesCount = String(summary.summarySourcesCount);
    row.dataset.createdAt = summary.createdAt;
    const header = document.createElement("div");
    header.className = "row-badges";
    const title = document.createElement("strong");
    title.textContent = `${summary.manifestId} · goal v${summary.goalVersion}`;
    header.appendChild(title);
    header.appendChild(
      makeBadge(`goal v${summary.goalVersion}`, "badge goal")
    );
    header.appendChild(
      makeBadge(`included ${summary.includedCount}`, "badge muted")
    );
    if (summary.tokenEstimate !== "not reported") {
      header.appendChild(makeBadge(summary.tokenEstimate, "badge muted"));
    }
    row.appendChild(header);
    const fields = document.createElement("dl");
    fields.className = "audit-fields";
    addAuditField(fields, "Manifest id", summary.manifestId, { mono: true });
    addAuditField(fields, "Goal version", summary.goalVersion);
    addAuditField(fields, "Run", summary.runId, { mono: true });
    addAuditField(fields, "Command", summary.commandId, { mono: true });
    addAuditField(fields, "Plan ref", summary.planRef);
    addAuditField(fields, "P0 digest", summary.p0Digest, { mono: true });
    addAuditField(fields, "Manifest digest", summary.manifestDigest, {
      mono: true,
    });
    addAuditField(fields, "Token estimate", summary.tokenEstimate);
    addAuditField(fields, "Renderer", summary.renderer);
    addAuditField(fields, "Evidence", contextEvidenceCountText(summary));
    addAuditField(fields, "Recorded", summary.createdAt, { mono: true });
    row.appendChild(fields);
    return row;
  }

  function renderContextAudit() {
    const card = $("contextAuditCard");
    if (!card) return;
    const alertEl = $("contextAuditAlert");
    const metaEl = $("contextAuditMeta");
    const boundedEl = $("contextAuditBounded");
    const listEl = $("contextAuditList");
    const refreshButton = $("refreshContextAuditButton");
    const loadMoreButton = $("loadMoreContextAuditButton");
    const task = getCurrentTask();
    if (!task) {
      card.hidden = true;
      if (alertEl) alertEl.hidden = true;
      if (metaEl) {
        metaEl.hidden = true;
        metaEl.textContent = "";
      }
      if (boundedEl) boundedEl.hidden = true;
      if (listEl) listEl.replaceChildren();
      if (loadMoreButton) loadMoreButton.hidden = true;
      return;
    }
    card.hidden = false;
    const active = contextAudit.taskId === task.taskId;
    const records = active ? contextAudit.records : [];
    const loading = active && contextAudit.loading;
    const error = active ? contextAudit.error : null;
    const pages = active ? contextAudit.pages : 0;
    const hasMore = active && contextAudit.hasMore;
    const canLoadMore = active && contextAudit.canLoadMore;
    const updatedAt = active ? contextAudit.updatedAt : null;
    if (refreshButton) refreshButton.disabled = loading;
    if (alertEl) {
      if (error) {
        alertEl.hidden = false;
        alertEl.className = `alert ${records.length ? "warning" : "error"}`;
        alertEl.textContent = contextAuditErrorText(error, task.taskId);
      } else {
        alertEl.hidden = true;
        alertEl.className = "alert error";
        alertEl.textContent = "";
      }
    }
    if (metaEl) {
      if (loading && !records.length) {
        metaEl.hidden = false;
        metaEl.textContent = "Loading context-manifest audit summaries…";
      } else if (error && !records.length) {
        metaEl.hidden = true;
        metaEl.textContent = "";
      } else if (!records.length) {
        metaEl.hidden = false;
        metaEl.textContent =
          "No ContextManifest audit records for this task yet. The node uploads one manifest per model step; summaries appear here after the first step.";
      } else {
        const count = records.length;
        const updated = updatedAt
          ? ` · updated ${new Date(updatedAt).toLocaleTimeString()}`
          : "";
        const busy = loading
          ? contextAudit.loadingMode === "more"
            ? " · loading more…"
            : " · refreshing…"
          : "";
        metaEl.hidden = false;
        metaEl.textContent = `${count} manifest record${
          count === 1 ? "" : "s"
        } · newest first${updated}${busy}`;
      }
    }
    if (listEl) {
      listEl.replaceChildren();
      const summaries = records.slice().reverse();
      for (const record of summaries) {
        listEl.appendChild(renderContextManifestRow(record));
      }
    }
    if (boundedEl) {
      if (hasMore && records.length) {
        boundedEl.hidden = false;
        boundedEl.className = "callout neutral";
        boundedEl.textContent = canLoadMore
          ? `Bounded audit view: loaded ${records.length} record(s) from ${pages} oldest-first page(s) × ${CONTEXT_AUDIT_PAGE_SIZE}; more records exist beyond the fetched pages. Load more to fetch newer pages.`
          : `Bounded audit view: loaded ${records.length} record(s) from ${pages} page(s) × ${CONTEXT_AUDIT_PAGE_SIZE}; the server reports more records but did not return an advancing cursor, so Load more is unavailable. Refresh or try again.`;
      } else {
        boundedEl.hidden = true;
        boundedEl.textContent = "";
      }
    }
    if (loadMoreButton) {
      loadMoreButton.hidden = !canLoadMore;
      loadMoreButton.disabled = loading;
    }
  }

  async function loadContextAudit({
    reset = true,
    manual = false,
    task = getCurrentTask(),
  } = {}) {
    const taskId = task?.taskId || $("taskId").value.trim();
    if (!taskId || !getCurrentTask() || getCurrentTask().taskId !== taskId) return;
    if (!reset) {
      if (
        contextAudit.taskId !== taskId ||
        contextAudit.loading ||
        !contextAudit.hasMore ||
        !contextAudit.canLoadMore
      ) {
        return;
      }
      contextAudit.loading = true;
      contextAudit.loadingMode = "more";
      contextAudit.error = null;
      renderContextAudit();
    } else {
      resetContextAudit(taskId);
      renderContextAudit();
    }
    const generation = contextAudit.generation;
    const startCursor = reset ? "" : contextAudit.nextCursor;
    const existingRecords = reset ? [] : contextAudit.records;
    const existingPages = reset ? 0 : contextAudit.pages;
    try {
      const batch = await fetchContextAuditBatch(
        taskId,
        startCursor,
        CONTEXT_AUDIT_MAX_PAGES
      );
      if (generation !== contextAudit.generation) return;
      if (!getCurrentTask() || getCurrentTask().taskId !== taskId) return;
      contextAudit.records = existingRecords.concat(batch.items);
      contextAudit.pages = existingPages + batch.pages;
      contextAudit.nextCursor = batch.nextCursor;
      contextAudit.hasMore = batch.hasMore;
      contextAudit.canLoadMore =
        batch.hasMore && Boolean(batch.nextCursor) && !batch.cursorStuck;
      contextAudit.loading = false;
      contextAudit.error = null;
      contextAudit.updatedAt = new Date().toISOString();
      if (manual) {
        log(
          `Loaded ${contextAudit.records.length} context manifest record(s) for ${taskId}.`
        );
      }
      renderContextAudit();
    } catch (error) {
      if (generation !== contextAudit.generation) return;
      if (!getCurrentTask() || getCurrentTask().taskId !== taskId) return;
      contextAudit.loading = false;
      contextAudit.error = error;
      if (manual) log(`Context audit refresh failed: ${error.message}`);
      renderContextAudit();
    }
  }

  function syncContextAudit(task, silent) {
    if (!contextAudit.taskId || contextAudit.taskId !== task.taskId || !silent) {
      loadContextAudit({ reset: true, task, manual: false });
    } else {
      renderContextAudit();
    }
  }

  return { syncContextAudit, loadContextAudit };
};
