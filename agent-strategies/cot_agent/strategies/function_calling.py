import base64
import json
import time
from collections.abc import Generator
from copy import deepcopy
from typing import Any, Optional, cast

from dify_plugin.entities.agent import AgentInvokeMessage
from dify_plugin.entities.model import ModelFeature
from dify_plugin.entities.model.llm import (
    LLMModelConfig,
    LLMResult,
    LLMResultChunk,
    LLMUsage,
)
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    ImagePromptMessageContent,
    PromptMessage,
    PromptMessageContentType,
    SystemPromptMessage,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.entities.tool import ToolInvokeMessage, ToolProviderType
from dify_plugin.file.file import File, FileType
from dify_plugin.interfaces.agent import (
    AgentModelConfig,
    AgentStrategy,
    ToolEntity,
    ToolInvokeMeta,
)
from pydantic import BaseModel, field_validator

from strategies.tool_allowlist import coerce_allowed_tools, filter_allowed_tools
from strategies.tool_response import should_forward_file_message

THINK_START = "<think>"
THINK_END = "</think>"


class LogMetadata:
    """Metadata keys for logging"""
    STARTED_AT = "started_at"
    PROVIDER = "provider"
    FINISHED_AT = "finished_at"
    ELAPSED_TIME = "elapsed_time"
    TOTAL_PRICE = "total_price"
    CURRENCY = "currency"
    TOTAL_TOKENS = "total_tokens"

class ExecutionMetadata(BaseModel):
    """Execution metadata with default values"""
    total_price: float = 0.0
    currency: str = ""
    total_tokens: int = 0
    prompt_tokens: int = 0
    prompt_unit_price: float = 0.0
    prompt_price_unit: float = 0.0
    prompt_price: float = 0.0
    completion_tokens: int = 0
    completion_unit_price: float = 0.0
    completion_price_unit: float = 0.0
    completion_price: float = 0.0
    latency: float = 0.0
    
    @classmethod
    def from_llm_usage(cls, usage: Optional[LLMUsage]) -> "ExecutionMetadata":
        """Create ExecutionMetadata from LLMUsage, handling None case"""
        if usage is None:
            return cls()
        
        return cls(
            total_price=float(usage.total_price),
            currency=usage.currency,
            total_tokens=usage.total_tokens,
            prompt_tokens=usage.prompt_tokens,
            prompt_unit_price=float(usage.prompt_unit_price),
            prompt_price_unit=float(usage.prompt_price_unit),
            prompt_price=float(usage.prompt_price),
            completion_tokens=usage.completion_tokens,
            completion_unit_price=float(usage.completion_unit_price),
            completion_price_unit=float(usage.completion_price_unit),
            completion_price=float(usage.completion_price),
            latency=usage.latency
        )

class ContextItem(BaseModel):
    content: str
    title: str
    metadata: dict[str, Any]


class FunctionCallingParams(BaseModel):
    query: str
    instruction: str | None
    model: AgentModelConfig
    tools: list[ToolEntity] | None
    files: list[File] | None = None
    allowed_tools: list[str] | None = None
    maximum_iterations: int = 3
    context: list[ContextItem] | None = None

    @field_validator("files", mode="before")
    @classmethod
    def discard_empty_file_entries(cls, value: Any) -> Any:
        if isinstance(value, list):
            return [item for item in value if item is not None]
        return value

    @field_validator("allowed_tools", mode="before")
    @classmethod
    def normalize_allowed_tools(cls, value: Any) -> list[str] | None:
        return coerce_allowed_tools(value)


