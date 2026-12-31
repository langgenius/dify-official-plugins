import json
import logging
import re
import time
from collections.abc import Generator
from typing import Any, Optional

from dify_plugin.entities.agent import AgentInvokeMessage
from dify_plugin.entities.model import ModelFeature
from dify_plugin.entities.model.llm import LLMModelConfig, LLMResult, LLMResultChunk, LLMUsage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    SystemPromptMessage,
    ToolPromptMessage,
    UserPromptMessage
)
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.interfaces.agent import (
    AgentModelConfig,
    AgentStrategy,
    ToolEntity
)
from pydantic import BaseModel, Field

from prompt.templates import SELF_REFINE_TEMPLATES

logger = logging.getLogger(__name__)

_PLACEHOLDER_PATTERN = re.compile(r"\{\{(\w+)\}\}")


def _render_template(template: str, values: dict[str, Any]) -> str:
    """Substitute ``{{name}}`` placeholders in a single pass.

    Chained ``str.replace`` calls rescan text inserted by earlier passes, so
    user content containing a literal placeholder (e.g. an instruction
    mentioning ``{{tools}}``) would be rewritten by a later replacement.
    A single regex pass only ever substitutes placeholders present in the
    template itself.
    """

    def _substitute(match: re.Match[str]) -> str:
        return str(values.get(match.group(1), match.group(0)))

    return _PLACEHOLDER_PATTERN.sub(_substitute, template)


def _escape_delimiters(text: str) -> str:
    """Neutralize section delimiters inside model-generated data.

    The judge and refinement prompts delimit untrusted content with
    ``<<<NAME>>>`` / ``<<<END_NAME>>>`` markers. Without escaping, content
    containing a closing marker would end its own data region and anything
    after it would be read as instructions. Breaking up every ``<<<``
    sequence keeps the data visibly intact while making it impossible to
    forge a marker line.
    """

    return text.replace("<<<", "<< <")


# Thinking-block delimiters, built with chr() so tool pipelines that rewrite
# think-tag literals in edit payloads cannot corrupt these strings. Dify
# model plugins emit think/thinking tags (Azure OpenAI, Gemini, Anthropic,
# DeepSeek); match both spellings.
_THINK_PATTERN = re.compile(
    chr(60) + r"think(?:ing)?" + chr(62) + r".*?" + chr(60) + chr(47) + r"think(?:ing)?" + chr(62),
    flags=re.DOTALL,
)


class ExecutionMetadata(BaseModel):
    """Execution metadata with default values"""
    total_price: float = 0.0
    currency: str = ""
    total_tokens: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency: float = 0.0

    @classmethod
    def from_llm_usage(cls, usage: Optional[LLMUsage]) -> "ExecutionMetadata":
        """Create ExecutionMetadata from LLMUsage, handling None case"""
        if usage is None:
            return cls()

        return cls(
            total_price=float(usage.total_price) if usage.total_price else 0.0,
            currency=usage.currency if usage.currency else "",
            total_tokens=usage.total_tokens if usage.total_tokens else 0,
            prompt_tokens=usage.prompt_tokens if usage.prompt_tokens else 0,
            completion_tokens=usage.completion_tokens if usage.completion_tokens else 0,
            latency=usage.latency if usage.latency else 0.0
        )


class ContextItem(BaseModel):
    content: str = ""
    title: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class SelfRefineParams(BaseModel):
    query: str
    instruction: str
    model: AgentModelConfig
    tools: list[ToolEntity] | None = None
    # Bounds mirror the YAML declaration; the UI enforces them, but direct
    # API invocations bypass the UI and could otherwise request unbounded
    # numbers of executions/refinements.
    maximum_iterations: int = Field(default=5, ge=1, le=500)
    max_refinements: int = Field(default=2, ge=0, le=5)
    context: list[ContextItem] | None = None


# Documented quality contract: stop refining once the evaluator's 0-100 score
# reaches this value.
SCORE_THRESHOLD = 80


class EvaluationResult(BaseModel):
    """Result of output evaluation.

    Failures are reported through ``error`` (and ``raw_text`` for parse
    failures) instead of being collapsed into a fake verdict, so the caller
    can surface the real cause and stop refining.
    """

    is_satisfactory: bool = False
    issues: str = ""
    score: int = 0
    usage: LLMUsage | None = None
    error: str | None = None
    raw_text: str | None = None


