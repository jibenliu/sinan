/*
 * Sinan (formerly AgentConsistency) offline shell service worker. Cache name and identity headers keep the legacy technical names.
 *
 * Only the static application shell is cached. API responses (/api/*) and the
 * identity endpoint (/identity) are deliberately never intercepted or cached:
 * they must always reach the server with the caller's live credentials, and
 * identity/approval data must never be replayed from a stale cache.
 *
 * Shell assets use network-first with a cache fallback so an online page
 * always picks up a new deployment, while an offline launch can still show
 * the shell and report network errors in the Activity log.
 */

const CACHE_PREFIX = "ac-web-shell-";
const CACHE_NAME = `${CACHE_PREFIX}v4`;

const SHELL_PATHS = [
  "/",
  "/index.html",
  "/app.js",
  "/engine/api.js",
  "/engine/common.js",
  "/engine/controls/actions.js",
  "/engine/controls/model.js",
  "/engine/controls/specs.js",
  "/engine/controls/view.js",
  "/engine/controls.js",
  "/engine/goal.js",
  "/engine/refresh.js",
  "/engine/revision.js",
  "/engine/selection.js",
  "/engine/steer.js",
  "/engine/submit.js",
  "/engine/takeover.js",
  "/legacy/approval.js",
  "/legacy/audit.js",
  "/legacy/compiler.js",
  "/legacy/handoff.js",
  "/legacy/issues.js",
  "/legacy/links.js",
  "/legacy/notices.js",
  "/legacy/overview.js",
  "/legacy/preview.js",
  "/legacy/scenarios.js",
  "/legacy/takeover.js",
  "/legacy/task-details.js",
  "/legacy/tasks.js",
  "/console/app/boot.js",
  "/console/app/controllers.js",
  "/console/app/events.js",
  "/console/app/history.js",
  "/console/app/project-switch.js",
  "/console/app/state.js",
  "/console/shell/chrome.js",
  "/console/shell/countdowns.js",
  "/console/shell/dom.js",
  "/console/shell/events.js",
  "/console/shell/language.js",
  "/console/shell/navigation.js",
  "/console/shell/overlays.js",
  "/console/shell/palette.js",
  "/console/shell/preferences.js",
  "/console/shell/projections.js",
  "/console/shell/projects/helpers.js",
  "/console/shell/projects/modal-view.js",
  "/console/shell/projects/modal.js",
  "/console/shell/projects.js",
  "/console/shell/refresh.js",
  "/console/shell/session.js",
  "/console/shell/shortcuts.js",
  "/console/shell/tabs.js",
  "/console/shell/tasks.js",
  "/console/shell/titles.js",
  "/console/shell/url.js",
  "/console/shell/views.js",
  "/console/shell/wizard.js",
  "/console/shell/workbench-state.js",
  "/console/shell/workbench.js",
  "/console/shell/workspace.js",
  "/console/actions/acceptance.js",
  "/console/actions/approval.js",
  "/console/actions/auto.js",
  "/console/actions/control.js",
  "/console/actions/dispatch.js",
  "/console/actions/drafts.js",
  "/console/actions/goal-draft.js",
  "/console/actions/goal.js",
  "/console/actions/hold.js",
  "/console/actions/refresh.js",
  "/console/actions/steer.js",
  "/console/actions/takeover-nodes.js",
  "/console/actions/takeover.js",
  "/console/panels/acceptance.js",
  "/console/panels/activity.js",
  "/console/panels/approval-detail.js",
  "/console/panels/approvals.js",
  "/console/panels/common.js",
  "/console/panels/control.js",
  "/console/panels/delivery.js",
  "/console/panels/evidence.js",
  "/console/panels/focus.js",
  "/console/panels/goal.js",
  "/console/panels/handoff.js",
  "/console/panels/hold.js",
  "/console/panels/overview.js",
  "/console/panels/projection.js",
  "/console/panels/sop.js",
  "/console/panels/steer.js",
  "/console/panels/takeover.js",
  "/console/review/actions.js",
  "/console/review/comments.js",
  "/console/review/context.js",
  "/console/review/diff.js",
  "/console/review/note-actions.js",
  "/console/review/notes.js",
  "/console/wizard/acceptance.js",
  "/console/wizard/acceptance-view.js",
  "/console/wizard/advanced.js",
  "/console/wizard/agent-draft.js",
  "/console/wizard/compile.js",
  "/console/wizard/contract.js",
  "/console/wizard/draft.js",
  "/console/wizard/editor.js",
  "/console/wizard/events.js",
  "/console/wizard/execution.js",
  "/console/wizard/fields.js",
  "/console/wizard/navigation.js",
  "/console/wizard/nodes.js",
  "/console/wizard/preflight.js",
  "/console/wizard/request.js",
  "/console/wizard/review.js",
  "/console/wizard/simple/acceptance.js",
  "/console/wizard/simple/delivery.js",
  "/console/wizard/simple/materials.js",
  "/console/wizard/simple/sessions.js",
  "/console/wizard/simple/view.js",
  "/console/wizard/simple.js",
  "/console/wizard/submit.js",
  "/console/wizard/text.js",
  "/styles.css",
  "/console/console.css",
  "/console/css/base.css",
  "/console/css/compact.css",
  "/console/css/components.css",
  "/console/css/controls.css",
  "/console/css/default-view.css",
  "/console/css/final.css",
  "/console/css/goal-review.css",
  "/console/css/overlays.css",
  "/console/css/pages.css",
  "/console/css/primitives.css",
  "/console/css/projects.css",
  "/console/css/responsive.css",
  "/console/css/shell.css",
  "/console/css/sop-evidence.css",
  "/console/css/wizard-review.css",
  "/console/css/wizard.css",
  "/console/css/workbench.css",
  "/console/main.js",
  "/console/core/requirement-review.js",
  "/console/core/dom.js",
  "/console/core/format.js",
  "/console/core/i18n.js",
  "/console/core/i18n/en-confirmations.js",
  "/console/core/i18n/en-overview.js",
  "/console/core/i18n/en-palette.js",
  "/console/core/i18n/en-review.js",
  "/console/core/i18n/en-shell.js",
  "/console/core/i18n/en-sop-evidence.js",
  "/console/core/i18n/en-summaries.js",
  "/console/core/i18n/en-wizard-advanced.js",
  "/console/core/i18n/en-wizard-simple.js",
  "/console/core/i18n/en-wizard.js",
  "/console/core/i18n/en-workbench-approvals.js",
  "/console/core/i18n/en-workbench-context.js",
  "/console/core/i18n/en-workbench-controls.js",
  "/console/core/i18n/zh-confirmations.js",
  "/console/core/i18n/zh-overview.js",
  "/console/core/i18n/zh-palette.js",
  "/console/core/i18n/zh-review.js",
  "/console/core/i18n/zh-shell.js",
  "/console/core/i18n/zh-sop-evidence.js",
  "/console/core/i18n/zh-summaries.js",
  "/console/core/i18n/zh-wizard-advanced.js",
  "/console/core/i18n/zh-wizard-simple.js",
  "/console/core/i18n/zh-wizard.js",
  "/console/core/i18n/zh-workbench-approvals.js",
  "/console/core/i18n/zh-workbench-context.js",
  "/console/core/i18n/zh-workbench-controls.js",
  "/console/core/prefs.js",
  "/console/core/projects.js",
  "/console/core/tasks.js",
  "/console/core/theme.js",
  "/console/core/goal.js",
  "/console/core/goal/constants.js",
  "/console/core/goal/compiler.js",
  "/console/core/goal/draft.js",
  "/console/core/goal/normalize.js",
  "/console/core/goal/request.js",
  "/console/core/goal/scenarios.js",
  "/console/core/goal/validation.js",
  "/console/core/stage3b/constants.js",
  "/console/core/stage3b/controls.js",
  "/console/core/stage3b/goal.js",
  "/console/core/stage3b/takeover.js",
  "/console/core/stage3b/utils.js",
  "/console/core/workbench/decisions.js",
  "/console/core/workbench/feeds.js",
  "/console/core/workbench/handoff.js",
  "/console/core/workbench/insight.js",
  "/console/core/workbench/model.js",
  "/console/core/workbench/preview.js",
  "/console/core/sop.js",
  "/console/core/workbench.js",
  "/console/core/stage3b.js",
  "/console/core/control.js",
  "/console/core/ui.js",
  "/console/core/review.js",
  "/console/core/defaultview.js",
  "/console/core/selectors.js",
  "/console/wizard.js",
  "/manifest.webmanifest",
  "/icons/icon.svg",
  "/icons/icon-maskable.svg",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
  "/icons/icon-maskable-512.png",
  "/icons/apple-touch-icon.png",
];

