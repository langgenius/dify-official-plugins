import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_ROOT))

from dify_plugin.entities.agent import AgentInvokeMessage
from dify_plugin.entities.model.llm import LLMResultChunk, LLMResultChunkDelta
from dify_plugin.entities.model.message import AssistantPromptMessage
from dify_plugin.entities.tool import ToolInvokeMessage, ToolParameter
from dify_plugin.interfaces.agent import (
    AgentModelConfig,
    AgentScratchpadUnit,
    ToolEntity,
)

from strategies.ReAct import ReActAgentStrategy


def _tool_counts(messages):
    return [
        (m.message.variable_name, m.message.variable_value)
        for m in messages
        if m.type == ToolInvokeMessage.MessageType.VARIABLE
    ]


class TestReActFileForwarding(unittest.TestCase):
    @staticmethod
    def _tool() -> ToolEntity:
        return ToolEntity.model_validate(
            {
                "identity": {
                    "author": "test",
                    "name": "getfile",
                    "label": {"en_US": "getfile"},
                    "provider": "workflow-provider",
                },
                "provider_type": "workflow",
                "runtime_parameters": {},
            }
        )

    def _handle(self, response: ToolInvokeMessage) -> tuple[str, list[ToolInvokeMessage]]:
        session = Mock()
        session.tool.invoke.return_value = iter([response])
        strategy = ReActAgentStrategy(runtime=Mock(), session=session)

        result, _, additional_messages, _ = strategy._handle_invoke_action(
            action=AgentScratchpadUnit.Action(action_name="getfile", action_input={"a": "get"}),
            tool_instances={"getfile": self._tool()},
            message_file_ids=[],
        )
        return result, additional_messages

    def test_forwards_tool_file_link(self):
        response = ToolInvokeMessage(
            type=ToolInvokeMessage.MessageType.LINK,
            message=ToolInvokeMessage.TextMessage(text="/files/tools/file-1.docx"),
            meta={"tool_file_id": "file-1", "mime_type": "application/octet-stream"},
        )

        result, additional_messages = self._handle(response)

        self.assertIn("result link: /files/tools/file-1.docx", result)
        self.assertEqual(additional_messages, [response])

    def test_does_not_forward_plain_link(self):
        response = ToolInvokeMessage(
            type=ToolInvokeMessage.MessageType.LINK,
            message=ToolInvokeMessage.TextMessage(text="https://dify.ai"),
        )

        result, additional_messages = self._handle(response)

        self.assertIn("result link: https://dify.ai", result)
        self.assertEqual(additional_messages, [])


