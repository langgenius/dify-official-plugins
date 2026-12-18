"""Build in a clean copy. Test the source and install the archive independently."""

import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree

from .plan import IGNORE, manifest, plugin_path, test_file, validate

PYTHON = "3.12"
PYTEST = "pytest==9.1.1"


def run(*args, cwd=None, env=None, timeout=900):
    subprocess.run(args, cwd=cwd, env=env, timeout=timeout, check=True)


def quick(paths):
    def lock(path):
        run("uv", "lock", "--check", "--project", path, "--python", PYTHON, timeout=120)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lock, paths))


def start(directory, python, env):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(
        env,
        SERVERLESS_HOST="127.0.0.1",
        SERVERLESS_PORT=str(port),
        INSTALL_METHOD="serverless",
    )
    proc = subprocess.Popen([python, "-m", "main"], cwd=directory, env=env)
    try:
        end = time.monotonic() + 40
        while time.monotonic() < end and proc.poll() is None:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                conn.request("GET", "/health")
                if conn.getresponse().status == 200:
                    return
            except OSError:
                pass
            finally:
                conn.close()
            time.sleep(0.25)
        raise RuntimeError(f"Plugin health check failed (exit {proc.poll()})")
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def digest(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def install(package, expected):
    with tempfile.TemporaryDirectory() as root:
        root = Path(root)
        unpack = root / "unpack"
        with zipfile.ZipFile(package) as z:
            z.extractall(unpack)
        if manifest(unpack) != expected:
            raise ValueError("Unexpected manifest in built plugin")
        env = dict(
            os.environ,
            UV_PROJECT_ENVIRONMENT=str(root / "runtime"),
            PYTHONDONTWRITEBYTECODE="1",
        )
        run(
            "uv",
            "sync",
            "--no-dev",
            "--frozen",
            "--python",
            PYTHON,
            cwd=unpack,
            env=env,
        )
        python = root / "runtime/bin/python"
        run("uv", "pip", "check", "--python", python)
        start(unpack, python, env)


# Interactive scripts consume CLI arguments / real customer resources, not pytest fixtures.
MANUAL_SCRIPTS = {
    "models/opencode-go/test_local.py",
    "models/opencode-go/test_smoke_live.py",
    "tests/tools/plivo_verify/test_manual_full_flow.py",
}


def suites(path):
    # Always pass explicit files. Some projects configure a narrower pytest testpaths.
    for root, cwd in [(path, path), (Path("tests") / path, Path("."))]:
        files = sorted(
            f.relative_to(cwd)
            for f in root.rglob("*.py")
            if test_file(f)
            and not IGNORE.intersection(f.parts)
            and str(f) not in MANUAL_SCRIPTS
        )
        if files:
            yield cwd, files


def test(path, package, tmp, live=()):
    env = dict(
        os.environ,
        UV_PROJECT_ENVIRONMENT=str(tmp / "dev"),
        PLUGIN_FILE_PATH=str(package.resolve()),
        PYTHONDONTWRITEBYTECODE="1",
        CI="true",
        DIFY_CLI_PATH=os.getenv("DIFY_CLI_PATH", shutil.which("dify") or "dify"),
    )
    run("uv", "sync", "--all-groups", "--frozen", "--python", PYTHON, cwd=path, env=env)
    run("uv", "pip", "check", "--python", tmp / "dev/bin/python")
    totals = {"passed": 0, "skipped": 0}
    cases = [(path, live)] if live else list(suites(path))
    if not cases:
        print(f"{path}: no tests, installation and startup are still required")
    for cwd, files in cases:
        xml = tmp / "result.xml"
        run(
            "uv",
            "run",
            "--project",
            path.resolve(),
            "--frozen",
            "--with",
            PYTEST,
            "python",
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            "--tb=short",
            f"--junitxml={xml}",
            *files,
            cwd=cwd,
            env=env,
        )
        root = ElementTree.parse(xml)
        skipped = len(root.findall(".//skipped"))
        tests = root.findall(".//testcase")
        if not tests or (live and (skipped or len(tests) < len(live))):
            raise RuntimeError(f"{path}: required tests missing or skipped")
        totals["passed"] += len(tests) - skipped
        totals["skipped"] += skipped
    return totals


def package_plugin(path, tmp, output):
    source = tmp / "source"
    source.mkdir()
    shutil.copyfile(".difyignore", source / ".difyignore")
    shutil.copytree(
        path,
        source / path,
        ignore=shutil.ignore_patterns(*IGNORE, ".env", "*.pyc", "*.difypkg"),
    )
    run(
        "bash",
        Path(".github/scripts/export-legacy-requirements.sh").resolve(),
        path,
        cwd=source,
    )
    run(
        os.getenv("DIFY_CLI_PATH", "dify"),
        "plugin",
        "package",
        path,
        "--output_path",
        output,
        cwd=source,
    )
    return output


def check(path, output=None):
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        path = plugin_path(path)
        validate(path)
        quick([path])
        package = package_plugin(
            path, tmp, (output or tmp / "plugin.difypkg").resolve()
        )
        install(package, manifest(path))
        sha = digest(package)
        tests = test(path, package, tmp)
        if digest(package) != sha:
            raise ValueError("Package changed after installation")
        return {"sha256": sha, **tests}


def check_many(paths):
    failed = []
    for path in paths:
        print(f"Checking {path}", flush=True)
        try:
            result = check(path)
            print(f"{path}: {json.dumps(result)}", flush=True)
            line = f"{path} | {result['passed']} | {result['skipped']} | passed"
        except Exception as ex:  # noqa: BLE001 - isolate each plugin and fail the shard after collecting all outcomes
            print(f"FAILED {path}: {ex}", file=sys.stderr, flush=True)
            failed.append(path)
            line = f"{path} | — | — | failed"
        if "GITHUB_STEP_SUMMARY" in os.environ:
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                print("|", line, "|", file=f)
    if failed:
        raise RuntimeError(f"Failed plugins: {', '.join(failed)}")
