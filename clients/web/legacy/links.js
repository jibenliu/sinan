// Validate deep links and handle legacy copy buttons without changing the selection.
const createLegacyLinks = ({ common, navigation }) => {
  const { $, scenarioBoundText, log } = common;
  const { getCurrentApproval, getCurrentTask } = navigation;

  const DEEP_LINK_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;
  const DEEP_LINK_PROJECT_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/;

  function safeDeepLinkId(value, { project = false } = {}) {
    if (typeof value !== "string" || !value) return "";
    if (value.includes("..")) return "";
    const pattern = project ? DEEP_LINK_PROJECT_PATTERN : DEEP_LINK_ID_PATTERN;
    return pattern.test(value) ? value : "";
  }

  function currentLocationObject() {
    if (globalThis.location && typeof globalThis.location === "object") {
      return globalThis.location;
    }
    if (
      globalThis.window &&
      globalThis.window.location &&
      typeof globalThis.window.location === "object"
    ) {
      return globalThis.window.location;
    }
    return null;
  }

  function parseDeepLinkFromLocation() {
    const result = { taskId: "", approvalId: "", project: "", warnings: [] };
    const loc = currentLocationObject();
    if (!loc) return result;
    const search = typeof loc.search === "string" ? loc.search : "";
    if (!search || search === "?") return result;
    let params;
    try {
      params = new URLSearchParams(search.startsWith("?") ? search : `?${search}`);
    } catch {
      result.warnings.push("malformed query string ignored");
      return result;
    }
    const read = (name, options) => {
      const values = params.getAll(name);
      if (!values.length) return { value: "", warning: "" };
      if (values.length > 1) {
        return { value: "", warning: `multiple ${name} parameters ignored` };
      }
      if (values[0] === "") {
        return { value: "", warning: `empty ${name} parameter ignored` };
      }
      const safe = safeDeepLinkId(values[0], options);
      if (!safe) {
        return { value: "", warning: `invalid ${name} parameter ignored` };
      }
      return { value: safe, warning: "" };
    };
    const task = read("task", {});
    const approval = read("approval", {});
    const project = read("project", { project: true });
    result.taskId = task.value;
    result.approvalId = approval.value;
    result.project = project.value;
    result.warnings = [task.warning, approval.warning, project.warning].filter(
      Boolean
    );
    return result;
  }

  function deepLinkOriginPath() {
    const loc = currentLocationObject();
    if (!loc) return "";
    let origin = typeof loc.origin === "string" ? loc.origin : "";
    let pathname = typeof loc.pathname === "string" ? loc.pathname : "";
    if (!origin && typeof loc.href === "string") {
      try {
        const parsed = new URL(loc.href);
        origin = parsed.origin;
        pathname = parsed.pathname;
      } catch {
        return "";
      }
    }
    if (!origin) return "";
    if (!pathname) pathname = "/";
    if (!pathname.startsWith("/")) pathname = `/${pathname}`;
    return `${origin}${pathname}`;
  }

  function buildDeepLinkUrl({ taskId = "", approvalId = "" } = {}) {
    const taskSafe = taskId ? safeDeepLinkId(taskId) : "";
    const approvalSafe = approvalId ? safeDeepLinkId(approvalId) : "";
    if (taskId && !taskSafe) {
      return { error: "task id is not deep-link safe" };
    }
    if (approvalId && !approvalSafe) {
      return { error: "approval id is not deep-link safe" };
    }
    if (approvalSafe && !taskSafe) {
      return { error: "task id is required for an approval link" };
    }
    const params = new URLSearchParams();
    if (taskSafe) params.set("task", taskSafe);
    if (approvalSafe) params.set("approval", approvalSafe);
    if (!params.toString()) {
      return { error: "no task or approval id is available" };
    }
    const base = deepLinkOriginPath();
    if (!base) return { error: "current page URL is unavailable" };
    return {
      url: `${base}?${params.toString()}`,
      taskId: taskSafe,
      approvalId: approvalSafe,
    };
  }

  function setCopyStatus(statusId, kind, message) {
    const status = $(statusId);
    if (!status) return;
    status.hidden = false;
    status.className = `alert ${kind}`;
    status.textContent = message;
  }

  function clearCopyFeedback(kind) {
    const approval = kind === "approval" || kind === "all";
    const task = kind === "task" || kind === "all";
    const ids = [];
    if (approval) {
      ids.push(
        ["approvalCopyStatus", "approvalCopyFallbackField", "approvalCopyFallback"]
      );
    }
    if (task) {
      ids.push(["taskCopyStatus", "taskCopyFallbackField", "taskCopyFallback"]);
    }
    for (const [statusId, fieldId, inputId] of ids) {
      const status = $(statusId);
      if (status) {
        status.hidden = true;
        status.className = "alert success";
        status.textContent = "";
      }
      const field = $(fieldId);
      if (field) field.hidden = true;
      const input = $(inputId);
      if (input) input.value = "";
    }
  }

  function legacyCopyToClipboard(text) {
    try {
      if (
        typeof document === "undefined" ||
        typeof document.createElement !== "function" ||
        !document.body ||
        typeof document.execCommand !== "function"
      ) {
        return false;
      }
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      if (area.style) {
        area.style.position = "fixed";
        area.style.opacity = "0";
      }
      if (typeof document.body.appendChild === "function") {
        document.body.appendChild(area);
      }
      if (typeof area.select === "function") area.select();
      if (typeof area.setSelectionRange === "function") {
        area.setSelectionRange(0, text.length);
      }
      const copied = document.execCommand("copy") === true;
      if (typeof document.body.removeChild === "function") {
        document.body.removeChild(area);
      }
      return copied;
    } catch {
      return false;
    }
  }

  async function copyLinkWithFallback(
    text,
    { label, statusId, fallbackFieldId, fallbackInputId }
  ) {
    const field = $(fallbackFieldId);
    const input = $(fallbackInputId);
    if (field) field.hidden = true;
    if (input) input.value = "";
    setCopyStatus(statusId, "success", `Copying ${label}…`);
    let copied = false;
    let failure = "";
    const clipboard = globalThis.navigator?.clipboard;
    if (clipboard && typeof clipboard.writeText === "function") {
      try {
        await clipboard.writeText(text);
        copied = true;
      } catch (error) {
        failure = scenarioBoundText(
          (error && error.message) || "clipboard write failed",
          200
        );
      }
    } else {
      failure = "Clipboard API unavailable";
    }
    if (!copied) {
      copied = legacyCopyToClipboard(text);
      if (!copied && !failure) failure = "legacy copy unavailable";
    }
    if (copied) {
      setCopyStatus(statusId, "success", `Copied ${label}: ${text}`);
      log(`Copied ${label}: ${text}`);
      return true;
    }
    if (field) field.hidden = false;
    if (input) {
      input.value = text;
      try {
        if (typeof input.select === "function") input.select();
      } catch {
        // Selection is best-effort for the manual copy fallback.
      }
    }
    setCopyStatus(
      statusId,
      "warning",
      `Clipboard unavailable (${scenarioBoundText(
        failure || "copy failed",
        120
      )}). Copy the ${label} manually: ${text}`
    );
    log(
      `Copy ${label} failed; manual copy fallback shown (${
        failure || "clipboard unavailable"
      }).`
    );
    return false;
  }

  async function copyApprovalLink() {
    const approval = getCurrentApproval();
    const approvalId =
      (approval && approval.approvalId) || $("approvalId").value.trim();
    const taskId =
      (approval && approval.taskId) ||
      (getCurrentTask() && getCurrentTask().taskId) ||
      $("taskId").value.trim();
    if (!approvalId) {
      setCopyStatus(
        "approvalCopyStatus",
        "error",
        "Load an approval before copying an approval link."
      );
      log("Copy approval link failed: no approval loaded.");
      return;
    }
    const built = buildDeepLinkUrl({ taskId, approvalId });
    if (built.error) {
      setCopyStatus(
        "approvalCopyStatus",
        "error",
        `Cannot copy approval link: ${built.error}.`
      );
      log(`Copy approval link failed: ${built.error}.`);
      return;
    }
    await copyLinkWithFallback(built.url, {
      label: "approval link",
      statusId: "approvalCopyStatus",
      fallbackFieldId: "approvalCopyFallbackField",
      fallbackInputId: "approvalCopyFallback",
    });
  }

  async function copyTaskLink() {
    const taskId = (getCurrentTask() && getCurrentTask().taskId) || $("taskId").value.trim();
    if (!taskId) {
      setCopyStatus(
        "taskCopyStatus",
        "error",
        "Load or enter a task id before copying a task link."
      );
      log("Copy task link failed: no task id.");
      return;
    }
    const built = buildDeepLinkUrl({ taskId });
    if (built.error) {
      setCopyStatus(
        "taskCopyStatus",
        "error",
        `Cannot copy task link: ${built.error}.`
      );
      log(`Copy task link failed: ${built.error}.`);
      return;
    }
    await copyLinkWithFallback(built.url, {
      label: "task link",
      statusId: "taskCopyStatus",
      fallbackFieldId: "taskCopyFallbackField",
      fallbackInputId: "taskCopyFallback",
    });
  }

  return {
    clearCopyFeedback, parseDeepLinkFromLocation, safeDeepLinkId, copyApprovalLink,
    copyTaskLink, buildDeepLinkUrl, deepLinkOriginPath,
  };
};