class TestReActSilentRoundTermination(unittest.TestCase):
    """Regression tests for issue #3699: ReAct rounds must not end silently."""

    @staticmethod
    def _tool() -> ToolEntity:
        return ToolEntity.model_validate(
            {
                "identity": {
                    "author": "test",
                    "name": "getfile",
                    "label": {"en_US": "getfile"},
                    "provider": "workflow-provider",
                },
                "provider_type": "workflow",
                "runtime_parameters": {},
                "parameters": [
                    {
                        "name": "q",
                        "label": {"en_US": "q"},
                        "human_description": {"en_US": "query"},
                        "type": "string",
                        "form": "llm",
                        "required": True,
                    }
                ],
            }
        )

    @staticmethod
    def _model() -> AgentModelConfig:
        return AgentModelConfig(
            provider="test-provider",
            model="test-model",
            mode="chat",
            completion_params={},
            history_prompt_messages=[],
        )

    @staticmethod
    def _llm_chunks(*contents: str) -> list[LLMResultChunk]:
        return [
            LLMResultChunk(
                model="test-model",
                delta=LLMResultChunkDelta(
                    index=0,
                    message=AssistantPromptMessage(content=content),
                    usage=None,
                ),
            )
            for content in contents
        ]

    def _strategy(
        self, llm_rounds: list[list[LLMResultChunk]], tool_result: str = "file-content"
    ) -> ReActAgentStrategy:
        session = Mock()
        session.model.llm.invoke.side_effect = [iter(round_chunks) for round_chunks in llm_rounds]
        session.tool.invoke.return_value = iter(
            [
                ToolInvokeMessage(
                    type=ToolInvokeMessage.MessageType.TEXT,
                    message=ToolInvokeMessage.TextMessage(text=tool_result),
                )
            ]
        )
        return ReActAgentStrategy(runtime=Mock(), session=session)

    def _run(self, strategy: ReActAgentStrategy, maximum_iterations: int = 1) -> list:
        return list(
            strategy._invoke(
                {
                    "query": "give me the file",
                    "instruction": "you are a helpful agent",
                    "model": self._model(),
                    "tools": [self._tool()],
                    "maximum_iterations": maximum_iterations,
                }
            )
        )

    @staticmethod
    def _error_logs(messages: list) -> list:
        return [
            message
            for message in messages
            if message.type == AgentInvokeMessage.MessageType.LOG
            and message.message.status == ToolInvokeMessage.LogMessage.LogStatus.ERROR
        ]

    @staticmethod
    def _texts(messages: list) -> list[str]:
        return [
            message.message.text
            for message in messages
            if message.type == AgentInvokeMessage.MessageType.TEXT
        ]

    def test_tool_call_wrapper_invokes_tool(self):
        # Issue #3699: a {"tool_call": {...}} wrapper used to end the round
        # silently; it must now be parsed as a tool call.
        raw = (
            '{"tool_call": {"thought": "get.", "action": "getfile", '
            '"action_input": {"q": "x"}}}'
        )
        strategy = self._strategy(
            [self._llm_chunks(raw), self._llm_chunks("FinalAnswer: done")]
        )
        messages = self._run(strategy, maximum_iterations=2)

        strategy.session.tool.invoke.assert_called_once()
        kwargs = strategy.session.tool.invoke.call_args.kwargs
        self.assertEqual(kwargs["tool_name"], "getfile")
        self.assertEqual(kwargs["parameters"], {"q": "x"})
        # the final answer is streamed chunk by chunk
        self.assertEqual("".join(self._texts(messages)).strip(), "done")

    def test_single_text_argument_preserves_json_scalars(self):
        for value, expected in [
            ("plain text", "plain text"),
            ("123456", "123456"),
            ("12e3", "12e3"),
            ("true", "true"),
            ("null", "null"),
            ('{"q": "12e3"}', "12e3"),
        ]:
            with self.subTest(value=value):
                raw = json.dumps({"action": "getfile", "action_input": value})
                strategy = self._strategy(
                    [self._llm_chunks(raw), self._llm_chunks("FinalAnswer: done")]
                )
                messages = self._run(strategy, maximum_iterations=2)

                strategy.session.tool.invoke.assert_called_once()
                self.assertEqual(
                    strategy.session.tool.invoke.call_args.kwargs["parameters"], {"q": expected}
                )
                self.assertEqual("".join(self._texts(messages)).strip(), "done")

    def test_unnamed_number_requires_one_text_parameter(self):
        tool = self._tool()
        query = tool.parameters[0]
        number = query.model_copy(update={"type": ToolParameter.ToolParameterType.NUMBER})
        other = query.model_copy(update={"name": "other"})
        strategy = self._strategy([])
        for params in ([], [number], [query, other]):
            with self.subTest(params=params):
                tool.parameters = params
                _, _, _, error = strategy._handle_invoke_action(
                    action=AgentScratchpadUnit.Action(action_name="getfile", action_input="12e3"),
                    tool_instances={"getfile": tool},
                    message_file_ids=[],
                )
                self.assertIn("JSON object", error)
                strategy.session.tool.invoke.assert_not_called()

    def test_array_input_is_a_tool_error_and_allows_the_next_round(self):
        strategy = self._strategy(
            [
                self._llm_chunks('{"action": "getfile", "action_input": ["x"]}'),
                self._llm_chunks("FinalAnswer: done"),
            ]
        )
        messages = self._run(strategy, maximum_iterations=2)

        strategy.session.tool.invoke.assert_not_called()
        self.assertCountEqual(_tool_counts(messages), [("tool_calls", 1), ("tool_errors", 1)])
        self.assertIn("JSON object", self._error_logs(messages)[0].message.error)
        self.assertEqual("".join(self._texts(messages)).strip(), "done")

    def test_only_the_explicit_action_reaches_the_tool(self):
        # #3861: a JSON example must not truncate the thought or replace the real arguments.
        example = '{"action":"getfile","action_input":{"q":"sample"}}'
        thought = f"The next action would be {example} but I need another file."
        strategy = self._strategy(
            [
                self._llm_chunks(
                    f"Thought: {thought}\nAct",
                    'ion Input:    {"action":"getfile","action_input":{"q":"real"}}',
                ),
                self._llm_chunks("FinalAnswer: done"),
            ]
        )
        messages = self._run(strategy, maximum_iterations=2)

        strategy.session.tool.invoke.assert_called_once()
        self.assertEqual(strategy.session.tool.invoke.call_args.kwargs["parameters"], {"q": "real"})
        prompts = strategy.session.model.llm.invoke.call_args.kwargs["prompt_messages"]
        self.assertTrue(any(thought in message.content for message in prompts))
        self.assertEqual("".join(self._texts(messages)).strip(), "done")

    def test_quoted_call_after_citation_does_not_override_final_answer(self):
        strategy = self._strategy(
            [
                self._llm_chunks(
                    'Thought: see [1] {"action":"getfile","action_input":{"q":"sample"}}',
                    "\nFinalAnswer: no file needed",
                )
            ]
        )
        messages = self._run(strategy, maximum_iterations=2)

        strategy.session.tool.invoke.assert_not_called()
        self.assertEqual(self._error_logs(messages), [])
        self.assertEqual("".join(self._texts(messages)).strip(), "no file needed")

    def test_unparseable_output_surfaces_error_log(self):
        # Issue #3699 (2nd scenario): "Action_input: {...}" written as free
        # text must surface a visible error instead of ending the round
        # silently; the thought is still used as the final answer.
        raw = 'Thought: I need to search\nAction_input: {"input": "x"}'
        strategy = self._strategy([self._llm_chunks(raw)])
        messages = self._run(strategy)

        strategy.session.tool.invoke.assert_not_called()
        error_logs = self._error_logs(messages)
        self.assertEqual(len(error_logs), 1)
        self.assertEqual(error_logs[0].message.label, "Action parse failed")
        self.assertIn(
            "did not contain a valid Action", error_logs[0].message.data["error"]
        )
        self.assertEqual(
            self._texts(messages)[-1], 'I need to search\nAction_input: {"input": "x"}'
        )

    def test_direct_answer_without_prefix_still_succeeds(self):
        # A model that answers directly (no tool, no "FinalAnswer:" prefix)
        # must keep working without an error log.
        raw = "Thought: The capital of France is Paris."
        strategy = self._strategy([self._llm_chunks(raw)])
        messages = self._run(strategy)

        self.assertCountEqual(_tool_counts(messages), [("tool_calls", 0), ("tool_errors", 0)])
        strategy.session.tool.invoke.assert_not_called()
        self.assertEqual(self._error_logs(messages), [])
        self.assertEqual(self._texts(messages)[-1], "The capital of France is Paris.")




