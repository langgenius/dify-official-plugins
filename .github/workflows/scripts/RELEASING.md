# Releasing official plugins

A new version enters the queue when its release note lands on main.
The note identifies the source commit, plugin directory and version.
Each plugin advances in merge order, independently of other plugins.
No note means no release.
A push to main and a scan every 30 minutes pick up pending releases.

## Cutover

1. Land the validation runner and merge gate together.
   Keep the existing publisher active during observation.
   Observe both sets of checks for **at least seven days and 20 real PRs**.
   Record PR links, selected plugins, differences in tests or skips, duration and failures.
   Resolve unexplained differences and get a clean manual all-plugin run before enforcing the gate.
   Do not merge version notes before the publishing switch.
   Both release modes read the entire first-parent history of `releases/`.
2. Exercise the release workflow on main in an isolated test repository with rehearsal endpoints.
   Use test notes there only.
   Verify the 120-minute wait, signed download, production readback against the mock, pause, resume, withdrawal and retry after a read timeout.
   Include two versions of one plugin and an independent plugin.
   Confirm a paused version holds its successor while the independent plugin advances.
3. Verify one independent approval, stale review dismissal and squash merges on main.
   Require **Plugin CI** from GitHub Actions, leave **Plugin quick checks** optional and enable one PR per merge group.
   [merge-rules.json](merge-rules.json) defines the additional check and queue rules.
   An administrator can install them once, after observation, using the following command.

   ```sh
   gh api --method POST repos/langgenius/dify-official-plugins/rulesets --input .github/workflows/scripts/merge-rules.json
   ```

   Confirm the merge group reports **Plugin CI** on its own SHA.
   If the queue is unavailable, require up-to-date branches and the same check.
4. Freeze plugin merges and drain the existing uploader.
   Check that no notes correspond to previously published releases.
   Configure the environments below and merge the cutover change, removing obsolete required checks.
   Enable live mode, scan and watch one release through production readback before reopening normal merges.
   Retire the previous workflow credentials once the switch is verified.

## Environment settings

Leave the repository variable `PLUGIN_RELEASE_MODE` unset to disable new deliveries.
Use `rehearsal` for an isolated rehearsal and `live` for production.
Set `PRODUCTION_URL` to the canonical live HTTPS origin in both modes for endpoint checks.
For rehearsal, also set `REHEARSAL_URL` to a separate mock HTTPS origin and `REHEARSAL_HOST` to that origin's hostname.
Never give a rehearsal environment a live token.
Restrict deployment environments to main.
Use the same HTTPS `STAGING_URL` in all three staging-facing environments in each mode.

| GitHub environment | Configuration |
| --- | --- |
| `plugin-<mode>-staging` | `STAGING_URL` and secret `STAGING_UPLOAD_TOKEN` |
| `plugin-<mode>-tests` | `STAGING_URL` and secret `GEMINI_API_KEY` for the selected Gemini calls |
| `plugin-<mode>-observation` | Same as tests, with a 120-minute wait timer and administrator bypass disabled |
| `plugin-<mode>-production` | Secret `PRODUCTION_UPLOAD_TOKEN` scoped to the target origin |
| `plugin-release-log` | Deployment records only, no credentials |

Allow workflow dispatch and deployment writes through the job-scoped GitHub token.
Keep the release artifact for 90 days and preserve GitHub deployment history.
The workflow uses the public Marketplace Toolkit at a pinned revision.
No organization-wide token is required.

## Following a delivery

1. Build and test from the note's commit.
   Keep the package, SHA-256, source revision, version, notes and test counts in the release artifact.
2. Upload the package to staging without forcing replacement.
   Record the signed receipt and confirm the same active version and identifier in Marketplace.
   Download by exact identifier, verify with Dify CLI, install from the lockfile and require HTTP 200 from the health endpoint.
   For Gemini, also require successful text and embedding calls.
3. Start the clock after acceptance.
   GitHub holds the next job without occupying a runner.
   After at least 120 minutes, repeat the staging checks.
   This samples staging twice, with time for maintainers to pause in between.
4. Check the active attempt, elapsed time and artifact digest again before uploading the same original package to production.
   A release is published only after its production receipt matches the active Marketplace version.
   The Marketplace signature may differ by environment.

Use **Actions → Plugin release → Run workflow** on main.
Choose `scan` to reconcile pending work.
For the following operations provide the plugin directory (e.g. `tools/dropbox`) and exact manifest version of the oldest pending release.

| Operation | Effect |
| --- | --- |
| `pause` | Supply a reason to prevent promotion. Confirm the paused record before relying on it. |
| `resume` | Recheck a paused version and restart the full observation interval. |
| `withdraw` | Supply a reason to retire a paused version. The next scan can select its successor. |
| `retry` | Retry a blocked version. An acknowledged production upload only repeats readback. |
| `deliver` | Start eligible work immediately, normally dispatched by the scanner. |

Review the run summary and the latest deployment payload for the plugin task, for example `plugin-release-v2-live-tools-dropbox`.
The scanner reads the release log across plugins.
Each worker reads only its own task history.
Reasons are visible in the deployment history, so keep them free of secrets.
Cancellation alone permits recovery on the next scan.
If an existing remote version has no matching receipt, stop and reconcile the version with Marketplace maintainers.
Never force a replacement.
An acknowledged production upload cannot be withdrawn through these controls.
Publish a corrected version to fix a live plugin.

To stop the rollout, unset the mode, pause or cancel outstanding runs and verify the last known receipts in both environments.
Changing a variable alone cannot stop an in-flight job.
Do not restore another publisher until all previous writers have stopped and pending notes have been reconciled.
