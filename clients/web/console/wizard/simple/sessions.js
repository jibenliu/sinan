/*
 * Simple-mode development session helpers: response normalization and picker
 * labels. `simple.js` owns the fetch call and mutable session state.
 */

export function sessionStateLabel(T, state) {
  if (state === "ACTIVE") return T("wizardSimpleDevelopmentSessionStateActive");
  if (state === "NEEDS_SYNC") return T("wizardSimpleDevelopmentSessionStateNeedsSync");
  if (state === "CLOSED") return T("wizardSimpleDevelopmentSessionStateClosed");
  return String(state || "");
}

export function sessionOptionLabel(T, session) {
  const parts = [session.sessionId, sessionStateLabel(T, session.state)];
  if (session.taskCount > 0) {
    parts.push(T("wizardSimpleDevelopmentSessionTaskCount", { count: session.taskCount }));
  }
  return parts.filter(Boolean).join(" · ");
}

export function normalizeDevelopmentSession(item) {
  if (!item || typeof item !== "object") return null;
  const sessionId = String(item.sessionId || "").trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(sessionId)) return null;
  return {
    sessionId,
    state: String(item.state || "").trim(),
    branch: String(item.branch || "").trim(),
    taskCount: Number.isFinite(Number(item.taskCount)) ? Number(item.taskCount) : 0,
    nodeId: String(item.nodeId || "").trim(),
    updatedAt: String(item.updatedAt || "").trim(),
  };
}
