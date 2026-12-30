# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["packaging==26.4", "pyyaml==6.0.5"]
# ///
"""Export a plugin's locked runtime wheels for this Linux host."""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

import yaml
from packaging.pylock import (
    PackageWheel,
    Pylock,
    PylockSelectError,
    PylockValidationError,
)
from packaging.tags import sys_tags


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def runtime_wheels(plugin: Path):
    # Keep the runtime dependencies selected by export-legacy-requirements.sh,
    # with wheel URLs and hashes intact.
    result = subprocess.run(
        [
            "uv",
            "export",
            "--project",
            plugin,
            "--python",
            sys.executable,
            "--locked",
            "--offline",
            "--no-build",
            "--no-default-groups",
            "--no-emit-project",
            "--format",
            "pylock.toml",
        ],
        check=False,
        stdout=subprocess.PIPE,
        text=True,
    )
    if result.returncode:
        raise ValueError(f"Cannot export {plugin}. Check for a stale uv.lock.")

    lock = Pylock.from_dict(tomllib.loads(result.stdout))
    for package, wheel in lock.select():
        if not isinstance(wheel, PackageWheel) or not wheel.url:
            raise ValueError(
                f"No compatible wheel for {package.name}=={package.version}"
            )
        if "sha256" not in wheel.hashes:
            raise ValueError(f"Missing SHA-256 for {wheel.filename}")
        yield package, wheel


def download(wheel: PackageWheel, directory: Path) -> str:
    path = directory / Path(wheel.filename).name
    try:
        with urlopen(wheel.url, timeout=60) as response, path.open("xb") as f:
            shutil.copyfileobj(response, f)
    except (OSError, HTTPException) as error:
        raise ValueError(f"Cannot download {path.name}: {error}") from error
    digest = sha256(path)
    if digest != wheel.hashes["sha256"]:
        raise ValueError(f"SHA-256 mismatch for {path.name}")
    return digest


def export(plugin: Path, output: Path) -> None:
    if output.exists() or output.resolve().is_relative_to(plugin.resolve()):
        raise ValueError("Choose a new output directory outside the plugin.")
    for name in ("pyproject.toml", "uv.lock"):
        if not (plugin / name).is_file():
            raise ValueError(f"Missing {plugin / name}")
    manifest = yaml.safe_load((plugin / "manifest.yaml").read_bytes())
    runner = manifest["meta"]["runner"]
    if manifest["author"] != "langgenius" or runner["language"] != "python":
        raise ValueError("Expected an official Python plugin.")
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    if sys.platform != "linux" or arch not in manifest["meta"]["arch"]:
        raise ValueError("Run on a Linux host with a supported plugin architecture.")
    if runner["version"] != f"{sys.version_info.major}.{sys.version_info.minor}":
        raise ValueError(f"Run with Python {runner['version']} to match the plugin.")

    # Check the whole selection before downloading, including source-only packages.
    wheels = list(runtime_wheels(plugin))
    report = {
        "plugin_id": f"{manifest['author']}/{manifest['name']}",
        "version": manifest["version"],
        "target": {
            "os": sys.platform,
            "arch": arch,
            "python": platform.python_version(),
            "tag": str(next(sys_tags())),
            "libc": " ".join(platform.libc_ver()),
        },
        "uv_lock_sha256": sha256(plugin / "uv.lock"),
        "packages": [],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        directory = Path(tmp)
        for package, wheel in wheels:
            digest = download(wheel, directory)
            report["packages"].append(
                {
                    "name": package.name,
                    "version": str(package.version),
                    "filename": wheel.filename,
                    "sha256": digest,
                }
            )
        (directory / "manifest.json").write_text(json.dumps(report, indent=2) + "\n")
        directory.rename(output)
    print(f"Exported {len(wheels)} wheels to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        export(args.plugin, args.output)
    except KeyError as error:
        parser.error(f"Missing manifest field {error}")
    except (OSError, ValueError, PylockSelectError, PylockValidationError) as error:
        parser.error(str(error))
