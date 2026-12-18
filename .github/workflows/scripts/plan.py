"""Compute checks and releases from a git baseline and the current checkout."""

import re
import subprocess
import tomllib
from pathlib import Path

import yaml

CATEGORIES = {
    "agent-strategies",
    "datasources",
    "extensions",
    "models",
    "tools",
    "triggers",
}
PLUGIN = re.compile(r"[a-z-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*")
IGNORE = {".venv", ".git", "__pycache__", ".pytest_cache", ".ruff_cache"}
DEFAULT_ICON = b"""<svg width="100" height="100" xmlns="http://www.w3.org/2000/svg">
<path d="M20 20 V80 M20 20 H60 Q80 20 80 40 T60 60 H20"
fill="none" stroke="black" stroke-width="5"/></svg>"""


def git(*args):
    return subprocess.check_output(["git", *args], text=True)


def version(s):
    if not isinstance(s, str) or not re.fullmatch(
        r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", s
    ):
        raise ValueError(f"Invalid version {s!r}")
    return tuple(map(int, s.split(".")))


def plugin_path(path):
    if not PLUGIN.fullmatch(path) or path.split("/")[0] not in CATEGORIES:
        raise ValueError(f"Unrecognized plugin {path!r}")
    return Path(path)


def manifest(path):
    data = yaml.safe_load((path / "manifest.yaml").read_bytes())
    if data["author"] != "langgenius" or not re.fullmatch(
        r"[a-zA-Z0-9_-]+", data["name"]
    ):
        raise ValueError(f"{path}: invalid author or name")
    version(data["version"])
    return data


def sdk(lock):
    return next(
        pkg["version"]
        for pkg in tomllib.loads(lock)["package"]
        if pkg["name"] == "dify-plugin"
    )


def validate(path):
    m = manifest(path)
    for key in ["icon", "icon_dark"]:
        if key == "icon_dark" and not m.get(key):
            continue
        root = (path / "_assets").resolve()
        file = (root / m[key]).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            raise ValueError(f"{path}: missing {key}")
        data = file.read_bytes()
        if (
            not data
            or b"DIFY_MARKETPLACE_TEMPLATE_ICON_DO_NOT_USE" in data
            or b"".join(data.split()) == b"".join(DEFAULT_ICON.split())
        ):
            raise ValueError(f"{path}: replace template {key}")
    project = tomllib.loads((path / "pyproject.toml").read_text())["project"]
    if not any(
        re.match(r"^dify[-_]plugin\b", d, re.IGNORECASE)
        for d in project["dependencies"]
    ):
        raise ValueError(f"{path}: declare dify-plugin")
    if any(
        part.startswith((".venv", "venv"))
        for f in git("ls-files", "--", str(path)).splitlines()
        for part in Path(f).parts
    ):
        raise ValueError(f"{path}: virtual environments must not be committed")
    if not (path / "uv.lock").is_file():
        raise ValueError(f"{path}: commit uv.lock")


def notes(path, v):
    return Path("releases") / path / (v + ".md")


def read_notes(file):
    text = file.read_text().strip()
    if not re.search("[a-zA-Z]", re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)):
        raise ValueError(f"Write English release notes in {file}")
    return text


def inventory():
    return {
        plugin_path(str(f.parent))
        for f in Path(".").glob("*/*/manifest.yaml")
        if not f.parts[0].startswith(".")
    }


def test_file(p):
    return p.match("test_*.py") or p.match("*_test.py")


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


def is_test(p):
    return (
        p.parts[0] == "tests"
        or p.parts[:2] == ("models", "tests")
        or (len(p.parts) == 1 and (test_file(p) or p.name == "conftest.py"))
    )


def is_doc(p):
    return p.suffix.lower() == ".md" and (
        len(p.parts) == 1
        and re.fullmatch("readme(?:_[a-z_]+)?", p.stem.lower())
        or p.parts[0] == "readme"
        and p.stem.lower().startswith("readme")
    )


