import json
import time
from collections.abc import Generator, Mapping
from typing import Any, Optional, cast

import pydantic
from dify_plugin.entities.agent import AgentInvokeMessage
from dify_plugin.entities.model.llm import LLMModelConfig, LLMUsage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    SystemPromptMessage,
    UserPromptMessage,
)
from dify_plugin.entities.tool import (
    ToolInvokeMessage,
    ToolParameter,
    ToolProviderType,
)

from dify_plugin.interfaces.agent import (
    AgentModelConfig,
    AgentScratchpadUnit,
    AgentStrategy,
    ToolEntity,
)
from output_parser.cot_output_parser import (
    CotAgentOutputParser,
    ReactChunk,
    ReactState,
    is_final_action,
)
from prompt.template import REACT_PROMPT_TEMPLATES
from pydantic import BaseModel, Field, field_validator

from strategies.tool_allowlist import coerce_allowed_tools, filter_allowed_tools
from strategies.tool_response import should_forward_file_message

class LogMetadata:
    """Metadata keys for logging"""
    STARTED_AT = "started_at"
    PROVIDER = "provider"
    FINISHED_AT = "finished_at"
    ELAPSED_TIME = "elapsed_time"
    TOTAL_PRICE = "total_price"
    CURRENCY = "currency"
    TOTAL_TOKENS = "total_tokens"

ignore_observation_providers = ["wenxin"]


class ContextItem(BaseModel):
    content: str
    title: str
    metadata: dict[str, Any]


class ReActParams(BaseModel):
    query: str
    instruction: str
    model: AgentModelConfig
    tools: list[ToolEntity] | None
    allowed_tools: list[str] | None = None
    maximum_iterations: int = 3
    context: list[ContextItem] | None = None

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def normalize_allowed_tools(cls, value: Any) -> list[str] | None:
        return coerce_allowed_tools(value)


class AgentPromptEntity(BaseModel):
    """
    Agent Prompt Entity.
    """

    first_prompt: str
    next_iteration: str


