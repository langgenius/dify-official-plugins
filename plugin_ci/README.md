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
