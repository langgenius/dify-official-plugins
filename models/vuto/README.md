# Vuto

Vuto 2 is the flagship model from [Vuto](https://vuto.ai). This plugin connects
Vuto 2 to Dify chat apps, agents, and workflows.

`vuto-2` accepts text, images, and documents, supports streaming, and calls
multiple tools in a single turn. The context window is 524,288 tokens and the
output limit is 16,384 tokens.

# Configure

Get an API key from the [Vuto console](https://vuto.ai/console/keys), then add it
under Settings, Model Provider, Vuto. The default base URL is
`https://vuto.ai/v2`; change it only if you route Vuto through your own gateway.

Requests and credential validation go to `https://vuto.ai/v2/chat/completions`.
If you paste a full endpoint such as `https://vuto.ai/v2/chat/completions`, the
plugin trims it back to the API root so the path is never doubled.

# Parameters

`temperature`, `top_p`, `max_tokens`, `response_format`, and `reasoning_effort`
are exposed. `reasoning_effort` accepts `low`, `medium`, or `high`.

# Pricing

Input is billed at 1.00 USD and output at 4.00 USD per million tokens. See the
[Vuto pricing page](https://vuto.ai/pricing) for the current rates.
