import argparse
import json
import os

from .check import check_many, quick
from .plan import git, groups, inventory, plan, validate


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["plan", "notes", "check"])
    parser.add_argument("paths", nargs="*")
    parser.add_argument(
        "--base",
        help="Git commit to compare to (defaults to merge base with origin/main)",
    )
    parser.add_argument("--changed", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--github", action="store_true")
    args = parser.parse_args()
    if args.action == "check" and not args.changed:
        paths = sorted(map(str, inventory())) if args.all else args.paths
        if not paths:
            parser.error("Specify paths, --changed or --all")
    else:
        base = args.base or git("merge-base", "origin/main", "HEAD").strip()
        result = plan(base, scaffold=args.action == "notes")
        if args.all:
            result["check"] = sorted(map(str, inventory()))
            for path in inventory():
                validate(path)
        print(json.dumps(result, indent=2))
        paths = result["check"]
        if args.github:
            shards = groups(paths)
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                print(
                    "matrix="
                    + json.dumps(
                        {
                            "include": [
                                {"group": i, "paths": " ".join(part)}
                                for i, part in enumerate(shards)
                            ]
                        }
                    ),
                    file=f,
                )
                print(f"count={len(paths)}", file=f)
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                print(
                    f"Checked paths: {len(paths)}\n\nRelease: {', '.join(result['release']) or 'none'}",
                    file=f,
                )
        if args.action == "notes" or args.action == "plan" and not args.quick:
            return
    if args.quick:
        quick(paths)
    else:
        if "GITHUB_STEP_SUMMARY" in os.environ:
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                print(
                    "| Plugin | Passed | Skipped | Package & tests |\n| --- | ---: | ---: | --- |",
                    file=f,
                )
        check_many(paths)


if __name__ == "__main__":
    main()
