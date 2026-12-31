Self Refine uses Dify plugin SDK 0.11.2 to merge complete tool calls without rebuilding assistant messages from text.
Tested blocking and streaming tool rounds offline against Dify 1.21.1 with Graphon 0.10.0.
With model and tool responses mocked, `AgentMessageTransformer` preserved token and attempt counts and produced no replay data in the node JSON output.