class TestReActFinalAnswerVariants(unittest.TestCase):
    """Regression tests: {"action": "FinalAnswer"} / "final_answer" JSON
    action names must end the round with the final answer instead of being
    treated as an unknown tool ("there is not a tool named ...")."""

    @staticmethod
    def _tool() -> ToolEntity:
        return ToolEntity.model_validate(
            {
                "identity": {
                    "author": "test",
                    "name": "getfile",
                    "label": {"en_US": "getfile"},
                    "provider": "workflow-provider",
                },
                "provider_type": "workflow",
                "runtime_parameters": {},
                "parameters": [
                    {
                        "name": "q",
                        "label": {"en_US": "q"},
                        "human_description": {"en_US": "query"},
                        "type": "string",
                        "form": "llm",
                        "required": True,
                    }
                ],
            }
        )

    @staticmethod
    def _model() -> AgentModelConfig:
        return AgentModelConfig(
            provider="test-provider",
            model="test-model",
            mode="chat",
            completion_params={},
            history_prompt_messages=[],
        )

    @staticmethod
    def _llm_chunks(*contents: str) -> list[LLMResultChunk]:
        return [
            LLMResultChunk(
                model="test-model",
                delta=LLMResultChunkDelta(
                    index=0,
                    message=AssistantPromptMessage(content=content),
                    usage=None,
                ),
            )
            for content in contents
        ]

    @staticmethod
    def _texts(messages: list) -> list[str]:
        return [
            message.message.text
            for message in messages
            if message.type == AgentInvokeMessage.MessageType.TEXT
        ]

    def _strategy(self, llm_rounds: list[list[LLMResultChunk]]) -> ReActAgentStrategy:
        session = Mock()
        session.model.llm.invoke.side_effect = [
            iter(round_chunks) for round_chunks in llm_rounds
        ]
        session.tool.invoke.return_value = iter(
            [
                ToolInvokeMessage(
                    type=ToolInvokeMessage.MessageType.TEXT,
                    message=ToolInvokeMessage.TextMessage(text="file-content"),
                )
            ]
        )
        return ReActAgentStrategy(runtime=Mock(), session=session)

    def _run_once(self, raw: str) -> tuple[ReActAgentStrategy, list]:
        strategy = self._strategy([self._llm_chunks(raw)])
        messages = list(
            strategy._invoke(
                {
                    "query": "answer me",
                    "instruction": "you are a helpful agent",
                    "model": self._model(),
                    "tools": [self._tool()],
                    "maximum_iterations": 1,
                }
            )
        )
        return strategy, messages

    def test_compact_spelling_ends_round(self):
        strategy, messages = self._run_once('{"action": "FinalAnswer", "action_input": "done"}')

        strategy.session.tool.invoke.assert_not_called()
        self.assertEqual("".join(self._texts(messages)).strip(), "done")

    def test_underscore_spelling_ends_round(self):
        strategy, messages = self._run_once('{"action": "final_answer", "action_input": "done"}')

        strategy.session.tool.invoke.assert_not_called()
        self.assertEqual("".join(self._texts(messages)).strip(), "done")

    def test_spaced_spelling_still_ends_round(self):
        # canonical spelling must keep working (pre-existing behavior)
        strategy, messages = self._run_once('{"action": "final answer", "action_input": "done"}')

        strategy.session.tool.invoke.assert_not_called()
        self.assertEqual("".join(self._texts(messages)).strip(), "done")