class ReActAgentStrategy(AgentStrategy):
    query: str = ""
    instruction: str = ""
    history_prompt_messages: list[PromptMessage] = Field(default_factory=list)
    prompt_messages_tools: list[ToolEntity] = Field(default_factory=list)

    @property
    def _user_prompt_message(self) -> UserPromptMessage:
        return UserPromptMessage(content=self.query)

    @property
    def _system_prompt_message(self) -> SystemPromptMessage:
        prompt_entity = AgentPromptEntity(
            first_prompt=REACT_PROMPT_TEMPLATES["english"]["chat"]["prompt"],
            next_iteration=REACT_PROMPT_TEMPLATES["english"]["chat"][
                "agent_scratchpad"
            ],
        )
        if not prompt_entity:
            raise ValueError("Agent prompt configuration is not set")
        first_prompt = prompt_entity.first_prompt

        system_prompt = (
            first_prompt.replace("{{instruction}}", self.instruction)
            .replace(
                "{{tools}}",
                json.dumps(
                    [
                        tool.model_dump(mode="json")
                        for tool in self._prompt_messages_tools
                    ]
                ),
            )
            .replace(
                "{{tool_names}}",
                ", ".join([tool.name for tool in self._prompt_messages_tools]),
            )
        )

        return SystemPromptMessage(content=system_prompt)

    def _invoke(self, parameters: dict[str, Any]) -> Generator[AgentInvokeMessage]:
        try:
            react_params = ReActParams(**parameters)
        except pydantic.ValidationError as e:
            raise ValueError(f"Invalid parameters: {e!s}") from e

        # Init parameters
        self.query = react_params.query
        self.instruction = react_params.instruction
        agent_scratchpad: list[AgentScratchpadUnit] = []
        iteration_step = 1
        tool_call_count = 0
        tool_error_count = 0
        max_iteration_steps = react_params.maximum_iterations
        run_agent_state = True
        llm_usage: dict[str, Optional[LLMUsage]] = {"usage": None}
        final_answer = ""
        final_answer_already_streamed = False  # True when final_answer = thought (no action), already sent as THINKING
        prompt_messages: list[PromptMessage] = []

        # Init model
        model = react_params.model
        stop = (
            react_params.model.completion_params.get("stop", [])
            if react_params.model.completion_params
            else []
        )
        if (
            "Observation" not in stop
            and model.provider not in ignore_observation_providers
        ):
            stop.append("Observation")

        # Init prompts
        self.history_prompt_messages = model.history_prompt_messages

        # convert tools into ModelRuntime Tool format
        tools = filter_allowed_tools(react_params.tools, react_params.allowed_tools)
        tool_instances = {tool.identity.name: tool for tool in tools} if tools else {}
        react_params.model.completion_params = (
            react_params.model.completion_params or {}
        )
        prompt_messages_tools = self._init_prompt_tools(tools)
        self._prompt_messages_tools = prompt_messages_tools

        while run_agent_state and iteration_step <= max_iteration_steps:
            # continue to run until there is not any tool call
            run_agent_state = False
            round_started_at = time.perf_counter()
            round_log = self.create_log_message(
                label=f"ROUND {iteration_step}",
                data={},
                metadata={
                    LogMetadata.STARTED_AT: round_started_at,
                },
                status=ToolInvokeMessage.LogMessage.LogStatus.START,
            )
            yield round_log
            message_file_ids: list[str] = []
            # True when the model emitted a JSON blob in this round that could
            # not be parsed as a valid Action (issue #3699).
            round_parse_failed = False

            # recalc llm max tokens
            prompt_messages = self._organize_prompt_messages(
                agent_scratchpad, self.query
            )
            if model.entity and model.completion_params:
                self.recalc_llm_max_tokens(
                    model.entity, prompt_messages, model.completion_params
                )
            # invoke model
            chunks = self.session.model.llm.invoke(
                model_config=LLMModelConfig(**model.model_dump(mode="json")),
                prompt_messages=prompt_messages,
                stream=True,
                stop=stop,
            )

            usage_dict: dict[str, Optional[LLMUsage]] = {"usage": None}
            react_chunks = CotAgentOutputParser.handle_react_stream_output(
                chunks, usage_dict
            )
            scratchpad = AgentScratchpadUnit(
                agent_response="",
                thought="",
                action_str="",
                observation="",
                action=None,
            )

            model_started_at = time.perf_counter()
            model_log = self.create_log_message(
                label=f"{model.model} Thought",
                data={},
                metadata={
                    LogMetadata.STARTED_AT: model_started_at,
                    LogMetadata.PROVIDER: model.provider,
                },
                parent=round_log,
                status=ToolInvokeMessage.LogMessage.LogStatus.START,
            )
            yield model_log

            for react_chunk in react_chunks:
                if isinstance(react_chunk, AgentScratchpadUnit.Action):
                    action = react_chunk
                    assert scratchpad.agent_response is not None
                    scratchpad.agent_response += json.dumps(react_chunk.model_dump())
                    scratchpad.action_str = json.dumps(react_chunk.model_dump())
                    scratchpad.action = action
                else:
                    assert isinstance(react_chunk, ReactChunk)
                    chunk = react_chunk.content
                    scratchpad.agent_response = (scratchpad.agent_response or "") + chunk
                    if react_chunk.parse_failed:
                        round_parse_failed = True
                    if react_chunk.state == ReactState.ANSWER and not scratchpad.action:
                        final_answer += chunk
                        yield self.create_text_message(chunk)
                    elif not scratchpad.action:
                        scratchpad.thought = (scratchpad.thought or "") + chunk
            scratchpad.thought = (scratchpad.thought or "").strip()
            agent_scratchpad.append(scratchpad)

            # get llm usage
            if "usage" in usage_dict:
                if usage_dict["usage"] is not None:
                    self.increase_usage(llm_usage, usage_dict["usage"])
            else:
                usage_dict["usage"] = LLMUsage.empty_usage()

            action_dict = (
                scratchpad.action.to_dict()
                if scratchpad.action
                else {"action": scratchpad.agent_response}
            )

            yield self.finish_log_message(
                log=model_log,
                data={"thought": scratchpad.thought, **action_dict},
                metadata={
                    LogMetadata.STARTED_AT: model_started_at,
                    LogMetadata.FINISHED_AT: time.perf_counter(),
                    LogMetadata.ELAPSED_TIME: time.perf_counter() - model_started_at,
                    LogMetadata.PROVIDER: model.provider,
                    LogMetadata.TOTAL_PRICE: usage_dict["usage"].total_price
                    if usage_dict["usage"]
                    else 0,
                    LogMetadata.CURRENCY: usage_dict["usage"].currency
                    if usage_dict["usage"]
                    else "",
                    LogMetadata.TOTAL_TOKENS: usage_dict["usage"].total_tokens
                    if usage_dict["usage"]
                    else 0,
                },
            )
            if not scratchpad.action:
                if final_answer:
                    final_answer_already_streamed = True
                else:
                    final_answer = scratchpad.thought
                    final_answer_already_streamed = False
                    if round_parse_failed:
                        # The model attempted structured output that could not
                        # be parsed as an Action or FinalAnswer (e.g. an
                        # unexpected JSON wrapper). Surface the failure in the
                        # agent log instead of ending the round silently; the
                        # thought is kept as the final answer for backward
                        # compatibility.
                        yield self.create_log_message(
                            label="Action parse failed",
                            data={
                                "error": (
                                    "Model output did not contain a valid "
                                    "Action or FinalAnswer, so no tool was "
                                    "invoked and the round ended early. The "
                                    "thought was used as the final answer."
                                ),
                                # parser-normalized model output, truncated
                                "model_output": (scratchpad.agent_response or "")[:500],
                            },
                            parent=round_log,
                            status=ToolInvokeMessage.LogMessage.LogStatus.ERROR,
                        )
            else:
                if is_final_action(scratchpad.action.action_name):
                    try:
                        if isinstance(scratchpad.action.action_input, dict):
                            final_answer = json.dumps(scratchpad.action.action_input)
                        elif isinstance(scratchpad.action.action_input, str):
                            final_answer = scratchpad.action.action_input
                        else:
                            final_answer = f"{scratchpad.action.action_input}"
                    except json.JSONDecodeError:
                        final_answer = f"{scratchpad.action.action_input}"
                else:
                    # Check if max iterations reached
                    if iteration_step == max_iteration_steps:
                        # Max iterations reached, return message instead of calling tool
                        tool_name = scratchpad.action.action_name
                        tool_call_started_at = time.perf_counter()

                        # Create log entry for the skipped tool call
                        tool_call_log = self.create_log_message(
                            label=f"CALL {tool_name}",
                            data={},
                            metadata={
                                LogMetadata.STARTED_AT: tool_call_started_at,
                                LogMetadata.PROVIDER: tool_instances[
                                    tool_name
                                ].identity.provider
                                if tool_instances.get(tool_name)
                                else "",
                            },
                            parent=round_log,
                            status=ToolInvokeMessage.LogMessage.LogStatus.START,
                        )
                        yield tool_call_log

                        # Set observation with error message
                        error_message = (
                            f"Maximum iteration limit ({max_iteration_steps}) reached. "
                            f"Cannot call tool '{tool_name}'. "
                            f"Please consider increasing the iteration limit."
                        )
                        scratchpad.observation = error_message
                        scratchpad.agent_response = error_message
                        final_answer = error_message

                        # Finish the tool call log
                        yield self.finish_log_message(
                            log=tool_call_log,
                            data={
                                "tool_name": tool_name,
                                "tool_call_args": scratchpad.action.action_input,
                                "output": error_message,
                            },
                            metadata={
                                LogMetadata.STARTED_AT: tool_call_started_at,
                                LogMetadata.PROVIDER: tool_instances[
                                    tool_name
                                ].identity.provider
                                if tool_instances.get(tool_name)
                                else "",
                                LogMetadata.FINISHED_AT: time.perf_counter(),
                                LogMetadata.ELAPSED_TIME: time.perf_counter()
                                - tool_call_started_at,
                            },
                        )
                    else:
                        run_agent_state = True
                        # action is tool call, invoke tool
                        tool_call_started_at = time.perf_counter()
                        tool_name = scratchpad.action.action_name
                        tool_call_log = self.create_log_message(
                            label=f"CALL {tool_name}",
                            data={},
                            metadata={
                                LogMetadata.STARTED_AT: time.perf_counter(),
                                LogMetadata.PROVIDER: tool_instances[
                                    tool_name
                                ].identity.provider
                                if tool_instances.get(tool_name)
                                else "",
                            },
                            parent=round_log,
                            status=ToolInvokeMessage.LogMessage.LogStatus.START,
                        )
                        yield tool_call_log
                        (
                            tool_invoke_response,
                            tool_invoke_parameters,
                            additional_messages,
                            tool_error,
                        ) = self._handle_invoke_action(
                            action=scratchpad.action,
                            tool_instances=tool_instances,
                            message_file_ids=message_file_ids,
                        )
                        scratchpad.observation = tool_invoke_response
                        scratchpad.agent_response = tool_invoke_response

                        # TODO: convert to agent invoke message
                        yield from additional_messages
                        tool_call_count += 1
                        if tool_error:
                            tool_error_count += 1
                        yield self.finish_log_message(
                            log=tool_call_log,
                            status=ToolInvokeMessage.LogMessage.LogStatus.ERROR
                            if tool_error
                            else ToolInvokeMessage.LogMessage.LogStatus.SUCCESS,
                            error=tool_error,
                            data={
                                "tool_name": tool_name,
                                "tool_call_args": tool_invoke_parameters,
                                "output": tool_invoke_response,
                            },
                            metadata={
                                LogMetadata.STARTED_AT: tool_call_started_at,
                                LogMetadata.PROVIDER: tool_instances[
                                    tool_name
                                ].identity.provider
                                if tool_instances.get(tool_name)
                                else "",
                                LogMetadata.FINISHED_AT: time.perf_counter(),
                                LogMetadata.ELAPSED_TIME: time.perf_counter()
                                - tool_call_started_at,
                            },
                        )

                # update prompt tool message
                for prompt_tool in self._prompt_messages_tools:
                    self.update_prompt_message_tool(
                        tool_instances[prompt_tool.name], prompt_tool
                    )
            yield self.finish_log_message(
                log=round_log,
                data={
                    "action_name": scratchpad.action.action_name
                    if scratchpad.action
                    else "",
                    "action_input": scratchpad.action.action_input
                    if scratchpad.action
                    else "",
                    "thought": scratchpad.thought,
                    "observation": scratchpad.observation,
                },
                metadata={
                    LogMetadata.STARTED_AT: round_started_at,
                    LogMetadata.FINISHED_AT: time.perf_counter(),
                    LogMetadata.ELAPSED_TIME: time.perf_counter() - round_started_at,
                    LogMetadata.TOTAL_PRICE: usage_dict["usage"].total_price
                    if usage_dict["usage"]
                    else 0,
                    LogMetadata.CURRENCY: usage_dict["usage"].currency
                    if usage_dict["usage"]
                    else "",
                    LogMetadata.TOTAL_TOKENS: usage_dict["usage"].total_tokens
                    if usage_dict["usage"]
                    else 0,
                },
            )
            iteration_step += 1

        if not final_answer_already_streamed and final_answer:
            yield self.create_text_message(final_answer)

        # If context is a list of dict, create retriever resource message
        if isinstance(react_params.context, list):
            yield self.create_retriever_resource_message(
                retriever_resources=[
                    ToolInvokeMessage.RetrieverResourceMessage.RetrieverResource(
                        content=ctx.content,
                        position=ctx.metadata.get("position"),
                        dataset_id=ctx.metadata.get("dataset_id"),
                        dataset_name=ctx.metadata.get("dataset_name"),
                        document_id=ctx.metadata.get("document_id"),
                        document_name=ctx.metadata.get("document_name"),
                        data_source_type=ctx.metadata.get("document_data_source_type"),
                        segment_id=ctx.metadata.get("segment_id"),
                        retriever_from=ctx.metadata.get("retriever_from"),
                        score=ctx.metadata.get("score"),
                        hit_count=ctx.metadata.get("segment_hit_count"),
                        word_count=ctx.metadata.get("segment_word_count"),
                        segment_position=ctx.metadata.get("segment_position"),
                        index_node_hash=ctx.metadata.get("segment_index_node_hash"),
                        page=ctx.metadata.get("page"),
                        doc_metadata=ctx.metadata.get("doc_metadata"),
                    )
                    for ctx in react_params.context
                ],
                context="",
            )

        yield self.create_variable_message("tool_calls", tool_call_count)
        yield self.create_variable_message("tool_errors", tool_error_count)

        yield self.create_json_message(
            {
                "execution_metadata": {
                    LogMetadata.TOTAL_PRICE: llm_usage["usage"].total_price
                    if llm_usage["usage"] is not None
                    else 0,
                    LogMetadata.CURRENCY: llm_usage["usage"].currency
                    if llm_usage["usage"] is not None
                    else "",
                    LogMetadata.TOTAL_TOKENS: llm_usage["usage"].total_tokens
                    if llm_usage["usage"] is not None
                    else 0,
                }
            }
        )

    def _organize_user_query(
        self, query, prompt_messages: list[PromptMessage]
    ) -> list[PromptMessage]:
        """
        Organize user query
        """
        prompt_messages.append(UserPromptMessage(content=query))

        return prompt_messages

    def _organize_prompt_messages(
        self, agent_scratchpad: list, query: str
    ) -> list[PromptMessage]:
        """
        Organize
        """
        # organize system prompt
        system_message = self._system_prompt_message

        # organize current assistant messages
        agent_scratchpad = agent_scratchpad
        if not agent_scratchpad:
            assistant_messages = []
        else:
            assistant_message = AssistantPromptMessage(content="")
            for unit in agent_scratchpad:
                if unit.action is not None and is_final_action(unit.action.action_name):
                    assert isinstance(assistant_message.content, str)
                    assistant_message.content += f"Final Answer: {unit.agent_response}"
                else:
                    assert isinstance(assistant_message.content, str)
                    assistant_message.content += f"Thought: {unit.thought}\n\n"
                    if unit.action_str:
                        assistant_message.content += f"Action: {unit.action_str}\n\n"
                    if unit.observation:
                        assistant_message.content += (
                            f"Observation: {unit.observation}\n\n"
                        )

            assistant_messages = [assistant_message]

        # query messages
        query_messages = self._organize_user_query(query, [])

        if assistant_messages:
            # organize historic prompt messages
            historic_messages = self.history_prompt_messages
            messages = [
                system_message,
                *historic_messages,
                *query_messages,
                *assistant_messages,
                UserPromptMessage(content="continue"),
            ]
        else:
            # organize historic prompt messages
            historic_messages = self.history_prompt_messages
            messages = [system_message, *historic_messages, *query_messages]

        # join all messages
        return messages

    def _handle_invoke_action(
        self,
        action: AgentScratchpadUnit.Action,
        tool_instances: Mapping[str, ToolEntity],
        message_file_ids: list[str],
    ) -> tuple[str, dict[str, Any] | str, list[ToolInvokeMessage], str | None]:
        """
        handle invoke action
        :param action: action
        :param tool_instances: tool instances
        :param message_file_ids: message file ids
        :param trace_manager: trace manager
        :return: observation, tool invoke parameters, additional messages,
            and an error message if the tool call failed (otherwise None)
        """
        # action is tool call, invoke tool
        tool_call_name = action.action_name
        tool_call_args = action.action_input
        tool_instance = tool_instances.get(tool_call_name)

        if not tool_instance:
            answer = f"there is not a tool named {tool_call_name}"
            return answer, tool_call_args, [], answer

        if isinstance(tool_call_args, str):
            try:
                decoded = json.loads(tool_call_args)
            except json.JSONDecodeError:
                decoded = tool_call_args
            if isinstance(decoded, dict):
                tool_call_args = decoded
            else:
                params = [
                    param
                    for param in tool_instance.parameters
                    if param.form == ToolParameter.ToolParameterForm.LLM
                ]
                if isinstance(decoded, str) and not params:
                    tool_call_args = {}
                elif len(params) == 1 and (
                    isinstance(decoded, str)
                    or (
                        params[0].type == ToolParameter.ToolParameterType.STRING
                        and not isinstance(decoded, list)
                    )
                ):
                    # A text argument like "12e3" must keep its original spelling.
                    tool_call_args = {params[0].name: tool_call_args}
                else:
                    error = "tool invoke error: expected a JSON object with named arguments"
                    return error, tool_call_args, [], error
        tool_invoke_parameters = {**tool_instance.runtime_parameters, **tool_call_args}
        try:
            provider_type = ToolProviderType(tool_instance.provider_type)
            tool_invoke_responses = self.session.tool.invoke(
                provider_type=provider_type,
                provider=tool_instance.identity.provider,
                tool_name=tool_instance.identity.name,
                parameters=tool_invoke_parameters,
            )
            result = ""
            additional_messages = []  # Collect messages that need to be yielded
            for response in tool_invoke_responses:
                if response.type == ToolInvokeMessage.MessageType.TEXT:
                    result += cast(ToolInvokeMessage.TextMessage, response.message).text
                elif response.type == ToolInvokeMessage.MessageType.LINK:
                    result += (
                        f"result link: {cast(ToolInvokeMessage.TextMessage, response.message).text}."
                        + " please tell user to check it."
                    )
                    if should_forward_file_message(response):
                        additional_messages.append(response)
                elif response.type in {
                    ToolInvokeMessage.MessageType.IMAGE_LINK,
                    ToolInvokeMessage.MessageType.IMAGE,
                }:
                    # Pass through the original IMAGE_LINK response for upper layer handling
                    additional_messages.append(response)
                    # Include the actual file path information for the LLM
                    image_link_text = cast(
                        ToolInvokeMessage.TextMessage, response.message
                    ).text
                    result += (
                        f"Image has been successfully generated and saved to: {image_link_text}. "
                        + "The image file is now available for download. "
                        + "Please inform the user that the image has been created successfully."
                    )
                elif response.type == ToolInvokeMessage.MessageType.JSON:
                    json_message = cast(
                        ToolInvokeMessage.JsonMessage, response.message
                    )
                    if (
                        provider_type == ToolProviderType.WORKFLOW
                        or getattr(json_message, "suppress_output", False)
                    ):
                        continue
                    text = json.dumps(
                        json_message.json_object,
                        ensure_ascii=False,
                    )
                    result += f"tool response: {text}."
                elif response.type == ToolInvokeMessage.MessageType.VARIABLE:
                    continue
                elif response.type == ToolInvokeMessage.MessageType.BLOB:
                    result += "Generated file with ... "
                    additional_messages.append(response)
                elif response.type == ToolInvokeMessage.MessageType.FILE:
                    result += "Generated file with ... "
                    additional_messages.append(response)
                else:
                    result += f"tool response: {response.message!r}."
        except Exception as e:
            result = f"tool invoke error: {e!s}"
            additional_messages = []
            return result, tool_invoke_parameters, additional_messages, result

        return result, tool_invoke_parameters, additional_messages, None

    def _convert_dict_to_action(self, action: dict) -> AgentScratchpadUnit.Action:
        """
        convert dict to action
        """
        return AgentScratchpadUnit.Action(
            action_name=action["action"], action_input=action["action_input"]
        )

    def _format_assistant_message(
        self, agent_scratchpad: list[AgentScratchpadUnit]
    ) -> str:
        """
        format assistant message
        """
        message = ""
        for scratchpad in agent_scratchpad:
            if scratchpad.action is not None and is_final_action(scratchpad.action.action_name):
                message += f"Final Answer: {scratchpad.agent_response}"
            else:
                message += f"Thought: {scratchpad.thought}\n\n"
                if scratchpad.action_str:
                    message += f"Action: {scratchpad.action_str}\n\n"
                if scratchpad.observation:
                    message += f"Observation: {scratchpad.observation}\n\n"

        return message
