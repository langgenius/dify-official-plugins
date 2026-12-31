Dify plugin SDK 0.11.2 provides the complete tool call contract for Azure AI Studio parallel calls with and without stream indices.
Tested 2 offline cases against Dify 1.21.1 with Graphon 0.10.0.
With the daemon transport mocked, `PluginModelRuntime` and `RequestInvokeLLM` preserved call IDs, names and raw arguments through the next model request.