class SelfRefineStrategy(AgentStrategy):
    """
    Self-Refine Agent Strategy

    Implements iterative refinement loop:
    1. Execute: Run agent task
    2. Evaluate: Check output quality
    3. Critique: Generate improvement suggestions
    4. Refine: Re-execute with critique context
    """

    def _invoke(
        self,
        parameters: dict[str, Any]
    ) -> Generator[AgentInvokeMessage]:
        """Main entry point for Self-Refine strategy"""
        try:
            params = SelfRefineParams(**parameters)
        except Exception as e:
            logger.error(f"Failed to parse parameters: {e}")
            yield self.create_text_message(f"Error: Invalid parameters - {str(e)}")
            return

        logger.info(f"Starting Self-Refine with max_refinements={params.max_refinements}")

        refinement_count = 0
        previous_critique: Optional[str] = None
        previous_output: str | None = None
        final_output = ""
        best_output: Optional[str] = None
        best_score: Optional[int] = None
        final_score: int | None = None
        stopped_reason = "max_refinements"
        total_metadata = ExecutionMetadata()
        judge_metadata = ExecutionMetadata()

        while refinement_count <= params.max_refinements:
            attempt_number = refinement_count + 1

            # === EXECUTION PHASE ===
            yield self.create_log_message(
                label=f"Attempt {attempt_number}/{params.max_refinements + 1}",
                data={},
                status=ToolInvokeMessage.LogMessage.LogStatus.START
            )

            logger.info(f"Starting execution attempt {attempt_number}")

            try:
                execution_result = yield from self._execute_agent(
                    params=params,
                    previous_critique=previous_critique,
                    previous_output=previous_output
                )

                final_output = execution_result["output"]
                metadata = execution_result["metadata"]

                # Accumulate metadata
                total_metadata.total_tokens += metadata.total_tokens
                total_metadata.total_price += metadata.total_price
                total_metadata.latency += metadata.latency
                total_metadata.currency = metadata.currency or total_metadata.currency

                yield self.create_log_message(
                    label=f"Attempt {attempt_number} Complete",
                    data={"output_length": len(final_output)},
                    status=ToolInvokeMessage.LogMessage.LogStatus.SUCCESS
                )

            except Exception as e:
                logger.error(f"Execution attempt {attempt_number} failed: {e}")
                yield self.create_log_message(
                    label=f"Attempt {attempt_number} Failed",
                    data={"error": str(e)},
                    status=ToolInvokeMessage.LogMessage.LogStatus.ERROR
                )

                if best_output is not None:
                    # A later attempt failed, but an earlier output was
                    # already evaluated: return it instead of discarding it
                    # behind a bare error message.
                    logger.info("Returning the best-scoring output after execution failure")
                    final_output = best_output
                    final_score = best_score
                    stopped_reason = "execution_error"
                    break

                if refinement_count >= params.max_refinements:
                    yield self.create_text_message(f"Error: Execution failed - {str(e)}")
                    return

                refinement_count += 1
                continue

            # === EVALUATION PHASE ===
            # Every successful attempt is evaluated, including the last one, so
            # the best-scoring output can be returned when the budget runs out.
            # The exception is max_refinements=0: with a single attempt there
            # is nothing to refine and no selection to make.
            if params.max_refinements == 0:
                stopped_reason = "max_refinements"
                break

            yield self.create_log_message(
                label="Evaluating Output Quality",
                data={},
                status=ToolInvokeMessage.LogMessage.LogStatus.START
            )

            try:
                judge_started_at = time.perf_counter()
                evaluation = self._evaluate_output(
                    params=params,
                    output=final_output
                )
                judge_metadata.latency += time.perf_counter() - judge_started_at
                # The judge may be billed independently, so its usage is
                # accumulated separately instead of being dropped.
                self._accumulate_usage(judge_metadata, evaluation.usage)

                if evaluation.error:
                    judge_error = evaluation.error
                    logger.error(f"Evaluation failed: {judge_error}")
                    yield self.create_log_message(
                        label="Judge Error",
                        data={"error": judge_error, "raw": evaluation.raw_text or ""},
                        status=ToolInvokeMessage.LogMessage.LogStatus.ERROR
                    )
                    # Never refine blind on a failed evaluation: return the
                    # best validly evaluated output, or the current output
                    # marked as unevaluated when there is none yet.
                    final_output = best_output if best_output is not None else final_output
                    final_score = best_score
                    stopped_reason = "judge_error"
                    break

                if best_score is None or evaluation.score > best_score:
                    best_score = evaluation.score
                    best_output = final_output

                if evaluation.score >= SCORE_THRESHOLD:
                    yield self.create_log_message(
                        label="Quality Check: PASS",
                        data={"score": evaluation.score},
                        status=ToolInvokeMessage.LogMessage.LogStatus.SUCCESS
                    )
                    logger.info(f"Output satisfactory (score: {evaluation.score})")
                    final_score = evaluation.score
                    stopped_reason = "threshold"
                    break
                else:
                    yield self.create_log_message(
                        label="Quality Check: NEEDS IMPROVEMENT",
                        data={
                            "score": evaluation.score,
                            "issues": evaluation.issues
                        },
                        status=ToolInvokeMessage.LogMessage.LogStatus.SUCCESS
                    )
                    logger.info(f"Output needs improvement: {evaluation.issues}")
                    if refinement_count >= params.max_refinements:
                        logger.info("Max refinements reached, returning the best-scoring output")
                        final_output = best_output if best_output is not None else final_output
                        final_score = best_score
                        stopped_reason = "max_refinements"
                        break
                    previous_critique = evaluation.issues
                    previous_output = final_output
                    refinement_count += 1

            except Exception as e:
                logger.error(f"Evaluation failed: {e}")
                yield self.create_log_message(
                    label="Evaluation Failed",
                    data={"error": str(e)},
                    status=ToolInvokeMessage.LogMessage.LogStatus.ERROR
                )
                final_output = best_output if best_output is not None else final_output
                final_score = best_score
                stopped_reason = "judge_error"
                break

        # === FINAL OUTPUT ===
        yield self.create_text_message(final_output)

        # Prices are only summed into a single total when both roles report
        # the same currency; mixing currencies would produce a meaningless
        # number. Per-role prices/currencies are always reported.
        same_currency = (
            not total_metadata.currency
            or not judge_metadata.currency
            or total_metadata.currency == judge_metadata.currency
        )
        yield self.create_json_message({
            "refinement_count": refinement_count,
            "total_attempts": refinement_count + 1,
            "total_tokens": total_metadata.total_tokens + judge_metadata.total_tokens,
            "total_price": (
                total_metadata.total_price + judge_metadata.total_price
                if same_currency
                else total_metadata.total_price
            ),
            "total_latency": total_metadata.latency + judge_metadata.latency,
            "best_score": best_score,
            "final_score": final_score,
            "stopped_reason": stopped_reason,
            "agent_price": total_metadata.total_price,
            "agent_currency": total_metadata.currency,
            "judge_price": judge_metadata.total_price,
            "judge_currency": judge_metadata.currency,
            "judge_tokens": judge_metadata.total_tokens,
            "judge_latency": judge_metadata.latency
        })

    def _execute_agent(
        self,
        params: SelfRefineParams,
        previous_critique: Optional[str],
        previous_output: str | None = None
    ) -> Generator[AgentInvokeMessage, None, dict[str, Any]]:
        """Execute agent task with optional refinement context"""

        # Build system prompt. Tools reach the model through the tools
        # parameter of the LLM call (see _init_prompt_tools below); the full
        # tool entities are never serialized into the prompt, which would
        # leak credential ids and configured runtime values and repeat every
        # tool schema on every attempt.
        if previous_critique:
            system_prompt = _render_template(
                SELF_REFINE_TEMPLATES["refinement_execution"],
                {
                    "instruction": params.instruction,
                    "critique": _escape_delimiters(previous_critique),
                    "previous_output": _escape_delimiters(previous_output or ""),
                },
            )
        else:
            system_prompt = _render_template(
                SELF_REFINE_TEMPLATES["execution_system"],
                {"instruction": params.instruction},
            )

        # Build prompt messages
        prompt_messages: list[PromptMessage] = [
            SystemPromptMessage(content=system_prompt)
        ]

        # Add context if available
        if params.context:
            context_text = "\n\n[Context]\n"
            for ctx in params.context:
                context_text += f"- {ctx.title}: {ctx.content}\n"
            prompt_messages.append(UserPromptMessage(content=context_text))

        # Add history if available
        if params.model.history_prompt_messages:
            prompt_messages.extend(params.model.history_prompt_messages)

        prompt_messages.append(UserPromptMessage(content=params.query))

        # Prepare model config
        model_config = LLMModelConfig(**params.model.model_dump(mode="json"))

        # Check if streaming is supported
        stream = (
            ModelFeature.STREAM_TOOL_CALL in params.model.entity.features
            if params.model.entity and params.model.entity.features
            else False
        )

        # Prepare tools
        prompt_tools = self._init_prompt_tools(params.tools)
        has_tools = bool(params.tools)

        # One execution attempt is itself a loop: the model may call tools, read
        # the observations and then continue. `maximum_iterations` bounds the
        # number of model calls so a model that keeps calling tools cannot spin
        # forever.
        max_rounds = max(1, params.maximum_iterations) if has_tools else 1
        metadata = ExecutionMetadata()
        final_output = ""
        observations: list[str] = []
        started_at = time.perf_counter()

        for round_number in range(1, max_rounds + 1):
            yield self.create_log_message(
                label=f"Invoking {params.model.model}",
                data={"round": round_number},
                status=ToolInvokeMessage.LogMessage.LogStatus.START
            )

            try:
                chunks = self.session.model.llm.invoke(
                    model_config=model_config,
                    prompt_messages=prompt_messages,
                    stream=stream,
                    tools=prompt_tools,
                    stop=[]
                )

                response_text, tool_calls, usage = self._collect_response(chunks, stream)

            except Exception as e:
                logger.error(f"LLM invocation failed: {e}")
                raise

            self._accumulate_usage(metadata, usage)

            yield self.create_log_message(
                label=f"{params.model.model} Response",
                data={
                    "response": response_text[:200] + "..." if len(response_text) > 200 else response_text,
                    "tool_calls": len(tool_calls)
                },
                status=ToolInvokeMessage.LogMessage.LogStatus.SUCCESS
            )

            if response_text:
                final_output = response_text

            if not tool_calls or not has_tools:
                break

            # Same rule as the official cot_agent: on the last of several rounds
            # there is no round left to consume the observations, so stop instead
            # of running tools whose results would be discarded.
            if round_number == max_rounds and max_rounds > 1:
                logger.warning(f"Hit maximum_iterations={max_rounds} with tool calls still pending")
                yield self.create_log_message(
                    label="Maximum Iterations Reached",
                    data={"maximum_iterations": max_rounds},
                    status=ToolInvokeMessage.LogMessage.LogStatus.ERROR
                )
                break

            # Record what the model asked for, then hand the observations back to
            # it. Without this the model never sees any tool output.
            prompt_messages.append(
                AssistantPromptMessage(
                    content=response_text,
                    tool_calls=[
                        AssistantPromptMessage.ToolCall(
                            id=call_id,
                            type="function",
                            function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                name=tool_name,
                                arguments=json.dumps(tool_params, ensure_ascii=False)
                            )
                        )
                        for call_id, tool_name, tool_params in tool_calls
                    ]
                )
            )

            observations = yield from self._execute_tools(
                tool_calls=tool_calls,
                tools=params.tools or []
            )

            for (call_id, tool_name, _), observation in zip(tool_calls, observations):
                prompt_messages.append(
                    ToolPromptMessage(
                        content=observation,
                        tool_call_id=call_id,
                        name=tool_name
                    )
                )

        # With maximum_iterations=1 the model never gets a round to summarise the
        # observations, so surface them rather than returning an empty answer.
        if not final_output and observations:
            final_output = "\n".join(observations)

        metadata.latency = time.perf_counter() - started_at

        return {
            "output": final_output,
            "metadata": metadata
        }

    def _collect_response(
        self,
        chunks: Generator[LLMResultChunk, None, None] | LLMResult,
        stream: bool
    ) -> tuple[str, list[tuple[str, str, dict[str, Any]]], Optional[LLMUsage]]:
        """Collect text, tool calls and usage from a streaming or blocking result"""

        response_text = ""
        tool_calls: list[tuple[str, str, dict[str, Any]]] = []
        usage: Optional[LLMUsage] = None

        if stream and isinstance(chunks, Generator):
            for chunk in chunks:
                if chunk.delta and chunk.delta.message and chunk.delta.message.content:
                    response_text += chunk.delta.message.get_text_content()

                if chunk.delta and chunk.delta.message and chunk.delta.message.tool_calls:
                    tool_calls.extend(self._parse_tool_calls(chunk.delta.message.tool_calls))

                if chunk.delta and chunk.delta.usage:
                    usage = chunk.delta.usage
        else:
            result = chunks if isinstance(chunks, LLMResult) else next(chunks)
            if result.message and result.message.content:
                response_text = result.message.get_text_content()

            if result.message and result.message.tool_calls:
                tool_calls.extend(self._parse_tool_calls(result.message.tool_calls))

            usage = result.usage

        return response_text, tool_calls, usage

    @staticmethod
    def _parse_tool_calls(
        raw_tool_calls: list[AssistantPromptMessage.ToolCall]
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """Flatten SDK tool calls into (call_id, tool_name, parameters) tuples."""

        parsed: list[tuple[str, str, dict[str, Any]]] = []
        for tool_call in raw_tool_calls:
            if not tool_call.function:
                continue

            arguments = tool_call.function.arguments
            if not arguments:
                args: dict[str, Any] = {}
            else:
                try:
                    args = json.loads(arguments)
                except json.JSONDecodeError as e:
                    raise ValueError(
                        f"Failed to parse tool-call arguments for tool "
                        f"'{tool_call.function.name}' as JSON (error at position {e.pos}). "
                        f"This often happens when the model's output is truncated "
                        f"or malformed mid-generation."
                    ) from e
                if not isinstance(args, dict):
                    raise ValueError(
                        f"Tool-call arguments for tool '{tool_call.function.name}' "
                        f"must be a JSON object, got {type(args).__name__}."
                    )

            parsed.append((tool_call.id or "", tool_call.function.name, args))

        return parsed

    @staticmethod
    def _accumulate_usage(metadata: ExecutionMetadata, usage: Optional[LLMUsage]) -> None:
        """Add one round of usage into the attempt totals"""

        round_usage = ExecutionMetadata.from_llm_usage(usage)
        metadata.total_tokens += round_usage.total_tokens
        metadata.prompt_tokens += round_usage.prompt_tokens
        metadata.completion_tokens += round_usage.completion_tokens
        metadata.total_price += round_usage.total_price
        metadata.currency = round_usage.currency or metadata.currency

    def _execute_tools(
        self,
        tool_calls: list[tuple[str, str, dict[str, Any]]],
        tools: list[ToolEntity]
    ) -> Generator[AgentInvokeMessage, None, list[str]]:
        """Execute tool calls and return one observation per call, in call order.

        The caller relies on the positional pairing with `tool_calls`, so every
        call contributes exactly one entry - failures included.
        """

        tool_instances = {tool.identity.name: tool for tool in tools}
        results = []

        for _tool_call_id, tool_name, tool_params in tool_calls:
            if tool_name not in tool_instances:
                logger.warning(f"Tool {tool_name} not found")
                results.append("Tool not found")
                continue

            tool = tool_instances[tool_name]

            yield self.create_log_message(
                label=f"Executing Tool: {tool_name}",
                data={"parameters": json.dumps(tool_params, ensure_ascii=False)[:200]},
                status=ToolInvokeMessage.LogMessage.LogStatus.START
            )

            try:
                tool_result = self.session.tool.invoke(
                    provider_type=tool.provider_type,
                    provider=tool.identity.provider,
                    tool_name=tool_name,
                    parameters={**tool.runtime_parameters, **tool_params},
                    credential_id=tool.credential_id
                )

                result_text = ""
                for message in tool_result:
                    if isinstance(message.message, ToolInvokeMessage.TextMessage):
                        result_text += message.message.text
                    elif isinstance(message.message, ToolInvokeMessage.JsonMessage):
                        result_text += json.dumps(message.message.json_object, ensure_ascii=False)

                results.append(result_text or "The tool returned no textual output.")

                yield self.create_log_message(
                    label=f"Tool {tool_name} Complete",
                    data={"result": result_text[:100] + "..." if len(result_text) > 100 else result_text},
                    status=ToolInvokeMessage.LogMessage.LogStatus.SUCCESS
                )

            except Exception as e:
                logger.error(f"Tool {tool_name} failed: {e}")
                results.append(f"Error - {str(e)}")

                yield self.create_log_message(
                    label=f"Tool {tool_name} Failed",
                    data={"error": str(e)},
                    status=ToolInvokeMessage.LogMessage.LogStatus.ERROR
                )

        return results

    @staticmethod
    def _parse_evaluation_json(eval_text: str) -> dict[str, Any] | None:
        """Extract the evaluation JSON from a judge response.

        Reasoning models often embed their thoughts in think blocks that may
        themselves contain braces, so the naive first-{ to last-} slice can
        pick up invalid text. Strip thinking blocks first, then prefer a
        JSON code fence — labelled ones first, then any fence — trying every
        candidate before falling back to the brace slice.
        """
        stripped = _THINK_PATTERN.sub("", eval_text)

        for label in (r"```json\s*", r"```\s*"):
            for match in re.finditer(label + r"(\{.*?\})\s*```", stripped, flags=re.DOTALL):
                try:
                    data = json.loads(match.group(1))
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict):
                    return data

        json_start = stripped.find("{")
        json_end = stripped.rfind("}") + 1
        if json_start < 0 or json_end <= json_start:
            return None

        try:
            data = json.loads(stripped[json_start : json_end])
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def _evaluate_output(
        self,
        params: SelfRefineParams,
        output: str
    ) -> EvaluationResult:
        """Evaluate output quality using LLM as judge.

        The call streams and is collected chunk-by-chunk: with ``stream=False``
        the plugin SDK only accumulates ``str`` content and silently drops
        list content, so judges on providers answering with content blocks
        (e.g. Gemini) came back empty. ``_collect_response`` handles both.

        Every failure mode is reported through ``EvaluationResult.error``
        instead of a fabricated verdict, so the caller can stop refining
        instead of iterating on a generic fallback critique.
        """

        context_text = "\n".join(
            f"- {ctx.title}: {ctx.content}" for ctx in (params.context or [])
        ) or "(none)"

        prompt_messages: list[PromptMessage] = [
            SystemPromptMessage(
                content=_render_template(SELF_REFINE_TEMPLATES["evaluation_system"], {})
            ),
            UserPromptMessage(
                content=_render_template(
                    SELF_REFINE_TEMPLATES["evaluation"],
                    {
                        "instruction": params.instruction,
                        "context": context_text,
                        "query": params.query,
                        "output": _escape_delimiters(output),
                    },
                )
            ),
        ]

        model_config = LLMModelConfig(**params.model.model_dump(mode="json"))

        try:
            result = self.session.model.llm.invoke(
                model_config=model_config,
                prompt_messages=prompt_messages,
                stream=True,
                tools=[],
                stop=[]
            )

            eval_text, _, usage = self._collect_response(result, stream=True)

        except Exception as e:
            logger.error(f"Evaluation LLM call failed: {e}")
            return EvaluationResult(
                error=f"Judge LLM call failed: {type(e).__name__}: {e}"
            )

        if not eval_text or not eval_text.strip():
            return EvaluationResult(
                usage=usage,
                error="Judge returned an empty response",
            )

        eval_data = self._parse_evaluation_json(eval_text)
        if eval_data is None:
            logger.warning("Failed to parse evaluation JSON")
            return EvaluationResult(
                usage=usage,
                error="Judge response was not valid JSON",
                raw_text=eval_text[:300],
            )

        def _schema_error(detail: str) -> EvaluationResult:
            logger.warning(f"Judge response schema invalid: {detail}")
            return EvaluationResult(
                usage=usage,
                error=f"Judge response schema was invalid ({detail})",
                raw_text=eval_text[:300],
            )

        # Tolerant score handling: numeric strings coerce, booleans (an int
        # subclass in Python) and non-numerics are rejected, and out-of-range
        # values are errors rather than being clamped into a passing score.
        # A missing score is an error too: defaulting it to 0 would invent a
        # verdict the judge never gave and let the loop refine on it.
        if "score" not in eval_data:
            return _schema_error("missing score")
        score_raw = eval_data.get("score", 0)
        if isinstance(score_raw, bool) or score_raw is None:
            return _schema_error("expected numeric score, got bool/null")
        if isinstance(score_raw, str):
            try:
                score_value = float(score_raw)
            except ValueError:
                return _schema_error("expected numeric score, got non-numeric string")
        elif isinstance(score_raw, (int, float)):
            score_value = float(score_raw)
        else:
            return _schema_error(f"expected numeric score, got {type(score_raw).__name__}")
        if not 0 <= score_value <= 100:
            return _schema_error(f"score {score_value} out of range 0-100")
        score = int(score_value)

        issues_raw = eval_data.get("issues", "")
        if isinstance(issues_raw, list):
            issues = "\n".join(str(item) for item in issues_raw)
        elif isinstance(issues_raw, str):
            issues = issues_raw
        elif issues_raw is None:
            issues = ""
        else:
            issues = str(issues_raw)

        if score < SCORE_THRESHOLD and not issues.strip():
            return _schema_error("empty issues with score below threshold")

        satisfactory_raw = eval_data.get("is_satisfactory")
        is_satisfactory = (
            satisfactory_raw
            if isinstance(satisfactory_raw, bool)
            else score >= SCORE_THRESHOLD
        )

        return EvaluationResult(
            is_satisfactory=is_satisfactory,
            issues=issues,
            score=score,
            usage=usage,
        )
