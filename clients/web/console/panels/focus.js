// Preserve keyed focus, selection and scroll when a panel needs to be rebuilt.

import { byId } from "../core/dom.js";
import { isVisibleFocusTarget } from "../shell/dom.js";

function panelKeyedAncestor(node, container) {
  let element = node && node.nodeType === 3 ? node.parentElement : node;
  if (!element || !element.closest || !container.contains(element)) return null;
  const keyed = element.closest("[data-focus-key]");
  return keyed && container.contains(keyed) ? keyed : null;
}

function panelSelectionPoint(container, node, offset) {
  try {
    if (!node || !container.contains(node)) return null;
    const keyed = panelKeyedAncestor(node, container);
    const key = keyed && keyed.getAttribute("data-focus-key");
    if (!key || typeof document === "undefined") return null;
    const range = document.createRange();
    range.selectNodeContents(keyed);
    range.setEnd(node, offset);
    return { key, offset: range.toString().length };
  } catch {
    return null;
  }
}

function findPanelKeyed(container, key) {
  if (!key) return null;
  for (const node of container.querySelectorAll("[data-focus-key]")) {
    if (node.getAttribute("data-focus-key") === key) return node;
  }
  return null;
}

function panelTextPoint(element, offset) {
  try {
    if (!element || typeof document === "undefined") return null;
    let remaining = Math.max(0, Number(offset) || 0);
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    let last = null;
    while (walker.nextNode()) {
      const node = walker.currentNode;
      last = node;
      if (remaining <= node.data.length) return { node, offset: remaining };
      remaining -= node.data.length;
    }
    if (last) return { node: last, offset: last.data.length };
    return { node: element, offset: 0 };
  } catch {
    return null;
  }
}

function capturePanelsSnapshot(container) {
  try {
    const active = document.activeElement;
    let focus = null;
    if (active && container.contains(active)) {
      const keyed = panelKeyedAncestor(active, container);
      focus = {
        key: keyed ? keyed.getAttribute("data-focus-key") || "" : "",
        id: active.id || "",
        action:
          active.getAttribute && active.getAttribute("data-action")
            ? active.getAttribute("data-action")
            : "",
        evidenceSide: Boolean(
          active.closest && active.closest("#consoleEvidencePanel")
        ),
      };
    }
    let selection = null;
    const sel =
      typeof window !== "undefined" && window.getSelection
        ? window.getSelection()
        : null;
    if (
      sel &&
      sel.rangeCount > 0 &&
      sel.anchorNode &&
      container.contains(sel.anchorNode)
    ) {
      const anchor = panelSelectionPoint(container, sel.anchorNode, sel.anchorOffset);
      const focusPoint = panelSelectionPoint(
        container,
        sel.focusNode,
        sel.focusOffset
      );
      if (anchor && focusPoint) selection = { anchor, focus: focusPoint };
    }
    return {
      focus,
      selection,
      scrollY: typeof window !== "undefined" ? window.scrollY || 0 : 0,
    };
  } catch {
    return null;
  }
}

function restorePanelsSnapshot(container, snapshot) {
  if (!snapshot) return;
  try {
    if (snapshot.focus) {
      let target = findPanelKeyed(container, snapshot.focus.key);
      if (
        !target &&
        snapshot.focus.id &&
        /^[A-Za-z][A-Za-z0-9_-]*$/.test(snapshot.focus.id)
      ) {
        target = byId(snapshot.focus.id);
        if (target && !container.contains(target)) target = null;
      }
      if (!target && snapshot.focus.action) {
        for (const node of container.querySelectorAll(
          `[data-action="${snapshot.focus.action}"]`
        )) {
          if (isVisibleFocusTarget(node)) {
            target = node;
            break;
          }
        }
      }
      if (!target) {
        target = findPanelKeyed(
          container,
          snapshot.focus.evidenceSide ? "evidence-panel" : "sop-panel"
        );
      }
      if (!target) target = findPanelKeyed(container, "sop-panel");
      if (!target) target = findPanelKeyed(container, "evidence-panel");
      if (
        !target &&
        container.getAttribute &&
        container.getAttribute("tabindex") === "-1"
      ) {
        target = container;
      }
      if (target && isVisibleFocusTarget(target) && typeof target.focus === "function") {
        target.focus({ preventScroll: true });
      }
    }
    if (snapshot.selection) {
      const anchorEl = findPanelKeyed(container, snapshot.selection.anchor.key);
      const focusEl = findPanelKeyed(container, snapshot.selection.focus.key);
      if (anchorEl && focusEl) {
        const anchorPoint = panelTextPoint(
          anchorEl,
          snapshot.selection.anchor.offset
        );
        const focusPoint = panelTextPoint(
          focusEl,
          snapshot.selection.focus.offset
        );
        if (anchorPoint && focusPoint) {
          const range = document.createRange();
          range.setStart(anchorPoint.node, anchorPoint.offset);
          range.setEnd(focusPoint.node, focusPoint.offset);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
        }
      }
    }
    if (
      typeof snapshot.scrollY === "number" &&
      snapshot.scrollY > 0 &&
      typeof window !== "undefined"
    ) {
      window.scrollTo(0, snapshot.scrollY);
    }
  } catch {
    // Focus/selection/scroll restoration is best-effort.
  }
}

export { capturePanelsSnapshot, restorePanelsSnapshot };
