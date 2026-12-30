![bar](.assets/bar.png)

<p align="center">
  <a href="https://cloud.dify.ai">Dify Cloud</a> ·
  <a href="https://docs.dify.ai/getting-started/install-self-hosted">Self-hosting</a> ·
  <a href="https://docs.dify.ai">Documentation</a> ·
  <a href="https://udify.app/chat/22L1zSxg6yW1cWQg">Enterprise inquiry</a>
</p>
<p align="center">
    <a href="https://dify.ai" target="_blank">
        <img alt="Static Badge" src="https://img.shields.io/badge/Product-F04438"></a>
    <a href="https://dify.ai/pricing" target="_blank">
        <img alt="Static Badge" src="https://img.shields.io/badge/free-pricing?logo=free&color=%20%23155EEF&label=pricing&labelColor=%20%23528bff"></a>
    <a href="https://discord.gg/FngNHpbcY7" target="_blank">
        <img src="https://img.shields.io/discord/1082486657678311454?logo=discord&labelColor=%20%235462eb&logoColor=%20%23f5f5f5&color=%20%235462eb"
            alt="chat on Discord"></a>
    <a href="https://reddit.com/r/difyai" target="_blank">  
        <img src="https://img.shields.io/reddit/subreddit-subscribers/difyai?style=plastic&logo=reddit&label=r%2Fdifyai&labelColor=white"
            alt="join Reddit"></a>
    <a href="https://twitter.com/intent/follow?screen_name=dify_ai" target="_blank">
        <img src="https://img.shields.io/twitter/follow/dify_ai?logo=X&color=%20%23f5f5f5"
            alt="follow on X(Twitter)"></a>
    <a href="https://www.linkedin.com/company/langgenius/" target="_blank">
        <img src="https://custom-icon-badges.demolab.com/badge/LinkedIn-0A66C2?logo=linkedin-white&logoColor=fff"
            alt="follow on LinkedIn"></a>
    <a href="https://hub.docker.com/u/langgenius" target="_blank">
        <img alt="Docker Pulls" src="https://img.shields.io/docker/pulls/langgenius/dify-web?labelColor=%20%23FDB062&color=%20%23f79009"></a>
    <a href="https://github.com/langgenius/dify/graphs/commit-activity" target="_blank">
        <img alt="Commits last month" src="https://img.shields.io/github/commit-activity/m/langgenius/dify?labelColor=%20%2332b583&color=%20%2312b76a"></a>
    <a href="https://github.com/langgenius/dify/" target="_blank">
        <img alt="Issues closed" src="https://img.shields.io/github/issues-search?query=repo%3Alanggenius%2Fdify%20is%3Aclosed&label=issues%20closed&labelColor=%20%237d89b0&color=%20%235d6b98"></a>
    <a href="https://github.com/langgenius/dify/discussions/" target="_blank">
        <img alt="Discussion posts" src="https://img.shields.io/github/discussions/langgenius/dify?labelColor=%20%239b8afb&color=%20%237a5af8"></a>
</p>

### Introduction

[Dify](https://dify.ai/) is an open-source platform for developing LLM-powered AI applications, designed to help developers and businesses efficiently build, deploy, and manage AI-driven solutions. With Dify, users can easily create and test complex AI workflows, integrate a wide range of advanced models and tools, and optimize their performance in real-world applications. The platform offers an intuitive interface, supporting RAG (Retrieval-Augmented Generation) pipelines, intelligent agent capabilities, and robust model management, enabling developers to seamlessly transition from prototype to production. 

Dify's models and tools were originally stored in the [main Dify repository](https://github.com/langgenius/dify). However, starting from Dify v1.0.0 (February 2025), all models and tools have been migrated into plugins and are now stored in this repository. All plugins in this repository will be uploaded to the [Dify Marketplace](https://marketplace.dify.ai/), where they will be maintained and updated by the official Dify team. The plugins in the Marketplace are available for all Dify users to explore and use.

### Plugin Types

#### Models

Models transform AI model management in Dify. Now you can configure, update and use models as plugins across chatbots, agents, chatflows and workflows.

#### Tools

Tools add specialized capabilities to Dify apps. Enhance your agents and workflows with domain-specific features for data analysis, content translation, custom integrations and more.

#### Agent Strategies

Agent Strategies provide reasoning strategies for the new [**Agent Nodes**](https://docs.dify.ai/guides/workflow/node/agent) in Dify chatflows / workflows, supporting autonomous tool selection and execution for multi-step reasoning. Create custom reasoning strategies like Chain-of-Thoughts, Tree-of-Thoughts, Function call and ReAct to enhance the problem-solving abilities of your chatflows / workflows.

#### Extensions

Extensions facilitate external integrations through HTTP webhooks. Build custom APIs to handle complex workflows, process data, or connect with external services, making your applications more versatile and powerful.

### Reviewing regional endpoints

When a provider uses separate regional API hosts, offer an optional region selector and keep the current host as the default for existing credentials.
For a choice between domestic and international hosts, see `use_international_endpoint` in [Stepfun](models/stepfun/provider/stepfun.yaml) and [SiliconFlow](tools/siliconflow/provider/siliconflow.yaml).
Check that credential validation and runtime requests use the same region, both with the setting omitted and with each option selected.
A failed request should never send the same key to a different region.

### Update

In the future, all new official plugins developed by Dify will be updated and maintained in this repository.

### Dependency Management

Python plugins should declare dependencies in `pyproject.toml` and commit the generated `uv.lock`. After changing dependencies, run `uv lock` and commit both files. Use `uv sync --frozen` from the plugin directory to reproduce the locked environment.

Plugin validation requires a committed `uv.lock` for each Python plugin it checks. If you modify a legacy plugin that only has `requirements.txt`, migrate its dependencies to `pyproject.toml` and commit the generated `uv.lock`. See [Checking plugins locally](.github/workflows/scripts/README.md) to run the validation before submitting a pull request.

#### Export wheels for offline use

On a connected Linux host matching the target's CPU architecture, Python version and libc, run the following from the repository root with uv 0.13.9. Use a new output directory outside the plugin.

```sh
uv run --locked scripts/export_offline_wheels.py tools/json_process /tmp/json-wheels
```

Copy the directory to the offline host. It contains the plugin's locked runtime wheels and a `manifest.json` with the plugin ID and version, target environment, lockfile digest and SHA-256 of each wheel. The exporter skips the plugin itself and development dependencies. It leaves the plugin and its lockfile unchanged.

To check the export in a clean environment with Python 3.12 already installed, run

```sh
uv venv --offline --python 3.12 /tmp/json-check
uv pip install --python /tmp/json-check/bin/python --offline --no-index --no-cache --no-build /tmp/json-wheels/*.whl
uv pip check --python /tmp/json-check/bin/python
/tmp/json-check/bin/python -c 'import dify_plugin, jsonpath_ng'
```

A stale lock, missing compatible wheel or hash mismatch stops the export without publishing a partial directory. For example, running the export with `tools/wikipedia` fails because `wikipedia==1.4.0` only publishes a source distribution. The command never builds from source.

### Security disclosure

To protect your privacy, please avoid posting security issues on GitHub. Instead, send your questions to [security@dify.ai](mailto:security@dify.ai) and we will provide you with a more detailed answer.
