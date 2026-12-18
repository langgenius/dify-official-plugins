## Summary

<!--
Link related issues (e.g. Fixes #123) and/or briefly describe why this change is needed.

⚠️ This repository is for Dify **Official** Plugins only.
For community contributions, submit to https://github.com/langgenius/dify-plugins instead.
-->



## Release checklist

- [ ] For each release, bump the top-level manifest version and run `uv run --locked .github/workflows/scripts/run.py notes`.
- [ ] Commit the English Marketplace text in `releases/<category>/<folder>/<version>.md`.
- [ ] Run `uv run --locked .github/workflows/scripts/run.py check --changed` and include any integration test limitations.

README, translation and test-only changes can ship with a later release.
See [local checks](https://github.com/langgenius/dify-official-plugins/blob/main/.github/workflows/scripts/README.md).

## Change Type

- [ ] Documentation / non-plugin change
- [ ] Non-LLM plugin (tools, extensions, datasource, etc.)
- [ ] LLM plugin

## Screenshots / Videos

<!--
Drag and drop images or videos directly into this box — GitHub uploads them automatically.
Show the fix, the new feature, or before/after behavior for breaking changes.

| Before | After |
| ------ | ----- |
|        |       |
-->

| Before | After |
| ------ | ----- |
|        |       |


## LLM Plugin Checklist

<!-- Only required if "LLM plugin" is checked above. Skip otherwise.
Reference: https://github.com/langgenius/dify-official-plugins/blob/main/.assets/test-examples/llm-plugin-tests/llm_test_example.md
-->

<details>
<summary>Areas affected by this change (check all that apply)</summary>

- [ ] Message flow (system messages, user ↔ assistant turn-taking)
- [ ] Tool interaction flow (multi-round usage, Agent App and Agent Node)
- [ ] Multimodal input (images, PDFs, audio, video, etc.)
- [ ] Multimodal output (images, audio, video, etc.)
- [ ] Structured output (JSON, XML, etc.)
- [ ] Token consumption metrics
- [ ] Other LLM functionality (reasoning, grounding, prompt caching, etc.)
- [ ] New models / model parameter fixes

</details>

## Dependencies

- [ ] Commit pyproject.toml and uv.lock. Keep the current SDK minor line unless the change needs a migration.
- [ ] For a new SDK line starting at 0.11, include the tested Dify version and locked SDK version in `.github/workflows/scripts/sdk-exceptions/<manifest-name>.md`.

## Testing

<!-- At least one environment must be tested with a clean setup matching production:
Python venv aligned with `manifest.yaml`, `pyproject.toml`, and `uv.lock`.
-->

- [ ] Local deployment — Dify version: 1.7.0
- [ ] SaaS (cloud.dify.ai)
