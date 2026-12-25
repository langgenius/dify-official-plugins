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

Provider and model credentials are checked with `GET /models` at the configured base URL (default `https://api.modelarts-maas.com/v2`). Custom endpoints must support this request. A successful check does not guarantee access to a specific model.

## Usage
Select **Huawei Cloud MaaS** as the model provider in Dify, choose an available model, and use it in applications, agents, or workflows.

### GLM-5.3 and GLM-5.4

GLM-5.3 accepts text only. GLM-5.4 also accepts images.
Both models always use thinking, even if a saved workflow has it turned off.
Set **Reasoning effort** to `low`, `high`, or `max` to control how deeply the model reasons.
The plugin lists `high` as the default. If the request omits this parameter or leaves it empty, Huawei Cloud MaaS chooses the effort level.

## Privacy
This plugin sends the inputs required by the selected operation to the upstream service. Review the upstream service's privacy policy before use.
