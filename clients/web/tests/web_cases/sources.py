"""Read the script groups used by the browser for source-level contract tests."""

import re
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parents[2]
TEST_DIR = WEB_DIR / "tests"
I18N_DIR = WEB_DIR / "console" / "core" / "i18n"
CSS_IMPORT_RE = re.compile(r'^@import "(\./[^"]+\.css)";[ \t]*\n?', re.M)
I18N_IMPORT_RE = re.compile(
    r'^import \{ (\w+) \} from "(\./i18n/[^"]+\.js)";$', re.M
)


def classic_paths():
    html = (WEB_DIR / "index.html").read_text()
    return re.findall(r'<script src="(/[^"]+\.js)" defer></script>', html)


def classic_source():
    return "\n".join((WEB_DIR / path[1:]).read_text() for path in classic_paths())


def web_server_source():
    """Read the web server package as one source contract.

    The web server implementation lives in the ``clients/web/server/``
    package: the compatibility facade ``__init__.py``, the ``__main__``
    entrypoint and the cohesive implementation modules. Source-level contract
    tests use this composed view instead of reading individual files.
    """
    package_dir = WEB_DIR / "server"
    paths = sorted(
        path
        for path in package_dir.rglob("*.py")
        if "__pycache__" not in path.parts
    )
    return "\n".join(path.read_text() for path in paths)


def module_paths(entry):
    """Walk the console's relative imports, including shared core modules once."""
    seen = set()

    def visit(path):
        if path in seen:
            return
        seen.add(path)
        yield path
        for relative in re.findall(
            r'''(?:\bfrom\s+|^\s*import\s*)["'](\.{1,2}/[^"']+\.js)["']''',
            path.read_text(),
            re.M,
        ):
            target = (path.parent / relative).resolve()
            if not target.is_relative_to(WEB_DIR / "console"):
                raise AssertionError(f"import outside console: {relative}")
            yield from visit(target)

    yield from visit(WEB_DIR / "console" / entry)


def console_source():
    """Read the shell and its views. Core and wizard have separate contracts."""
    console = WEB_DIR / "console"
    return "\n".join(
        path.read_text()
        for path in module_paths("main.js")
        if path.relative_to(console).parts[0] not in {"core", "wizard", "wizard.js"}
    )


def simple_source():
    """Read the simple-mode wizard controller and its ``wizard/simple/`` helpers."""
    console = WEB_DIR / "console"
    return "\n".join(
        path.read_text()
        for path in module_paths("wizard/simple.js")
        if "core" not in path.relative_to(console).parts
    )


def wizard_source():
    return "\n".join(
        path.read_text()
        for path in module_paths("wizard.js")
        if "core" not in path.relative_to(WEB_DIR / "console").parts
    )


def goal_source():
    """Read the Goal wizard core module graph as one source contract.

    The pure Goal model lives in ``core/goal.js`` plus the ``core/goal/``
    modules (constants, normalize, compiler, draft, validation, request,
    scenarios); source-level contract tests use this composed view instead of
    reading only the facade.
    """
    return "\n".join(path.read_text() for path in module_paths("core/goal.js"))


def workbench_source():
    """Read the Stage 3A workbench module graph as one source contract.

    The pure workbench model lives in ``core/workbench.js`` plus the
    ``core/workbench/`` modules (model, decisions, preview, feeds, handoff,
    insight); source-level contract tests use this composed view instead of
    reading only the facade.
    """
    return "\n".join(path.read_text() for path in module_paths("core/workbench.js"))


def stage3b_source():
    """Read the Stage 3B control model module graph as one source contract.

    The pure Stage 3B model lives in ``core/stage3b.js`` plus the
    ``core/stage3b/`` modules (constants, utils, goal, controls, takeover);
    source-level contract tests use this composed view instead of reading
    only the facade.
    """
    return "\n".join(path.read_text() for path in module_paths("core/stage3b.js"))


def _dictionary_module_source(path):
    """Return one locale module's entries re-indented inside the en/zh block."""
    lines = path.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("export const "))
    end = next(i for i in range(len(lines) - 1, start, -1) if lines[i] == "};")
    entries = lines[start + 1 : end]
    indents = [len(line) - len(line.lstrip(" ")) for line in entries if line.strip()]
    dedent = min(indents) if indents else 0
    out = []
    for line in entries:
        if not line.strip():
            out.append("")
        else:
            out.append("    " + line[dedent:])
    return "\n".join(out)


def i18n_source():
    """Read the i18n facade with its locale dictionary modules expanded in place.

    The console catalogs live in ``core/i18n/{en,zh}-*.js`` feature modules and
    ``core/i18n.js`` is the public facade that composes them into ``STRINGS``.
    Source-level contract tests use this composed view instead of reading only
    the facade: spreads in the ``en:``/``zh:`` blocks are replaced by each
    module's entries in key order, so the view keeps both locale blocks (and
    the ``zh:`` boundary) plus every helper unchanged.
    """
    facade_path = WEB_DIR / "console" / "core" / "i18n.js"
    facade = facade_path.read_text()
    modules = {
        name: (facade_path.parent / relative).resolve()
        for name, relative in I18N_IMPORT_RE.findall(facade)
    }
    out = []
    for line in facade.splitlines():
        spread = re.match(r"^    \.\.\.(\w+),$", line)
        if spread and spread.group(1) in modules:
            target = modules[spread.group(1)]
            if not target.is_relative_to(I18N_DIR):
                raise AssertionError(f"i18n module outside core/i18n: {target}")
            out.append(_dictionary_module_source(target))
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def console_css_source():
    """Read ``console.css`` with its feature-module imports inlined in order."""
    entry = WEB_DIR / "console" / "console.css"

    def inline(path, stack=()):
        if path in stack:
            raise AssertionError(f"cyclic CSS import: {path}")
        text = path.read_text()

        def replace(match):
            target = (path.parent / match.group(1)).resolve()
            if not target.is_relative_to(WEB_DIR / "console"):
                raise AssertionError(
                    f"CSS import outside console: {match.group(1)}"
                )
            return inline(target, stack + (path,))

        return CSS_IMPORT_RE.sub(replace, text)

    return inline(entry)


def console_modules(*names):
    return "\n".join((WEB_DIR / "console" / name).read_text() for name in names)


def function_source(source, name):
    """Bound a named function by its own closing brace, independent of module order."""
    pattern = re.compile(
        rf"^(?P<indent>[ \t]*)(?:export )?(?:async )?function {re.escape(name)}\("
        r".*?^(?P=indent)\}$",
        re.M | re.S,
    )
    matches = list(pattern.finditer(source))
    if len(matches) != 1:
        raise AssertionError(f"expected one declaration of {name}, found {len(matches)}")
    return matches[0].group()
