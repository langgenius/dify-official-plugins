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

## Usage
Select **Huawei Cloud MaaS** as the model provider in Dify, choose an available model, and use it in applications, agents, or workflows.

GLM-5.3 and GLM-5.4 always have thinking enabled, even if an existing workflow has it turned off. In the model parameters, set **Reasoning effort** to `low`, `high`, or `max` to control how deeply the model reasons. Leave the setting unset to use the Huawei Cloud MaaS server default.

GLM-5.4 supports image input; GLM-5.3 accepts text only.

## Privacy
This plugin sends the inputs required by the selected operation to the upstream service. Review the upstream service's privacy policy before use.
