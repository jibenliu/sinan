// Identity discovery and the coordinator HTTP client shared by both consoles.
const createEngineApi = ({ common }) => {
  const { $, logOnce } = common;

  // Stage 13A client minimum-version gate v0 headers (coordinator gate is
  // opt-in via AC_MIN_CLIENT_VERSIONS, OFF by default). The web shell version
  // matches clients/web/server/handler.py's AgentConsistencyWebClient/0.2; the web
  // proxy forwards these two headers.
  const WEB_CLIENT_KIND = "web";
  const WEB_CLIENT_VERSION = "0.2";

  const DEFAULT_WEB_IDENTITY = Object.freeze({
    mode: "dev",
    actor: null,
    identityHeader: null,
    actorEditable: true,
    authenticated: false,
    projectClaimsHeader: null,
    projects: [],
    rolesHeader: null,
    roles: [],
    rolesSource: "none",
    groupRolePrefix: null,
  });

  let webIdentity = { ...DEFAULT_WEB_IDENTITY };

  function actor() {
    if (webIdentity.mode === "trusted-header") {
      return webIdentity.actor || "";
    }
    return $("actor").value || "actor:U7";
  }

  function webRoles() {
    if (!Array.isArray(webIdentity.roles)) return [];
    return webIdentity.roles.filter(
      (role) => typeof role === "string" && role.trim()
    );
  }

  function isApproverRole(role) {
    return (
      typeof role === "string" &&
      (role === "approver" || role.endsWith(":approver"))
    );
  }

  function hasApproverRole() {
    return webIdentity.mode === "trusted-header" && webRoles().some(isApproverRole);
  }

  function rolesApproverState(roles, projects) {
    const claimed = Array.isArray(projects) ? projects : [];
    const global = roles.includes("approver");
    const projectRoles = roles.filter(
      (role) =>
        role.endsWith(":approver") &&
        role.slice(0, -":approver".length) &&
        claimed.includes(role.slice(0, -":approver".length))
    );
    if (global || projectRoles.length) {
      return {
        approver: true,
        text: `Roles: ${roles.length ? roles.join(", ") : "none"} · Approver: yes${
          global ? " (approver role)" : " (project approver role)"
        }`,
      };
    }
    const anyProjectRole = roles.some(
      (role) =>
        role.endsWith(":approver") && role.slice(0, -":approver".length)
    );
    return {
      approver: false,
      text: `Roles: ${roles.length ? roles.join(", ") : "none"} · Approver: ${
        anyProjectRole
          ? "no matching project role"
          : "no role grant (coordinator allowlist may authorize)"
      }`,
    };
  }

  function applyIdentity() {
    const display = $("identityDisplay");
    const field = $("actorField");
    const input = $("actor");
    const projectDisplay = $("projectDisplay");
    const rolesDisplay = $("identityRoles");
    if (!display || !field || !input) return;
    if (webIdentity.mode === "trusted-header") {
      input.disabled = true;
      input.value = webIdentity.actor || "";
      field.hidden = true;
      display.hidden = false;
      if (projectDisplay) {
        const projects = Array.isArray(webIdentity.projects)
          ? webIdentity.projects
          : [];
        projectDisplay.hidden = false;
        projectDisplay.className = "identity-display project-display";
        projectDisplay.textContent = projects.length
          ? `Projects: ${projects.join(", ")}`
          : "Projects: none claimed";
      }
      if (webIdentity.actor) {
        display.className = "identity-display trusted";
        display.textContent = `Signed in as ${webIdentity.actor} (trusted header ${webIdentity.identityHeader})`;
      } else {
        display.className = "identity-display warning";
        const headerLabel =
          webIdentity.identityHeader || "trusted identity header";
        display.textContent = `Not authenticated: ${headerLabel} is missing`;
      }
      if (rolesDisplay) {
        const projects = Array.isArray(webIdentity.projects)
          ? webIdentity.projects
          : [];
        const roles = webRoles();
        const state = rolesApproverState(roles, projects);
        rolesDisplay.hidden = false;
        rolesDisplay.className = `identity-display roles-display${
          state.approver ? " approver" : ""
        }`;
        rolesDisplay.textContent = state.text;
        rolesDisplay.dataset.roles = roles.join(",");
        rolesDisplay.dataset.approver = state.approver ? "true" : "false";
        rolesDisplay.setAttribute(
          "title",
          `Trusted roles header ${webIdentity.rolesHeader || "X-Authenticated-Roles"}; the coordinator enforces approver authorization (roles, project roles, or AC_APPROVER_SUBJECTS allowlist).`
        );
      }
      return;
    }
    input.disabled = false;
    if (!input.value) input.value = "actor:U7";
    field.hidden = false;
    display.hidden = true;
    display.className = "identity-display";
    display.textContent = "";
    if (projectDisplay) {
      projectDisplay.hidden = true;
      projectDisplay.className = "identity-display project-display";
      projectDisplay.textContent = "";
    }
    if (rolesDisplay) {
      rolesDisplay.hidden = true;
      rolesDisplay.className = "identity-display roles-display";
      rolesDisplay.textContent = "";
      rolesDisplay.dataset.roles = "";
      rolesDisplay.dataset.approver = "";
    }
  }

  // The web proxy decides the identity mode. In trusted-header mode the actor
  // field is locked to the subject injected by the upstream auth proxy; the
  // browser can never choose its own subject.
  async function loadIdentity() {
    try {
      const response = await fetch("/identity", {
        headers: {
          Accept: "application/json",
          "X-Client-Kind": WEB_CLIENT_KIND,
          "X-Client-Version": WEB_CLIENT_VERSION,
        },
        cache: "no-store",
      });
      const text = await response.text();
      let data = {};
      try {
        data = text ? JSON.parse(text) : {};
      } catch {
        data = {};
      }
      if (data.mode === "trusted-header") {
        const projects = Array.isArray(data.projects)
          ? data.projects.filter(
              (item) => typeof item === "string" && item.trim()
            )
          : [];
        const roles = Array.isArray(data.roles)
          ? data.roles
              .filter((item) => typeof item === "string" && item.trim())
              .slice(0, 64)
              .map((item) => item.trim().slice(0, 64))
          : [];
        if (data.code === "INVALID_PROJECT_CLAIMS") {
          logOnce(
            "identity-projects",
            "Trusted project claims were rejected by the web proxy; no projects are active."
          );
        }
        if (data.code === "INVALID_ROLES") {
          logOnce(
            "identity-roles",
            "Trusted roles were rejected; role-based approver access is inactive (the coordinator remains authoritative)."
          );
        }
        webIdentity = {
          mode: "trusted-header",
          actor:
            typeof data.actor === "string" && data.actor.trim()
              ? data.actor.trim()
              : null,
          identityHeader: data.identityHeader || "X-Authenticated-Subject",
          actorEditable: false,
          authenticated: Boolean(data.authenticated),
          projectClaimsHeader:
            typeof data.projectClaimsHeader === "string" &&
            data.projectClaimsHeader
              ? data.projectClaimsHeader
              : "X-Authenticated-Projects",
          projects,
          rolesHeader:
            typeof data.rolesHeader === "string" && data.rolesHeader
              ? data.rolesHeader
              : "X-Authenticated-Roles",
          roles,
          rolesSource:
            typeof data.rolesSource === "string" ? data.rolesSource : "none",
          groupRolePrefix:
            typeof data.groupRolePrefix === "string"
              ? data.groupRolePrefix
              : null,
        };
      } else if (data.mode === "dev") {
        webIdentity = { ...DEFAULT_WEB_IDENTITY };
      } else {
        // An auth proxy or gateway intercepted /identity (for example a 401 or
        // login redirect HTML). Do not fall back to an editable dev actor.
        webIdentity = {
          mode: "trusted-header",
          actor: null,
          identityHeader: null,
          actorEditable: false,
          authenticated: false,
          projectClaimsHeader: null,
          projects: [],
          rolesHeader: null,
          roles: [],
          rolesSource: "none",
          groupRolePrefix: null,
        };
      }
    } catch (error) {
      webIdentity = { ...DEFAULT_WEB_IDENTITY };
      logOnce(
        "identity",
        `Identity lookup failed; falling back to dev actor input: ${error.message}`
      );
    }
    applyIdentity();
    return webIdentity;
  }

  async function api(path, options = {}) {
    const method = options.method || "GET";
    const headers = {
      "X-Client-Kind": WEB_CLIENT_KIND,
      "X-Client-Version": WEB_CLIENT_VERSION,
    };
    if (webIdentity.mode !== "trusted-header" && actor()) {
      headers["X-Actor"] = actor();
    }
    if (options.idempotencyKey) headers["Idempotency-Key"] = options.idempotencyKey;
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetch("/api" + path, {
      method,
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });
    const text = await response.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { raw: text };
    }
    if (!response.ok) {
      const detail = data.message || data.raw || data.code || "request failed";
      const codeSuffix = data.code && data.code !== detail ? ` (${data.code})` : "";
      const error = new Error(`HTTP ${response.status}${codeSuffix}: ${detail}`);
      error.status = response.status;
      error.code = data.code || null;
      throw error;
    }
    return data;
  }

  function getWebIdentity() {
    return webIdentity;
  }

  return { api, actor, hasApproverRole, getWebIdentity, loadIdentity };
};
