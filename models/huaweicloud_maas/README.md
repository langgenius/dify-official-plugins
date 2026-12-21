# Huawei Cloud MaaS

Huawei Cloud MaaS provides access to various models (LLMs), configurable via model name, API key, and other parameters.

## Features
- Provides llm, text-embedding, rerank models in Dify.
- Includes predefined llm models such as GLM/DeepSeek/OpenPangu series.
- Includes predefined text embedding models such as bge-m3.
- Includes predefined rerank models such as bge-reranker-v2-m3.
- Supports predefined model and customizable model configuration.

## Setup
1. Install this plugin from the Dify Marketplace.
2. Get the required credentials from [Huawei Cloud MaaS](https://console.huaweicloud.com/modelarts/?locale=zh-cn&region=cn-southwest-2#/model-studio/authmanage).
3. Add the credentials in the plugin settings.
4. Save the configuration.

For the Huawei Cloud MaaS public v2 endpoint, saving the provider configuration requires an API key with permission to list models. This check does not send a chat request or verify access to individual models.

## Usage
Select **Huawei Cloud MaaS** as the model provider in Dify, choose an available model, and use it in applications, agents, or workflows.

If a saved workflow uses a preset that is no longer in the plugin, select a replacement manually. For `openpangu-2.0-flash`, `deepseek-v4.1-flash`, or `deepseek-v4-flash`, select `deepseek-v4.1-flash-1017`. For `openpangu-2.0-pro` or `glm-5.1`, select `glm-5.3`. Confirm you have access to the replacement before running the workflow.

On the public v2 endpoint, use **Thinking mode** to turn thinking on or off for openPangu-2.1-Pro, DeepSeek-V4.1-Flash-1017, GLM-5.2, and GLM-5.2-ArkTS-SPARK.

### GLM-5.3 and GLM-5.4

GLM-5.3 accepts text only. GLM-5.4 also accepts images.
Both models always use thinking, even if a saved workflow has it turned off.
Set **Reasoning effort** to `low`, `high`, or `max` to control how deeply the model reasons.
The plugin lists `high` as the default. If the request omits this parameter or leaves it empty, Huawei Cloud MaaS chooses the effort level.

## Privacy
This plugin sends the inputs required by the selected operation to the upstream service. Review the upstream service's privacy policy before use.
