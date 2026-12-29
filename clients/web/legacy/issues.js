// Validate and display repository issue provenance.
const createLegacyIssues = ({ common }) => {
  const { isPlainObject } = common;

  const GITHUB_REPO_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
  const GITHUB_ISSUE_TITLE_BOUND = 300;

  function issueBoundText(value, limit) {
    if (typeof value !== "string") return "";
    const cleaned = value
      .replace(/[\u0000-\u001f\u007f]+/g, " ")
      .replace(/\s+/g, " ")
      .trim();
    if (!cleaned) return "";
    if (cleaned.length <= limit) return cleaned;
    return `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
  }

  function issueRepoSafe(repo) {
    if (typeof repo !== "string" || !repo || repo.length > 256) return false;
    if (!GITHUB_REPO_PATTERN.test(repo)) return false;
    const parts = repo.split("/");
    return parts.every((part) => part && part !== "." && part !== "..");
  }

  function normalizeIssueOrigin(raw) {
    if (!isPlainObject(raw)) return null;
    const provider =
      typeof raw.provider === "string" ? raw.provider.trim().toLowerCase() : "";
    if (provider !== "github") return null;
    const repo = typeof raw.repo === "string" ? raw.repo.trim() : "";
    const rawNumber = raw.issueNumber;
    const numberIsInt =
      typeof rawNumber === "number" &&
      Number.isInteger(rawNumber) &&
      rawNumber > 0 &&
      rawNumber <= 999999999999;
    const numberText = numberIsInt
      ? String(rawNumber)
      : issueBoundText(
          rawNumber === undefined || rawNumber === null ? "" : String(rawNumber),
          32
        );
    const repoText = issueBoundText(repo, 128);
    if (!repoText && !numberText) return null;
    const safeRepo = issueRepoSafe(repo);
    const expectedUrl =
      safeRepo && numberIsInt
        ? `https://github.com/${repo}/issues/${rawNumber}`
        : "";
    const rawUrl = typeof raw.issueUrl === "string" ? raw.issueUrl : "";
    const linkable = Boolean(expectedUrl && rawUrl === expectedUrl);
    return {
      provider: "github",
      repo: repoText || "unknown/repo",
      numberText: numberText || "?",
      issueNumber: numberIsInt ? rawNumber : null,
      issueUrl: linkable ? expectedUrl : "",
      linkable,
      title: issueBoundText(raw.title, GITHUB_ISSUE_TITLE_BOUND),
      author: issueBoundText(raw.author, 128) || "unknown",
    };
  }

  function makeIssueElement(origin, text, className, tooltip = "") {
    const element = document.createElement(origin.linkable ? "a" : "span");
    element.className = className;
    element.textContent = text;
    element.dataset.issueProvider = "github";
    element.dataset.issueRepo = origin.repo;
    element.dataset.issueNumber = origin.numberText;
    element.dataset.issueLinked = origin.linkable ? "true" : "false";
    if (origin.linkable) {
      element.href = origin.issueUrl;
      element.target = "_blank";
      element.rel = "noopener noreferrer";
      element.setAttribute("href", origin.issueUrl);
      element.setAttribute("target", "_blank");
      element.setAttribute("rel", "noopener noreferrer");
      element.setAttribute(
        "aria-label",
        `Open GitHub issue ${origin.repo}#${origin.numberText}`
      );
    } else {
      element.setAttribute(
        "aria-label",
        `GitHub issue ${origin.repo}#${origin.numberText} (link unavailable)`
      );
    }
    if (tooltip) element.setAttribute("title", tooltip);
    return element;
  }

  function issueOriginTooltip(origin) {
    const base = `GitHub issue ${origin.repo}#${origin.numberText}`;
    return origin.title ? `${base} · ${origin.title}` : base;
  }

  function issueOriginListBadge(rawOrigin) {
    const origin = normalizeIssueOrigin(rawOrigin);
    if (!origin) return null;
    const badge = makeIssueElement(
      origin,
      `GitHub #${origin.numberText}`,
      "badge policy issue-badge",
      issueOriginTooltip(origin)
    );
    // WCAG 2.5.3 label-in-name: the compact visible text "GitHub #<n>" must be
    // part of the accessible name (axe label-content-name-mismatch).
    if (badge && origin.linkable) {
      badge.setAttribute(
        "aria-label",
        `GitHub #${origin.numberText} — open GitHub issue ${origin.repo}#${origin.numberText}`
      );
    } else if (badge) {
      badge.setAttribute(
        "aria-label",
        `GitHub #${origin.numberText} (issue ${origin.repo}#${origin.numberText}; link unavailable)`
      );
    }
    return badge;
  }

  function renderIssueOriginDetail(container, rawOrigin) {
    if (!container) return;
    container.replaceChildren();
    const origin = normalizeIssueOrigin(rawOrigin);
    if (!origin) {
      container.hidden = true;
      container.className = "issue-origin";
      container.dataset.issueProvider = "";
      container.dataset.issueRepo = "";
      container.dataset.issueNumber = "";
      container.dataset.issueLinked = "";
      container.dataset.issueTitle = "";
      return;
    }
    container.hidden = false;
    container.className = "issue-origin";
    container.dataset.issueProvider = "github";
    container.dataset.issueRepo = origin.repo;
    container.dataset.issueNumber = origin.numberText;
    container.dataset.issueLinked = origin.linkable ? "true" : "false";
    container.dataset.issueTitle = origin.title;
    const link = makeIssueElement(
      origin,
      `GitHub issue ${origin.repo}#${origin.numberText}`,
      "issue-origin-link",
      issueOriginTooltip(origin)
    );
    container.appendChild(link);
    if (origin.title) {
      const title = document.createElement("span");
      title.className = "issue-origin-title";
      title.textContent = ` · ${origin.title}`;
      container.appendChild(title);
    }
  }

  function issueOriginSourceElement(task) {
    const origin = normalizeIssueOrigin(task && task.issueOrigin);
    if (!origin) return null;
    const source = document.createElement("div");
    source.className = "callout neutral issue-source";
    source.setAttribute("role", "status");
    source.dataset.issueProvider = "github";
    source.dataset.issueRepo = origin.repo;
    source.dataset.issueNumber = origin.numberText;
    source.dataset.issueLinked = origin.linkable ? "true" : "false";
    const prefix = document.createElement("span");
    prefix.textContent = "Source: ";
    source.appendChild(prefix);
    source.appendChild(
      makeIssueElement(
        origin,
        `GitHub issue ${origin.repo}#${origin.numberText}`,
        "issue-source-link",
        issueOriginTooltip(origin)
      )
    );
    if (origin.title) {
      const title = document.createElement("span");
      title.className = "issue-source-title";
      title.textContent = ` · ${origin.title}`;
      source.appendChild(title);
    }
    return source;
  }

  return {
    normalizeIssueOrigin, issueOriginListBadge, renderIssueOriginDetail,
    issueOriginSourceElement, makeIssueElement, issueOriginTooltip,
  };
};
