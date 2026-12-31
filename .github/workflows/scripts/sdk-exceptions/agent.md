Dify plugin SDK 0.11.2 merges complete calls and keeps the original assistant content for Function Calling and ReAct.
Tested both strategies offline against Dify 1.21.1 with Graphon 0.10.0, including blocking and streaming Function Calling.
With model and tool responses mocked, `AgentMessageTransformer` preserved token usage and tool counters and produced no replay data in the node JSON output.
