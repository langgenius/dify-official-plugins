"""Build in a clean copy. Test the source and install the archive independently."""

import hashlib
import http.client
import json
import os
import platform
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

import requests
from plan import IGNORE, manifest, plugin_path, suites, validate

PYTHON = "3.12"
SCRIPT = Path(__file__).resolve().with_name("run.py")
CLI_URL = "https://github.com/langgenius/dify-plugin-daemon/releases/download/0.6.18/dify-plugin-linux-amd64"
CLI_SHA = "5af89a4050b7fdebfa09dd0123be872770d8c627dd42e6c50c2915229c33f498"


def cli():
    """Reuse the pinned executable for one job. Local developers may supply a native build."""
    if not os.getenv("GITHUB_ACTIONS"):
        local = os.getenv("DIFY_CLI_PATH") or shutil.which("dify")
        if local:
            return str(Path(local).resolve())
    if (sys.platform, platform.machine()) != ("linux", "x86_64"):
        raise RuntimeError("Set DIFY_CLI_PATH to a native Dify CLI 0.6.18")
    folder = Path(os.environ.get("RUNNER_TEMP", Path.home() / ".cache")) / "plugin-ci"
    folder.mkdir(exist_ok=True, parents=True)
    binary = folder / f"dify-{CLI_SHA}"
    if not binary.exists():
        with (
            requests.get(CLI_URL, stream=True, timeout=90) as response,
            tempfile.TemporaryDirectory(dir=folder) as temp,
        ):
            response.raise_for_status()
            download = Path(temp) / "dify"
            with download.open("wb") as f:
                for chunk in response.iter_content(1024 * 1024):
                    f.write(chunk)
            verify_cli(download)
            download.chmod(0o700)
            download.replace(binary)
    verify_cli(binary)
    return str(binary)


def verify_cli(path):
    if digest(path) != CLI_SHA:
        raise ValueError("Unexpected Dify CLI SHA-256")


def plugin_env(**values):
    # Keep the script interpreter, workflow output files and release credentials
    # out of plugin installs, startup and tests.
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "VIRTUAL_ENV",
            "PYTHONPATH",
            "UV_PROJECT_ENVIRONMENT",
            "GEMINI_API_KEY",
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "MARKET_TOKEN",
            "ACTIONS_RUNTIME_TOKEN",
            "GITHUB_ENV",
            "GITHUB_PATH",
            "GITHUB_OUTPUT",
            "GITHUB_STATE",
            "GITHUB_STEP_SUMMARY",
        }
    }
    env.update(values)
    return env


def run(*args, cwd=None, env=None, timeout=900):
    subprocess.run(
        args,
        cwd=cwd,
        env=env if env is not None else plugin_env(),
        timeout=timeout,
        check=True,
    )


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
        env = plugin_env(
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


def ensure_pytest(tmp, env):
    """Use the plugin's own pytest if available, otherwise install the locked test tools."""
    if (tmp / "dev/bin/pytest").is_file():
        return
    req = tmp / "pytest.txt"
    run(
        "uv",
        "export",
        "--script",
        SCRIPT,
        "--locked",
        "--prune",
        "pyyaml",
        "--prune",
        "requests",
        "--quiet",
        "--output-file",
        req,
        env=env,
    )
    run(
        "uv",
        "pip",
        "install",
        "--python",
        tmp / "dev/bin/python",
        "--require-hashes",
        "--no-deps",
        "-r",
        req,
        env=env,
    )


def test(path, package, tmp, live=(), key=None):
    env = plugin_env(
        UV_PROJECT_ENVIRONMENT=str(tmp / "dev"),
        PLUGIN_FILE_PATH=str(package.resolve()),
        PYTHONDONTWRITEBYTECODE="1",
        CI="true",
        DIFY_CLI_PATH=cli(),
    )
    run("uv", "sync", "--all-groups", "--frozen", "--python", PYTHON, cwd=path, env=env)
    run("uv", "pip", "check", "--python", tmp / "dev/bin/python")
    totals = {"passed": 0, "skipped": 0}
    cases = [(path, live)] if live else list(suites(path))
    if not cases:
        print(f"{path}: no tests, installation and startup are still required")
    else:
        ensure_pytest(tmp, env)
    if live:
        if not key:
            raise ValueError("Required live credential missing")
        env["GEMINI_API_KEY"] = key
    for cwd, files in cases:
        xml = tmp / "result.xml"
        run(
            tmp / "dev/bin/python",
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
        "uv",
        "export",
        "--project",
        path,
        "--frozen",
        "--format",
        "requirements.txt",
        "--no-hashes",
        "--no-header",
        "--no-annotate",
        "--no-emit-project",
        "--no-dev",
        "--quiet",
        "--output-file",
        path / "requirements.txt",
        cwd=source,
    )
    run(
        cli(),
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
