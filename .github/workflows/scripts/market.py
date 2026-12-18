"""Package a trusted revision, verify the staged download and promote the same input bytes."""

import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
from check import check, cli, digest, install, test
from plan import git, manifest, notes, plan, plugin_path, read_notes
from release import save, summary

ARTIFACT = Path("bundle").resolve()
PACKAGE = ARTIFACT / "plugin.difypkg"
INFO = ARTIFACT / "release.json"
LIVE = {
    "models/gemini": (
        "tests/test_llm_call.py::test_llm_invoke[gemini-flash-lite-latest]",
        "tests/test_embedding_call.py::test_embedding_invoke[gemini-embedding-2]",
    )
}


def build(plugin, number):
    path = plugin_path(plugin)
    sha = git("rev-parse", "HEAD").strip()
    if plugin not in plan(sha + "^")["release"]:
        raise ValueError("No validated release for this commit")
    m = manifest(path)
    if m["version"] != number:
        raise ValueError("Version does not match source")
    ARTIFACT.mkdir(exist_ok=True)
    result = check(plugin, PACKAGE)
    INFO.write_text(
        json.dumps(
            dict(
                result,
                plugin=plugin,
                number=number,
                name=m["name"],
                sha=sha,
                notes=read_notes(notes(path, number)),
                built_at=dt.datetime.now(dt.UTC).isoformat(),
            ),
            indent=2,
        )
    )


def lookup(base, info):
    url = f"{base}/api/v1/plugins/langgenius/{info['name']}/{info['number']}"
    response = requests.get(url, timeout=20)
    if (
        response.status_code == 404
        and response.json().get("msg") == "plugin version not found"
    ):
        return None
    response.raise_for_status()
    body = response.json()
    if body.get("code") != 0:
        raise ValueError("Marketplace version lookup failed")
    value = body["data"]["version"]
    if (value["plugin_org"], value["plugin_name"], value["version"]) != (
        "langgenius",
        info["name"],
        info["number"],
    ):
        raise ValueError("Marketplace returned a different plugin")
    return value


def confirm(base, info, checksum):
    for delay in (0, 3, 10, 20):
        time.sleep(delay)
        try:
            remote = lookup(base, info)
        except (requests.Timeout, requests.ConnectionError):
            continue
        if remote and remote.get("status") == "active":
            if not checksum or remote.get("checksum") != checksum:
                raise ValueError("Marketplace checksum differs from upload receipt")
            expected = f"langgenius/{info['name']}:{info['number']}@{checksum}"
            if remote.get("unique_identifier") != expected:
                raise ValueError("Incorrect remote package identifier")
            return remote
    raise RuntimeError("Version could not be confirmed on Marketplace")


def endpoint(production):
    base = os.environ["MARKET_URL"].rstrip("/")
    live = os.environ["LIVE_PRODUCTION_URL"].rstrip("/")
    if not base.startswith("https://") or not live.startswith("https://"):
        raise ValueError("Configure HTTPS Marketplace endpoints")
    host = urlsplit(base).hostname
    if not host or not urlsplit(live).hostname:
        raise ValueError("Missing Marketplace hostname")
    if production and os.environ["RELEASE_MODE"] == "live":
        if base != live:
            raise ValueError("Unexpected production endpoint")
    elif host == urlsplit(live).hostname or host == "marketplace.dify.ai":
        raise ValueError("Staging and rehearsals cannot target live production")
    elif production and base != "https://" + os.environ["REHEARSAL_HOST"]:
        raise ValueError("Configure a separate mock production host for rehearsal")
    return base


def verify_download(package, checksum):
    # Marketplace signs and repacks the archive. Use the daemon's plugin identity
    # algorithm for the signed download and SHA-256 for our original artifact.
    result = subprocess.run(
        [cli(), "plugin", "checksum", package],
        text=True,
        capture_output=True,
        timeout=60,
        check=True,
    )
    match = re.search(r"\bchecksum=([0-9a-f]{64})\b", result.stdout + result.stderr)
    if not match or match[1] != checksum:
        raise ValueError("Downloaded plugin does not match the signed receipt")


def upload(item, event, production):
    info = json.loads(INFO.read_text())
    for k in ("sha", "plugin", "number"):
        if info[k] != getattr(item, k):
            raise ValueError(f"Artifact mismatch: {k}")
    if (
        digest(PACKAGE) != info["sha256"]
        or event.get("sha256", info["sha256"]) != info["sha256"]
    ):
        raise ValueError("Unverified artifact")
    base = endpoint(production)
    if not os.environ["MARKET_TOKEN"]:
        raise ValueError("Missing protected environment settings")
    kind = "production" if production else "staging"
    if production and not event.get("staging"):
        raise ValueError("No staging receipt")
    checksum = event.get(kind)
    if not checksum:
        if lookup(base, info) is not None:
            raise ValueError(
                f"Unattributed existing {kind} version. Reconcile before retrying."
            )
        # Same upload primitive as Toolkit -p. Capture the signed checksum before
        # reading it back, even if propagation or the optional scan later fails.
        sys.path.insert(0, str(Path(".scripts").resolve()))
        from uploader import package_upload, scan_report

        token = os.environ["MARKET_TOKEN"]
        checksum = package_upload.upload(
            str(PACKAGE), token, base, False, info["notes"]
        )
        if not checksum or not checksum.isalnum():
            raise ValueError("Missing signed checksum. Reconcile manually.")
        event = {**event, kind: checksum, "name": info["name"]}
        save(
            item,
            event,
            f"{kind}_sent",
            sha256=info["sha256"],
            built_at=info["built_at"],
            artifact_run=os.environ.get("ARTIFACT_RUN") or os.environ["GITHUB_RUN_ID"],
        )
        report = scan_report.build(str(PACKAGE))
        if report is not None:
            scan_report.post(report, checksum, token, base)
    remote = confirm(base, info, checksum)
    if production:
        save(item, event, "published", production_id=remote["unique_identifier"])
    else:
        save(
            item,
            event,
            "staged",
            staging_id=remote["unique_identifier"],
            sha256=info["sha256"],
            built_at=info["built_at"],
            artifact_run=os.environ.get("ARTIFACT_RUN") or os.environ["GITHUB_RUN_ID"],
        )
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            print("checksum=" + checksum, file=f)


def accept(plugin, number):
    key = os.environ.pop("GEMINI_API_KEY", None)
    path = plugin_path(plugin)
    m = manifest(path)
    if m["version"] != number:
        raise ValueError("Wrong source version")
    base = endpoint(False)
    remote = confirm(
        base, {"name": m["name"], "number": number}, os.environ["CHECKSUM"]
    )
    url = (
        base
        + "/api/v1/plugins/download-url?"
        + urlencode({"unique_identifier": remote["unique_identifier"]})
    )
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        package = tmp / "staged.difypkg"
        with (
            requests.get(url, stream=True, timeout=60) as response,
            package.open("wb") as f,
        ):
            response.raise_for_status()
            for chunk in response.iter_content(65536):
                if f.tell() + len(chunk) > 100 * 1024 * 1024:
                    raise ValueError("Staged package exceeds 100 MiB")
                f.write(chunk)
        verify_download(package, remote["checksum"])
        install(package, m)
        if plugin in LIVE:
            test(path, package, tmp, live=LIVE[plugin], key=key)
        summary(f"{plugin} {number} passed staged download and runtime verification")
