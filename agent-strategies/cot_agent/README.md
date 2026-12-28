# Overview
The Agent node in Dify Chatflow/Workflow lets LLMs autonomously use tools. This plugin features two official Dify Agent reasoning strategies, enabling LLMs to dynamically select and run tools during runtime for multi-step problem-solving.

The Agent node also accepts an optional **Allowed tools** list (`array[string]`). If the list has names, only those tools from the node’s tool list are sent to the model and allowed to run. Leave it unset or empty to keep the full tool list.

## Tool call results

Both strategies return two numbers when the Agent node finishes.

- `tool_calls` counts attempts across all rounds, including retries and failed calls. Calls skipped at the iteration limit are excluded.
- `tool_errors` counts attempts marked as errors in the tool log, including timeouts and unknown tool names.

Both counts are zero when the agent answers without calling a tool.
If a tool times out three times and the agent then returns an answer, the node can succeed with `tool_calls = 3` and `tool_errors = 3`.

In Dify 1.18.0 or later, use an IF/ELSE node to check whether `tool_errors > 0`.
To return the counts through the Workflow API, map them to outputs on the End node.
If the variables are missing from an existing node after an upgrade, select the same agent strategy again to refresh its outputs.

A timeout stops the agent waiting for a response.
The remote service may still complete the request.
For tools that create tickets, send messages, or perform other side effects, make retries idempotent.
For example, reuse the same idempotency key for every attempt to create a particular ticket.

## Strategies

### 1. Function Calling
Function Calling maps user commands to specific functions or tools. The LLM identifies the user's intent, decides which function to call, and extracts the required parameters. It is a straightforward mechanism for invoking external capabilities.

![](./_assets/function_calling.png)

#### Pros:
- **Precise:** Directly calls the right tool for defined tasks, avoiding complex reasoning.
- **Easy External Integration:** Integrates external APIs and tools as callable functions.
- **Structured Output:** Provides structured function call information for easy processing.

### 2. ReAct (Reason + Act)
ReAct alternates between the LLM reasoning about the situation and taking actions. The LLM analyzes the current state and goal, selects and uses a tool, and then uses the tool's output for the next thought and action. This cycle repeats until the problem is resolved.

![](./_assets/react.png)

#### Pros:
- **Leverages External Information:** Effectively uses external tools to gather information for tasks the model cannot handle alone.
- **Explainable Reasoning:** Interwoven reasoning and action steps allow some tracking of the Agent's process.
- **Wide Applicability:** Suitable for tasks requiring external knowledge or specific actions, such as Q&A, information retrieval, and task execution.