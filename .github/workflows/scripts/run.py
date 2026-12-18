# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "pyyaml==6.0.3",
#   "pytest==9.1.1",
#   "requests==2.34.2",
# ]
# ///
"""Single entry point for the official plugin workflows."""

import argparse
import json
import os
import sys
from pathlib import Path

from check import check_many, quick, run
from plan import git, groups, inventory, plan, validate


def summary(text):
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            print(text, file=f)


def report(result):
    paths = result["check"]
    matrix = {"include": [{"paths": part} for part in groups(paths)]}
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        print("matrix=" + json.dumps(matrix), file=f)
        print(f"count={len(paths)}", file=f)
    summary(
        f"Checked paths: {len(paths)}\n\nRelease: {', '.join(result['release']) or 'none'}"
    )


def gate():
    count = os.environ["COUNT"]
    draft = os.environ["DRAFT"]
    if (
        os.environ["PLAN"] != "success"
        or not count.isdecimal()
        or draft not in {"true", "false"}
    ):
        raise SystemExit("Missing or failed plugin plan")
    expected = "skipped" if draft == "true" or int(count) == 0 else "success"
    if os.environ["CHECKS"] != expected:
        raise SystemExit(f"Expected verification to be {expected} for {count} plugins")
    print(f"Verification {expected} for {count} planned plugins (draft={draft})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("plan", "notes", "check"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--base", help="Compare against this commit")
        if name != "notes":
            cmd.add_argument("--quick", action="store_true")
            cmd.add_argument("--all", action="store_true")
            cmd.add_argument("--github", action="store_true")
        if name == "check":
            cmd.add_argument("--changed", action="store_true")
            cmd.add_argument("paths", nargs="*")
    commands.add_parser("gate", help="Check the aggregate workflow result")
    for name in (
        "scan",
        "claim",
        "build",
        "stage",
        "verify",
        "observe",
        "guard",
        "promote",
        "block",
    ):
        commands.add_parser(name)
    args = parser.parse_args()
    if args.action == "gate":
        return gate()
    if args.action in {"build", "verify"}:
        import market

        operation = market.build if args.action == "build" else market.accept
        return operation(os.environ["PLUGIN"], os.environ["NUMBER"])
    if args.action not in {"check", "plan", "notes"}:
        import release

        return release.handle("production" if args.action == "promote" else args.action)

    if args.action == "check" and not args.changed:
        if args.github:
            paths = json.loads(os.environ["PLUGINS"])
            if not isinstance(paths, list) or not all(
                isinstance(p, str) for p in paths
            ):
                parser.error("Expected a list of plugin paths")
        else:
            paths = sorted(map(str, inventory())) if args.all else args.paths
        if not paths:
            parser.error("Specify paths, --changed or --all")
    else:
        base = args.base or git("merge-base", "origin/main", "HEAD").strip()
        result = plan(base, scaffold=args.action == "notes")
        if args.action == "notes":
            print(json.dumps(result, indent=2))
            return
        if args.all or (args.github and os.environ.get("FULL") == "true"):
            result["check"] = sorted(map(str, inventory()))
            for path in result["check"]:
                validate(Path(path))
        print(json.dumps(result, indent=2))
        paths = result["check"]
        if args.github:
            report(result)
            if any(path.startswith("triggers/") for path in paths):
                run(
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "tests/triggers/test_trigger_hardening.py",
                )
        if args.action == "plan" and not args.quick:
            return
    if args.quick:
        quick(paths)
    else:
        summary(
            "| Plugin | Passed | Skipped | Package & tests |\n| --- | ---: | ---: | --- |"
        )
        check_many(paths)


if __name__ == "__main__":
    main()