def plan(base, *, scaffold=False, legacy=False):
    base = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip()
    original = git("ls-tree", "-r", "--name-only", "-z", base).split("\0")
    before = {
        Path(f).parent
        for f in original
        if f.count("/") == 2 and f.endswith("/manifest.yaml")
    }
    current = inventory()
    paths = set(
        (
            git("diff", "--no-renames", "--name-only", "-z", base, "--")
            + git("ls-files", "--others", "--exclude-standard", "-z")
        ).split("\0")
    ) - {""}
    check = set()
    required = set()
    note_paths = set()
    removed_tests = set()
    shared = False
    for name in sorted(paths):
        p = Path(name)
        top = p.parts[0]
        if top == "releases":
            if len(p.parts) != 4 or p.suffix != ".md":
                raise ValueError(f"Invalid release path: {name}")
            target = plugin_path(str(Path(*p.parts[1:3])))
            note_paths.add(p)
            check.add(target)
        elif top in CATEGORIES:
            target = Path(*p.parts[:2])
            if target not in current:
                raise ValueError(
                    f"{name}: unknown or deleted plugin. Review removal manually."
                )
            check.add(target)
            inner = p.relative_to(target)
            if not (is_test(inner) or is_doc(inner)):
                required.add(target)
        elif top == "tests" and len(p.parts) >= 3 and Path(*p.parts[1:3]) in current:
            target = Path(*p.parts[1:3])
            check.add(target)
        elif top in {"tests", ".difyignore"} or name.startswith(
            (".github/workflows/", ".github/scripts/", ".github/actions/")
        ):
            shared = True
            continue
        else:
            continue
        if test_file(p) and not p.exists() and name not in MANUAL_SCRIPTS:
            removed_tests.add(target)
    for path in removed_tests:
        if not any(suites(path)):
            raise ValueError(f"{path}: all plugin tests were removed")
    if legacy and note_paths:
        raise ValueError(
            "Use PR body release notes until the legacy publisher is retired"
        )
    if shared:
        check = current | check
    if not check <= current:
        raise ValueError(f"Unknown plugin: {check - current}")
    release = []
    ids = {}
    for path in sorted(current):
        m = manifest(path)
        if m["name"] in ids:
            raise ValueError(f"Duplicate plugin name: {path} and {ids[m['name']]}")
        ids[m["name"]] = path
        if path not in check:
            continue
        validate(path)
        # Validate transitions only for changes inside this plugin.
        if not any(s.startswith((str(path) + "/", f"releases/{path}/")) for s in paths):
            continue
        old = (
            yaml.safe_load(git("show", f"{base}:{path}/manifest.yaml"))
            if path in before
            else {}
        )
        if old and old["name"] != m["name"]:
            raise ValueError(f"{path}: identity change requires manual migration")
        if m["version"] == old.get("version"):
            if path in required:
                raise ValueError(
                    f"{path}: bump top-level version above {old['version']}"
                )
            continue
        if old and version(m["version"]) <= version(old["version"]):
            raise ValueError(f"{path}: version must increase")
        file = notes(path, m["version"])
        if scaffold and not file.exists():
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("<!-- Describe the user-facing change in English. -->\n")
        if not scaffold and not legacy:
            if (
                file not in note_paths
                or subprocess.run(
                    ["git", "cat-file", "-e", f"{base}:{file}"],
                    check=False,
                    capture_output=True,
                ).returncode
                == 0
            ):
                raise ValueError(f"Add a new {file}")
            read_notes(file)
            note_paths.remove(file)
        if not scaffold:
            locked = sdk((path / "uv.lock").read_text())
            previous = sdk(git("show", f"{base}:{path}/uv.lock")) if old else "0.10.0"
            if version(locked)[:2] != version(previous)[:2] and version(locked) >= (
                0,
                11,
                0,
            ):
                evidence = Path(".github/workflows/scripts/sdk-exceptions") / (
                    m["name"] + ".md"
                )
                if (
                    str(evidence) not in paths
                    or locked not in evidence.read_text()
                    or not re.search(r"Dify\s+\d+\.\d+\.\d+", evidence.read_text())
                ):
                    raise ValueError(
                        f"{path}: document SDK {locked} and tested Dify version in {evidence} for review"
                    )
        release.append(str(path))
    if note_paths and not scaffold:
        raise ValueError(f"Unexpected release notes: {sorted(note_paths)}")
    return {"check": sorted(map(str, check)), "release": release, "shared": shared}


def groups(paths):
    count = min(8, len(paths))
    return [paths[i::count] for i in range(count)]
