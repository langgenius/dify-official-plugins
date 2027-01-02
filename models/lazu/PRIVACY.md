# Privacy Policy

This plugin sends the configured Lazu API key and model requests to your chosen Lazu endpoint
(default: `https://api.lazu.ai/v1`, or your own self-hosted Lazu gateway URL).

Requests may include model IDs, prompts, conversation messages, tool definitions, and embedding
inputs. Model responses, usage metadata, request IDs, and errors are returned directly to Dify.

The plugin itself does not store user data, add third-party analytics, or send telemetry outside
your configured Lazu endpoint. When using the hosted service at `lazu.ai`, request handling and
upstream model routing are governed by the [Lazu Privacy Policy](https://lazu.ai/privacy). When
using a self-hosted Lazu deployment, all data remains within your own infrastructure and your
configured upstream accounts.

For privacy questions, contact `Molly@lazu.ai`.