const SHELL_PATH_SET = new Set(SHELL_PATHS);

function isCacheable(response) {
  return Boolean(response && response.ok && response.type === "basic");
}

async function networkFirst(request, cacheKey) {
  const cache = await caches.open(CACHE_NAME);
  try {
    const response = await fetch(request);
    if (isCacheable(response)) {
      try {
        await cache.put(cacheKey, response.clone());
      } catch (error) {
        // Caching is best-effort; never fail the live response on quota errors.
      }
    }
    return response;
  } catch (error) {
    const cached = await cache.match(cacheKey);
    if (cached) return cached;
    throw error;
  }
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(SHELL_PATHS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter(
              (key) => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME
            )
            .map((key) => caches.delete(key))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  if (request.headers.has("range")) return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // Never intercept the API or identity endpoints, even on navigation.
  if (url.pathname === "/api" || url.pathname.startsWith("/api/")) return;
  if (url.pathname === "/identity") return;

  if (
    request.mode === "navigate" &&
    (url.pathname === "/" || url.pathname === "/index.html")
  ) {
    event.respondWith(networkFirst(request, "/index.html"));
    return;
  }

  if (!SHELL_PATH_SET.has(url.pathname)) return;
  event.respondWith(networkFirst(request, url.pathname));
});