class FunctionCallingAgentStrategy(AgentStrategy):
    query: str = ""
    instruction: str | None = ""
    files: list[File] | None = None

    @staticmethod
    def _format_tool_response(
        *,
        response: ToolInvokeMessage,
        provider_type: ToolProviderType,
    ) -> str:
        if response.type == ToolInvokeMessage.MessageType.TEXT:
            return cast(ToolInvokeMessage.TextMessage, response.message).text
        if response.type == ToolInvokeMessage.MessageType.JSON:
            json_message = cast(ToolInvokeMessage.JsonMessage, response.message)
            if (
                provider_type == ToolProviderType.WORKFLOW
                or getattr(json_message, "suppress_output", False)
            ):
                return ""
            text = json.dumps(
                json_message.json_object,
                ensure_ascii=False,
            )
            return f"tool response: {text}."
        if response.type == ToolInvokeMessage.MessageType.VARIABLE:
            return ""
        raise ValueError(f"unsupported tool response type: {response.type}")

    @staticmethod
    def _get_streaming_content_state(
        *,
        content: str,
        function_call_state: bool,
        thinking_started: bool,
        iteration_step: int,
        max_iteration_steps: int,
    ) -> tuple[bool, bool]:
        should_stream = (
            not function_call_state
            or iteration_step == max_iteration_steps
            or (thinking_started and content.strip() == THINK_END)
        )
        if should_stream:
            if content.strip() == THINK_START:
                thinking_started = True
            elif content.strip() == THINK_END:
                thinking_started = False
        return should_stream, thinking_started

    @property
    def _user_prompt_message(self) -> UserPromptMessage:
        image_contents = [
            self._to_image_prompt_content(file)
            for file in self.files or []
            if file.type == FileType.IMAGE
        ]
        if not image_contents:
            return UserPromptMessage(content=self.query)

        return UserPromptMessage(
            content=[*image_contents, TextPromptMessageContent(data=self.query)]
        )

    @staticmethod
    def _to_image_prompt_content(file: File) -> ImagePromptMessageContent:
        image_format = (file.extension or "").lstrip(".").lower()
        if not image_format and file.mime_type and "/" in file.mime_type:
            image_format = file.mime_type.split("/", maxsplit=1)[1]
        if image_format == "jpg":
            image_format = "jpeg"
        image_format = image_format or "png"

        return ImagePromptMessageContent(
            format=image_format,
            base64_data=base64.b64encode(file.blob).decode("ascii"),
            mime_type=file.mime_type or f"image/{image_format}",
            filename=file.filename or "",
            detail=ImagePromptMessageContent.DETAIL.LOW,
        )

    @property
    def _system_prompt_message(self) -> SystemPromptMessage:
        return SystemPromptMessage(content=self.instruction)

    def _invoke(
        self, parameters: dict[str, Any]
    ) -> Generator[AgentInvokeMessage, None, None]:
        """
        Run FunctionCall agent application
        """
        fc_params = FunctionCallingParams(**parameters)

        # init prompt messages
        query = fc_params.query
        self.query = query
        self.instruction = fc_params.instruction
        self.files = fc_params.files or []
        history_prompt_messages = fc_params.model.history_prompt_messages
        history_prompt_messages.insert(0, self._system_prompt_message)
        history_prompt_messages.append(self._user_prompt_message)

        # convert tool messages
        tools = filter_allowed_tools(fc_params.tools, fc_params.allowed_tools)
        tool_instances = {tool.identity.name: tool for tool in tools} if tools else {}
        prompt_messages_tools = self._init_prompt_tools(tools)

        # init model parameters
        stream = (
            ModelFeature.STREAM_TOOL_CALL in fc_params.model.entity.features
            if fc_params.model.entity and fc_params.model.entity.features
            else False
        )
        model = fc_params.model
        stop = (
            fc_params.model.completion_params.get("stop", [])
            if fc_params.model.completion_params
            else []
        )

        # init function calling state
        iteration_step = 1
        tool_call_count = 0
        tool_error_count = 0
        max_iteration_steps = fc_params.maximum_iterations
        current_thoughts: list[PromptMessage] = []
        function_call_state = True  # continue to run until there is not any tool call
        llm_usage: dict[str, Optional[LLMUsage]] = {"usage": None}
        final_answer = ""

        while function_call_state and iteration_step <= max_iteration_steps:
            # start a new round
            function_call_state = False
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

            # recalc llm max tokens
            prompt_messages = self._organize_prompt_messages(
                history_prompt_messages=history_prompt_messages,
                current_thoughts=current_thoughts,
                model=model,
            )
            if model.entity and model.completion_params:
                self.recalc_llm_max_tokens(
                    model.entity, prompt_messages, model.completion_params
                )
            # invoke model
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
            model_config = LLMModelConfig(**model.model_dump(mode="json"))
            chunks: Generator[LLMResultChunk, None, None] | LLMResult = (
                self.session.model.llm.invoke(
                    model_config=model_config,
                    prompt_messages=prompt_messages,
                    stop=stop,
                    stream=stream,
                    tools=prompt_messages_tools,
                )
            )

            tool_calls: list[tuple[str, str, dict[str, Any]]] = []

            # save full response
            response = ""
            thinking_started = False

            # save tool call names and inputs
            tool_call_names = ""

            current_llm_usage = None

            if isinstance(chunks, Generator):
                for chunk in chunks:
                    # check if there is any tool call
                    if self.check_tool_calls(chunk):
                        function_call_state = True
                        tool_calls.extend(self.extract_tool_calls(chunk) or [])
                        tool_call_names = ";".join(
                            [tool_call[1] for tool_call in tool_calls]
                        )

                    if chunk.delta.message and chunk.delta.message.content:
                        if isinstance(chunk.delta.message.content, list):
                            for content in chunk.delta.message.content:
                                response += content.data
                                should_stream, thinking_started = (
                                    self._get_streaming_content_state(
                                        content=content.data,
                                        function_call_state=function_call_state,
                                        thinking_started=thinking_started,
                                        iteration_step=iteration_step,
                                        max_iteration_steps=max_iteration_steps,
                                    )
                                )
                                if should_stream:
                                    yield self.create_text_message(content.data)
                        else:
                            response_content = str(chunk.delta.message.content)
                            response += response_content
                            should_stream, thinking_started = (
                                self._get_streaming_content_state(
                                    content=response_content,
                                    function_call_state=function_call_state,
                                    thinking_started=thinking_started,
                                    iteration_step=iteration_step,
                                    max_iteration_steps=max_iteration_steps,
                                )
                            )
                            if should_stream:
                                yield self.create_text_message(response_content)

                    if chunk.delta.usage:
                        self.increase_usage(llm_usage, chunk.delta.usage)
                        current_llm_usage = chunk.delta.usage

            else:
                result = chunks
                result = cast(LLMResult, result)
                # check if there is any tool call
                if self.check_blocking_tool_calls(result):
                    function_call_state = True
                    tool_calls.extend(self.extract_blocking_tool_calls(result) or [])
                    tool_call_names = ";".join(
                        [tool_call[1] for tool_call in tool_calls]
                    )

                if result.usage:
                    self.increase_usage(llm_usage, result.usage)
                    current_llm_usage = result.usage

                if result.message and result.message.content:
                    if isinstance(result.message.content, list):
                        for content in result.message.content:
                            response += content.data
                    else:
                        response += str(result.message.content)

                if not result.message.content:
                    result.message.content = ""
                if isinstance(result.message.content, str):
                    yield self.create_text_message(result.message.content)
                elif isinstance(result.message.content, list):
                    for content in result.message.content:
                        yield self.create_text_message(content.data)

            yield self.finish_log_message(
                log=model_log,
                data={
                    "output": response,
                    "tool_name": tool_call_names,
                    "tool_input": [
                        {"name": tool_call[1], "args": tool_call[2]}
                        for tool_call in tool_calls
                    ],
                },
                metadata={
                    LogMetadata.STARTED_AT: model_started_at,
                    LogMetadata.FINISHED_AT: time.perf_counter(),
                    LogMetadata.ELAPSED_TIME: time.perf_counter() - model_started_at,
                    LogMetadata.PROVIDER: model.provider,
                    LogMetadata.TOTAL_PRICE: current_llm_usage.total_price
                    if current_llm_usage
                    else 0,
                    LogMetadata.CURRENCY: current_llm_usage.currency
                    if current_llm_usage
                    else "",
                    LogMetadata.TOTAL_TOKENS: current_llm_usage.total_tokens
                    if current_llm_usage
                    else 0,
                },
            )

            # If there are tool calls, merge all tool calls into a single assistant message
            if tool_calls:
                tool_call_objects = [
                    AssistantPromptMessage.ToolCall(
                        id=tool_call_id,
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name=tool_call_name,
                            arguments=json.dumps(
                                tool_call_args, ensure_ascii=False
                            ),
                        ),
                    )
                    for tool_call_id, tool_call_name, tool_call_args in tool_calls
                ]
                assistant_message = AssistantPromptMessage(
                    content=response,  # Preserve LLM returned content, even if empty
                    tool_calls=tool_call_objects
                )
                current_thoughts.append(assistant_message)
            elif response.strip():
                # If no tool calls but has response, add a regular assistant message
                assistant_message = AssistantPromptMessage(
                    content=response, tool_calls=[]
                )
                current_thoughts.append(assistant_message)

            final_answer += response + "\n"

            # call tools
            tool_responses = []
            # Check if max iterations reached (but allow tool calls when max_iteration_steps == 1)
            if tool_calls and iteration_step == max_iteration_steps and max_iteration_steps > 1:
                # Max iterations reached, return message instead of calling tools
                iteration_limit_messages = []
                for tool_call_id, tool_call_name, tool_call_args in tool_calls:
                    # Create log entry for the skipped tool call
                    tool_call_started_at = time.perf_counter()
                    tool_call_log = self.create_log_message(
                        label=f"CALL {tool_call_name}",
                        data={},
                        metadata={
                            LogMetadata.STARTED_AT: time.perf_counter(),
                            LogMetadata.PROVIDER: tool_instances[tool_call_name].identity.provider
                            if tool_instances.get(tool_call_name)
                            else "",
                        },
                        parent=round_log,
                        status=ToolInvokeMessage.LogMessage.LogStatus.START,
                    )
                    yield tool_call_log

                    # Return error message instead of calling tool
                    iteration_limit_message = (
                        f"Maximum iteration limit ({max_iteration_steps}) reached. "
                        f"Cannot call tool '{tool_call_name}'. "
                        f"Please consider increasing the iteration limit."
                    )
                    tool_response = {
                        "tool_call_id": tool_call_id,
                        "tool_call_name": tool_call_name,
                        "tool_response": iteration_limit_message,
                    }
                    tool_responses.append(tool_response)
                    iteration_limit_messages.append(iteration_limit_message)

                    yield self.finish_log_message(
                        log=tool_call_log,
                        data={"output": tool_response},
                        metadata={
                            LogMetadata.STARTED_AT: tool_call_started_at,
                            LogMetadata.PROVIDER: tool_instances[tool_call_name].identity.provider
                            if tool_instances.get(tool_call_name)
                            else "",
                            LogMetadata.FINISHED_AT: time.perf_counter(),
                            LogMetadata.ELAPSED_TIME: time.perf_counter() - tool_call_started_at,
                        },
                    )

                    # Add to current_thoughts for context
                    current_thoughts.append(
                        AssistantPromptMessage(
                            content="",
                            tool_calls=[
                                AssistantPromptMessage.ToolCall(
                                    id=tool_call_id,
                                    type="function",
                                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                        name=tool_call_name,
                                        arguments=json.dumps(
                                            tool_call_args, ensure_ascii=False
                                        ),
                                    ),
                                )
                            ],
                        )
                    )
                    current_thoughts.append(
                        ToolPromptMessage(
                            content=tool_response["tool_response"],
                            tool_call_id=tool_call_id,
                            name=tool_call_name,
                        )
                    )
                # Surface the limit in the node text output so the run does not
                # end as a silent success with an empty answer.
                yield self.create_text_message("\n".join(iteration_limit_messages))
            else:
                for tool_call_id, tool_call_name, tool_call_args in tool_calls:
                    tool_instance = tool_instances.get(tool_call_name)
                    tool_call_started_at = time.perf_counter()
                    tool_call_log = self.create_log_message(
                        label=f"CALL {tool_call_name}",
                        data={},
                        metadata={
                            LogMetadata.STARTED_AT: time.perf_counter(),
                            LogMetadata.PROVIDER: tool_instance.identity.provider
                            if tool_instance
                            else "",
                        },
                        parent=round_log,
                        status=ToolInvokeMessage.LogMessage.LogStatus.START,
                    )
                    yield tool_call_log
                    tool_error: str | None = None
                    if not tool_instance:
                        tool_error = f"there is not a tool named {tool_call_name}"
                        tool_response = {
                            "tool_call_id": tool_call_id,
                            "tool_call_name": tool_call_name,
                            "tool_response": f"there is not a tool named {tool_call_name}",
                            "meta": ToolInvokeMeta.error_instance(
                                f"there is not a tool named {tool_call_name}"
                            ).to_dict(),
                        }
                    else:
                        # invoke tool
                        try:
                            provider_type = ToolProviderType(tool_instance.provider_type)
                            tool_invoke_responses = self.session.tool.invoke(
                                provider_type=provider_type,
                                provider=tool_instance.identity.provider,
                                tool_name=tool_instance.identity.name,
                                parameters={
                                    **tool_instance.runtime_parameters,
                                    **tool_call_args,
                                },
                            )
                            tool_result = ""
                            for tool_invoke_response in tool_invoke_responses:
                                if (
                                    tool_invoke_response.type
                                    == ToolInvokeMessage.MessageType.TEXT
                                ):
                                    tool_result += self._format_tool_response(
                                        response=tool_invoke_response,
                                        provider_type=provider_type,
                                    )
                                elif (
                                    tool_invoke_response.type
                                    == ToolInvokeMessage.MessageType.LINK
                                ):
                                    tool_result += (
                                        "result link: "
                                        + cast(
                                            ToolInvokeMessage.TextMessage,
                                            tool_invoke_response.message,
                                        ).text
                                        + "."
                                        + " please tell user to check it."
                                    )
                                    if should_forward_file_message(tool_invoke_response):
                                        yield tool_invoke_response
                                elif tool_invoke_response.type in {
                                    ToolInvokeMessage.MessageType.IMAGE_LINK,
                                    ToolInvokeMessage.MessageType.IMAGE,
                                }:
                                    # Extract the file path or URL from the message
                                    if hasattr(tool_invoke_response.message, "text"):
                                        file_info = cast(
                                            ToolInvokeMessage.TextMessage,
                                            tool_invoke_response.message,
                                        ).text
                                        # Try to create a blob message with the file content
                                        try:
                                            # If it's a local file path, try to read it
                                            if file_info.startswith("/files/"):
                                                import os

                                                if os.path.exists(file_info):
                                                    with open(file_info, "rb") as f:
                                                        file_content = f.read()
                                                    # Create a blob message with the file content
                                                    blob_response = self.create_blob_message(
                                                        blob=file_content,
                                                        meta={
                                                            "mime_type": "image/png",
                                                            "filename": os.path.basename(
                                                                file_info
                                                            ),
                                                        },
                                                    )
                                                    yield blob_response
                                        except Exception as e:
                                            yield self.create_text_message(
                                                f"Failed to create blob message: {e}"
                                            )
                                    tool_result += (
                                        "image has been created and sent to user already, "
                                        + "you do not need to create it, just tell the user to check it now."
                                    )
                                    # TODO: convert to agent invoke message
                                    yield tool_invoke_response
                                elif (
                                    tool_invoke_response.type
                                    == ToolInvokeMessage.MessageType.JSON
                                ):
                                    tool_result += self._format_tool_response(
                                        response=tool_invoke_response,
                                        provider_type=provider_type,
                                    )
                                elif (
                                    tool_invoke_response.type
                                    == ToolInvokeMessage.MessageType.VARIABLE
                                ):
                                    tool_result += self._format_tool_response(
                                        response=tool_invoke_response,
                                        provider_type=provider_type,
                                    )
                                elif (
                                    tool_invoke_response.type
                                    == ToolInvokeMessage.MessageType.BLOB
                                ):
                                    tool_result += "Generated file ... "
                                    # TODO: convert to agent invoke message
                                    yield tool_invoke_response
                                elif (
                                    tool_invoke_response.type
                                    == ToolInvokeMessage.MessageType.FILE
                                ):
                                    tool_result += "Generated file ... "
                                    yield tool_invoke_response
                                else:
                                    tool_result += (
                                        f"tool response: {tool_invoke_response.message!r}."
                                    )
                        except Exception as e:
                            tool_result = f"tool invoke error: {e!s}"
                            tool_error = tool_result
                        tool_response = {
                            "tool_call_id": tool_call_id,
                            "tool_call_name": tool_call_name,
                            "tool_call_input": {
                                **tool_instance.runtime_parameters,
                                **tool_call_args,
                            },
                            "tool_response": tool_result,
                        }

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
                            "output": tool_response,
                        },
                        metadata={
                            LogMetadata.STARTED_AT: tool_call_started_at,
                            LogMetadata.PROVIDER: tool_instance.identity.provider
                            if tool_instance
                            else "",
                            LogMetadata.FINISHED_AT: time.perf_counter(),
                            LogMetadata.ELAPSED_TIME: time.perf_counter()
                            - tool_call_started_at,
                        },
                    )
                    tool_responses.append(tool_response)
                    if tool_response["tool_response"] is not None:
                        current_thoughts.append(
                            ToolPromptMessage(
                                content=str(tool_response["tool_response"]),
                                tool_call_id=tool_call_id,
                                name=tool_call_name,
                            )
                        )
            # After handling all tool calls, insert a blank line so the next assistant thought
            # appears on a new line in the user interface.
            if tool_calls:
                yield self.create_text_message("\n")

            # update prompt tool
            for prompt_tool in prompt_messages_tools:
                self.update_prompt_message_tool(
                    tool_instances[prompt_tool.name], prompt_tool
                )
            yield self.finish_log_message(
                log=round_log,
                data={
                    "output": {
                        "llm_response": response,
                        "tool_responses": tool_responses,
                    },
                },
                metadata={
                    LogMetadata.STARTED_AT: round_started_at,
                    LogMetadata.FINISHED_AT: time.perf_counter(),
                    LogMetadata.ELAPSED_TIME: time.perf_counter() - round_started_at,
                    LogMetadata.TOTAL_PRICE: current_llm_usage.total_price
                    if current_llm_usage
                    else 0,
                    LogMetadata.CURRENCY: current_llm_usage.currency
                    if current_llm_usage
                    else "",
                    LogMetadata.TOTAL_TOKENS: current_llm_usage.total_tokens
                    if current_llm_usage
                    else 0,
                },
            )
            # If max_iteration_steps=1, need to return tool responses
            if tool_responses and max_iteration_steps == 1:
                for resp in tool_responses:
                    yield self.create_text_message(str(resp["tool_response"]))
            iteration_step += 1

        # If context is a list of dict, create retriever resource message
        if isinstance(fc_params.context, list):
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
                    for ctx in fc_params.context
                ],
                context="",
            )

        yield self.create_variable_message("tool_calls", tool_call_count)
        yield self.create_variable_message("tool_errors", tool_error_count)

        metadata = ExecutionMetadata.from_llm_usage(llm_usage["usage"])
        yield self.create_json_message(
            {
                "execution_metadata": metadata.model_dump()
            }
        )

    def check_tool_calls(self, llm_result_chunk: LLMResultChunk) -> bool:
        """
        Check if there is any tool call in llm result chunk
        """
        return bool(llm_result_chunk.delta.message.tool_calls)

    def check_blocking_tool_calls(self, llm_result: LLMResult) -> bool:
        """
        Check if there is any blocking tool call in llm result
        """
        return bool(llm_result.message.tool_calls)

    @staticmethod
    def _parse_tool_call_arguments(arguments: str | None) -> dict[str, Any]:
        if not arguments:
            return {}
        try:
            return json.loads(arguments)
        except json.JSONDecodeError as e:
            raise ValueError(
                f"Failed to parse tool-call arguments as JSON (error at position {e.pos}). "
                f"This often happens when the model's output is truncated or malformed mid-generation. "
                f"If using Claude with Thinking enabled, try increasing your 'max_tokens' or "
                f"reducing your 'thinking_budget' in model settings."
            ) from e

    def extract_tool_calls(
        self, llm_result_chunk: LLMResultChunk
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """
        Extract tool calls from llm result chunk

        Returns:
            List[Tuple[str, str, Dict[str, Any]]]: [(tool_call_id, tool_call_name, tool_call_args)]
        """
        tool_calls = []
        for prompt_message in llm_result_chunk.delta.message.tool_calls:
            args = self._parse_tool_call_arguments(prompt_message.function.arguments)

            tool_calls.append(
                (
                    prompt_message.id,
                    prompt_message.function.name,
                    args,
                )
            )

        return tool_calls

    def extract_blocking_tool_calls(
        self, llm_result: LLMResult
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """
        Extract blocking tool calls from llm result

        Returns:
            List[Tuple[str, str, Dict[str, Any]]]: [(tool_call_id, tool_call_name, tool_call_args)]
        """
        tool_calls = []
        for prompt_message in llm_result.message.tool_calls:
            args = self._parse_tool_call_arguments(prompt_message.function.arguments)

            tool_calls.append(
                (
                    prompt_message.id,
                    prompt_message.function.name,
                    args,
                )
            )

        return tool_calls

    def _init_system_message(
        self, prompt_template: str, prompt_messages: list[PromptMessage]
    ) -> list[PromptMessage]:
        """
        Initialize system message
        """
        if not prompt_messages and prompt_template:
            return [
                SystemPromptMessage(content=prompt_template),
            ]

        if (
            prompt_messages
            and not isinstance(prompt_messages[0], SystemPromptMessage)
            and prompt_template
        ):
            prompt_messages.insert(0, SystemPromptMessage(content=prompt_template))

        return prompt_messages or []

    def _clear_user_prompt_image_messages(
        self, prompt_messages: list[PromptMessage]
    ) -> list[PromptMessage]:
        """
        Clear image messages from prompt messages.
        Converts image content to "[image]" placeholder text.

        This is needed because:
        1. Some models don't support vision at all
        2. Some models support vision in the first iteration but not in subsequent iterations
            (when tool calls are involved)
        """
        prompt_messages = deepcopy(prompt_messages)

        for prompt_message in prompt_messages:
            if isinstance(prompt_message, UserPromptMessage) and isinstance(
                prompt_message.content, list
            ):
                prompt_message.content = "\n".join(
                    [
                        content.data
                        if content.type == PromptMessageContentType.TEXT
                        else "[image]"
                        if content.type == PromptMessageContentType.IMAGE
                        else "[file]"
                        for content in prompt_message.content
                    ]
                )

        return prompt_messages

    def _organize_prompt_messages(
        self,
        current_thoughts: list[PromptMessage],
        history_prompt_messages: list[PromptMessage],
        model: AgentModelConfig | None = None,
    ) -> list[PromptMessage]:
        prompt_messages = [
            *history_prompt_messages,
            *current_thoughts,
        ]

        # Check if model supports vision
        supports_vision = (
            ModelFeature.VISION in model.entity.features
            if model and model.entity and model.entity.features
            else False
        )

        # Clear images if: model doesn't support vision OR it's not the first iteration
        if not supports_vision or len(current_thoughts) != 0:
            prompt_messages = self._clear_user_prompt_image_messages(prompt_messages)

        return prompt_messages
