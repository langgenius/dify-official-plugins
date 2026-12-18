# Checking plugins locally

Run from the repository root with Git, Python 3.12, PyYAML 6.0.3 and uv 0.13.9.
For full checks, put Dify CLI 0.6.18 on PATH as `dify` or set `DIFY_CLI_PATH` to its absolute path.
Use a clean checkout without a local .env or provider credentials for offline checks.

```sh
python -m plugin_ci plan
python -m plugin_ci plan --quick
python -m plugin_ci check --changed
python -m plugin_ci check models/gemini
python -m plugin_ci check --all
python -m unittest discover -s tests/ci
```

The default baseline is the common ancestor of HEAD and origin/main.
Use `--base <sha>` for a specific candidate.
Local planning includes untracked files.
Each plugin uses separate runtime and development environments.
The runtime check installs the extracted package and expects HTTP 200 from its health endpoint.
Source tests run from the plugin directory and matching repository tests from the repository root.
A plugin with no suite still has to start successfully.

## Preparing a version

1. Bump the top-level manifest version for changes to code, models, dependencies, icons or configuration.
   Documentation and test changes may ship with a later release.
2. Run `python -m plugin_ci notes` to create any missing templates.
3. Replace the comment in each `releases/<category>/<folder>/<version>.md` with the English text that users should see on Marketplace.
   Commit these files with the changes. Published notes are immutable.
4. Check the plan and run the affected suites.

When moving onto a new SDK minor line at or above 0.11, include the locked SDK version and tested Dify version (e.g. Dify 1.21.0) in `plugin_ci/sdk-exceptions/<manifest-name>.md` for review.
Do not include credentials.

## Merge gate

The PR workflow validates the simulated merge commit.
Draft pushes run the quick checks only.
Marking the PR ready and entering the merge queue each trigger a full run.
Use the manual workflow on main for an all-plugin regression run.

Observe Plugin CI alongside the legacy jobs for at least seven days and 20 real PRs.
Compare selected paths, tests, unexpected skips and compute time.
Fix failures before enforcing the result.
Then require the GitHub Actions check named **Plugin CI** on main, with one independent approval, dismissal of stale approvals and a squash merge queue limited to one PR per group.
Leave **Plugin quick checks** informational.
Remove any legacy required status names at cutover.
Keep both the PR and merge_group triggers enabled.
If the queue cannot run, temporarily require up-to-date branches and the same full check.
