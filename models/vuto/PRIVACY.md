# Privacy

This plugin sends the prompt, the conversation history, and any attached images
or documents to the Vuto API at `https://vuto.ai/v2` so the model can answer.

The API key is stored by Dify as a provider credential and is sent only to the
configured endpoint. The plugin keeps no local database and writes no prompt
content to disk.

Vuto's own data handling is described at https://vuto.ai/privacy.
