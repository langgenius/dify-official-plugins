# Checking plugins locally

Start at the repository root with Git and uv 0.13.9.
The single entry point is `run.py`.
uv provisions Python 3.12 and the dependencies recorded in `run.py.lock`.
CI uses Python 3.12.14 and verifies the SHA-256 of Dify CLI 0.6.18 on Linux x86-64.
Local checks can use a native CLI via `DIFY_CLI_PATH` or `dify` on PATH.
On Linux x86-64 the script can also fetch and verify the pinned CLI on demand.
Use a clean checkout without a local .env or provider credentials for offline checks.

```sh
uv run --locked .github/workflows/scripts/run.py plan
uv run --locked .github/workflows/scripts/run.py plan --quick
uv run --locked .github/workflows/scripts/run.py check --changed
uv run --locked .github/workflows/scripts/run.py check models/gemini
uv run --locked .github/workflows/scripts/run.py check --all
```

To change CI dependencies, edit the PEP 723 metadata in `run.py`, run `uv lock --script .github/workflows/scripts/run.py` and commit both files.
Keep workflow logic in the Python modules and use `uv run --locked` for every entry in Actions.
The script lock is separate from each plugin's `uv.lock`.
For projects without pytest, the test harness installs only the hashed pytest dependency set from the script lock into the temporary development environment.

The default baseline is the common ancestor of HEAD and origin/main.
Use `--base <sha>` for a specific candidate.
Local planning includes untracked files.
Each plugin uses separate runtime and development environments.
The runtime check installs the extracted package and expects HTTP 200 from its health endpoint.
Source tests run from the plugin directory and matching repository tests from the repository root.
A plugin with no suite still has to start successfully.

## During observation

Use the existing PR body release notes while the legacy uploader is active.
Keep version files out of main until the staging-first workflow takes over.
The local CLI can preview the future note requirement.

## Preparing a version after cutover

1. Bump the top-level manifest version for changes to code, models, dependencies, icons or configuration.
   Documentation and test changes may ship with a later release.
2. Run `uv run --locked .github/workflows/scripts/run.py notes` to create any missing templates.
3. Replace the comment in each `releases/<category>/<folder>/<version>.md` with the English text that users should see on Marketplace.
   Commit these files with the changes. Published notes are immutable.
4. Check the plan and run the affected suites.

When moving onto a new SDK minor line at or above 0.11, include the locked SDK version and tested Dify version (e.g. Dify 1.21.0) in `.github/workflows/scripts/sdk-exceptions/<manifest-name>.md` for review.
Do not include credentials.

## Merge gate

The PR workflow validates the simulated merge commit.
Draft pushes validate the plan and lockfiles.
When the plan includes triggers, CI also checks their shared plugin requirements.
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
