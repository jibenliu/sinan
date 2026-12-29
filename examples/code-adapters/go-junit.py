#!/usr/bin/python3 -I
"""Trusted adapter for a self-contained Go module with external test packages."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


GO = "/absolute/path/to/go"

# This fixture has a fixed module path and signature. Inputs only travel on stdin.
OBSERVER = """package main

import (
    "encoding/json"
    "os"

    "example.test/shop/calc"
)

func main() {
    var inputs []int
    if json.NewDecoder(os.Stdin).Decode(&inputs) != nil {
        os.Exit(2)
    }
    rows := make([]map[string]int, len(inputs))
    for i, n := range inputs {
        rows[i] = map[string]int{"id": i + 1, "actual": calc.Double(n)}
    }
    if json.NewEncoder(os.Stdout).Encode(map[string]any{"observations": rows}) != nil {
        os.Exit(2)
    }
}
"""


def observe(source, target, env):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(source, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 65536:
            raise ValueError
        request = json.loads(stream.read(65537).decode("utf-8"))
    if type(request) is not dict or request.keys() != {"examples"}:
        raise ValueError
    rows = request["examples"]
    if type(rows) is not list or not 1 <= len(rows) <= 16:
        raise ValueError
    for i, row in enumerate(rows, 1):
        if (type(row) is not dict or row.keys() != {"id", "input"}
                or type(row["id"]) is not int or row["id"] != i
                or type(row["input"]) is not int or abs(row["input"]) > 1000000):
            raise ValueError
    data = json.dumps([row["input"] for row in rows]).encode()
    with tempfile.TemporaryDirectory(dir=Path(target).parent) as directory:
        helper = Path(directory) / "observe.go"
        helper.write_text(OBSERVER, encoding="utf-8")
        with tempfile.TemporaryFile(dir=directory) as result:
            subprocess.run([GO, "run", str(helper)], cwd="shop", env=env, input=data,
                           stdout=result, stderr=subprocess.DEVNULL, check=True)
            result.seek(0)
            body = result.read(65537)
    if not 0 < len(body) <= 65536:
        raise ValueError
    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as output:
        output.write(body)


def run():
    # Do not select a toolchain from the repository or download dependencies.
    env = dict(os.environ, GOWORK="off", GOENV="off", GOPROXY="off", GOSUMDB="off",
               GOTOOLCHAIN="local", GOTELEMETRY="off", CGO_ENABLED="0")
    input_path = env.pop("SINAN_EXAMPLE_INPUT", None)
    output_path = env.pop("SINAN_EXAMPLE_OUTPUT", None)
    outcomes = {}
    packages = {}
    with subprocess.Popen(
        [GO, "test", "-json", "-count=1", "./checks/..."],
        cwd="shop", env=env, stdout=subprocess.PIPE,
    ) as process:
        for line in process.stdout:
            event = json.loads(line)
            package, action, case = event.get("Package"), event.get("Action"), event.get("Test")
            if action in {"build-fail", "fail-build"}:
                raise ValueError("build failed")
            if not package or action not in {"start", "run", "skip", "pass", "fail"}:
                continue
            key = (package, case) if case else package
            target = outcomes if case else packages
            if action in {"start", "run"}:
                if key in target:
                    raise ValueError("duplicate test")
                target[key] = "running"
            elif target.get(key) == "running":
                target[key] = action
            else:
                raise ValueError("unexpected test result")
    if not outcomes or len(outcomes) > 512 or "running" in outcomes.values():
        raise ValueError("incomplete test results")
    if set(packages) != {pkg for pkg, _ in outcomes}:
        raise ValueError("missing package results")
    for package, status in packages.items():
        failures = any(pkg == package and result == "fail" for (pkg, _), result in outcomes.items())
        if status != ("fail" if failures else "pass"):
            raise ValueError("inconsistent package status")
    failed = list(outcomes.values()).count("fail")
    if process.returncode != int(failed > 0):
        raise ValueError("unexpected exit status")
    root = ET.Element("testsuite", tests=str(len(outcomes)), failures=str(failed))
    for (package, name), result in sorted(outcomes.items()):
        row = ET.SubElement(root, "testcase", classname=package, name=name)
        if result != "pass":
            ET.SubElement(row, "failure" if result == "fail" else "skipped")
    ET.ElementTree(root).write(os.environ["SINAN_TEST_REPORT"], encoding="utf-8")
    if input_path and output_path:
        try:
            env.pop("SINAN_TEST_REPORT", None)
            observe(input_path, output_path, env)
        except (ValueError, OSError, RecursionError, subprocess.CalledProcessError):
            print("Cannot observe double for these examples.", file=sys.stderr)
    return process.returncode


if __name__ == "__main__":
    sys.exit(run())
