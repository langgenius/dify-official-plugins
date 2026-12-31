Dify plugin SDK 0.11.2 provides the complete tool call contract for OpenAI-compatible Responses API tool calls with interleaved argument fragments and assistant text.
Tested 2 offline cases against Dify 1.21.1 with Graphon 0.10.0.
With the daemon transport mocked, `PluginModelRuntime` and `RequestInvokeLLM` preserved call IDs, names and raw arguments through the next model request.