class TestReActToolErrorLogStatus(unittest.TestCase):
    """Issue #4321: failed tool calls must not be logged as success."""

    @staticmethod
    def _tool() -> ToolEntity:
        return ToolEntity.model_validate(
            {
                "identity": {
                    "author": "test",
                    "name": "slow_api",
                    "label": {"en_US": "slow_api"},
                    "provider": "test",
                },
                "provider_type": "api",
                "runtime_parameters": {},
                "parameters": [
                    {
                        "name": "q",
                        "label": {"en_US": "q"},
                        "human_description": {"en_US": "query"},
                        "type": "string",
                        "form": "llm",
                        "required": True,
                    }
                ],
            }
        )

    @staticmethod
    def _chunks(content: str) -> list[LLMResultChunk]:
        return [
            LLMResultChunk(
                model="test-model",
                delta=LLMResultChunkDelta(
                    index=0,
                    message=AssistantPromptMessage(content=content),
                    usage=None,
                ),
            )
        ]

    def _run(self, *actions: str, tool_invoke_side_effect=None) -> list:
        session = Mock()
        session.model.llm.invoke.side_effect = [
            iter(
                self._chunks(
                    'Thought: call it\nAction: {"action": "%s", "action_input": {"q": "x"}}'
                    % action
                )
            )
            for action in actions
        ] + [iter(self._chunks("FinalAnswer: done"))]
        if tool_invoke_side_effect is not None:
            session.tool.invoke.side_effect = tool_invoke_side_effect
        else:
            session.tool.invoke.return_value = iter(
                [
                    ToolInvokeMessage(
                        type=ToolInvokeMessage.MessageType.TEXT,
                        message=ToolInvokeMessage.TextMessage(text="ok"),
                    )
                ]
            )
        strategy = ReActAgentStrategy(runtime=Mock(), session=session)
        return list(
            strategy._invoke(
                {
                    "query": "call the tool",
                    "instruction": "you are a helpful agent",
                    "model": AgentModelConfig(
                        provider="test-provider",
                        model="test-model",
                        mode="chat",
                        completion_params={},
                        history_prompt_messages=[],
                    ),
                    "tools": [self._tool()],
                    "maximum_iterations": len(actions) + 1,
                }
            )
        )

    @staticmethod
    def _finished_call_log(messages: list, tool_name: str):
        logs = [
            m.message
            for m in messages
            if m.type == AgentInvokeMessage.MessageType.LOG
            and m.message.label == f"CALL {tool_name}"
            and m.message.status != ToolInvokeMessage.LogMessage.LogStatus.START
        ]
        assert len(logs) == 1, logs
        return logs[0]

    def test_counts_timeouts_across_rounds(self):
        messages = self._run(
            "slow_api", "slow_api", "slow_api", tool_invoke_side_effect=TimeoutError("timed out")
        )

        self.assertCountEqual(_tool_counts(messages), [("tool_calls", 3), ("tool_errors", 3)])

    def test_timed_out_tool_call_is_logged_as_error(self):
        messages = self._run(
            "slow_api",
            tool_invoke_side_effect=TimeoutError(
                "read tool response failed: request failed: timed out"
            ),
        )

        self.assertCountEqual(_tool_counts(messages), [("tool_calls", 1), ("tool_errors", 1)])
        log = self._finished_call_log(messages, "slow_api")
        self.assertEqual(log.status, ToolInvokeMessage.LogMessage.LogStatus.ERROR)
        self.assertIn("timed out", log.error)
        self.assertIn("tool invoke error", log.data["output"])

    def test_successful_tool_call_is_logged_as_success(self):
        messages = self._run("slow_api")

        self.assertCountEqual(_tool_counts(messages), [("tool_calls", 1), ("tool_errors", 0)])
        log = self._finished_call_log(messages, "slow_api")
        self.assertEqual(log.status, ToolInvokeMessage.LogMessage.LogStatus.SUCCESS)
        self.assertIsNone(log.error)

    def test_unknown_tool_call_is_logged_as_error(self):
        messages = self._run("missing_tool")

        self.assertCountEqual(_tool_counts(messages), [("tool_calls", 1), ("tool_errors", 1)])
        log = self._finished_call_log(messages, "missing_tool")
        self.assertEqual(log.status, ToolInvokeMessage.LogMessage.LogStatus.ERROR)
        self.assertIn("there is not a tool named missing_tool", log.error)


if __name__ == "__main__":
    unittest.main()
