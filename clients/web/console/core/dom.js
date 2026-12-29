/*
 * Tiny DOM helpers for the console. Always creates nodes and sets textContent;
 * console modules never use HTML sinks. Safe for use with minimal DOM shims.
 */

export function byId(id) {
  try {
    return typeof document !== "undefined" ? document.getElementById(id) : null;
  } catch {
    return null;
  }
}

export function el(tag, options = {}, children = []) {
  const node = document.createElement(tag);
  if (options.className) node.className = options.className;
  if (options.id) node.id = options.id;
  if (options.hidden !== undefined) node.hidden = Boolean(options.hidden);
  if (options.text !== undefined) node.textContent = String(options.text);
  if (options.value !== undefined) node.value = String(options.value);
  if (options.attrs) {
    for (const [name, value] of Object.entries(options.attrs)) {
      if (value === undefined || value === null || value === false) continue;
      node.setAttribute(name, String(value));
    }
  }
  if (options.dataset) {
    for (const [name, value] of Object.entries(options.dataset)) {
      if (value === undefined || value === null) continue;
      node.dataset[name] = String(value);
    }
  }
  if (options.on) {
    for (const [type, listener] of Object.entries(options.on)) {
      if (typeof listener === "function") node.addEventListener(type, listener);
    }
  }
  for (const child of Array.isArray(children) ? children : [children]) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child);
  }
  return node;
}

export function clear(node) {
  if (node) node.replaceChildren();
}

export function setText(node, value) {
  if (node && node.textContent !== String(value)) node.textContent = String(value);
}

export function setHidden(node, hidden) {
  if (node) node.hidden = Boolean(hidden);
}

export function setPressed(node, pressed) {
  if (node) node.setAttribute("aria-pressed", pressed ? "true" : "false");
}
