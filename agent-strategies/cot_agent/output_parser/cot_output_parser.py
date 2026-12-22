import json
from collections.abc import Generator
from enum import Enum
from typing import Union

from dify_plugin.entities.model.llm import LLMResultChunk
from dify_plugin.interfaces.agent import AgentScratchpadUnit

PREFIX_DELIMITERS = frozenset({"\n", "\t", "\r", " ", "", "}", "]"})
# Tags injected by Gemini when include_thoughts=True; stripped so ReAct sees only Thought:/Action:/FinalAnswer:
THINK_START = "<think>"
THINK_END = "</think>"

# Keys that may carry the tool name, checked in priority order.
ACTION_NAME_KEYS = ("action", "tool", "tool_name", "name", "function")
# Keys that may carry the tool input, checked in priority order.
ACTION_INPUT_KEYS = ("action_input", "tool_input", "input", "arguments", "parameters", "args")
# Keys that are never the tool name or input (metadata the model may include).
IGNORED_KEYS = frozenset({"thought", "reasoning", "id", "type"})
# Single-key wrappers some models use around the whole payload, e.g. {"tool_call": {...}}.
WRAPPER_KEYS = frozenset({"tool_call", "tool_calling", "tool_calls", "function"})
# Keys that mark a JSON blob as an attempted Action (tool-call shape).
ACTION_ISH_KEYS = frozenset(
    {
        *ACTION_NAME_KEYS,
        *ACTION_INPUT_KEYS,
        *WRAPPER_KEYS,
    }
)


def _is_action_shaped(blob: str) -> bool:
    """True when a JSON blob looks like an attempted Action.

    Used to flag only genuine parse failures (a tool-call attempt that could
    not be turned into an Action) and not innocent JSON such as citations,
    markdown links, or arbitrary objects the model puts inside a thought.
    """
    try:
        payload = json.loads(blob, strict=False)
    except (TypeError, ValueError):
        # Unparseable (e.g. truncated) JSON: fall back to a key-name scan so
        # a cut-off action attempt is still surfaced as a failure.
        lowered = blob.lower()
        return any(f'"{key}"' in lowered for key in ACTION_ISH_KEYS)
    if not isinstance(payload, dict):
        return False
    return any(str(key).lower() in ACTION_ISH_KEYS for key in payload)


def is_final_action(name: str | None) -> bool:
    """True when a tool name is a final-answer marker.

    Accepts the spellings seen in the wild: "Final Answer" (canonical, also
    what the SDK ``AgentScratchpadUnit.is_final()`` checks), the compact
    "FinalAnswer" and the underscore "final_answer" JSON action names.
    """
    return (name or "").strip().lower().replace("_", "").replace(" ", "") == "finalanswer"


def _extract_action(payload: dict) -> "AgentScratchpadUnit.Action | None":
    """Extract a canonical Action from a flat dict, or None when it is not one."""
    lowered = {key.lower(): value for key, value in payload.items()}
    action_name = None
    for key in ACTION_NAME_KEYS:
        # non-string values (e.g. an OpenAI-style nested "function" dict) are
        # skipped so a following known key can still provide the name
        if isinstance(lowered.get(key), str):
            action_name = lowered[key]
            break
    if action_name is None and any("input" in key for key in lowered):
        # Legacy fallback: when no known name key is present, a remaining
        # string-valued key may carry the tool name - but only if the payload
        # also carries an input-like key, so arbitrary JSON blobs inside a
        # thought are not misread as tool calls.
        for key, value in payload.items():
            lowered_key = key.lower()
            if "input" in lowered_key or lowered_key in IGNORED_KEYS:
                continue
            if isinstance(value, str) and value.strip():
                action_name = value
                break
    if not isinstance(action_name, str) or not action_name.strip():
        return None

    action_input = None
    for key in ACTION_INPUT_KEYS:
        if key in lowered:
            action_input = lowered[key]
            break
    if action_input is None:
        for key, value in payload.items():
            if "input" in key.lower():
                action_input = value
                break
    if action_input is None:
        # Tools without parameters may legitimately omit the input.
        action_input = {}
    elif not isinstance(action_input, (dict, str)):
        # Malformed input (e.g. an array or a scalar) must never raise out of
        # the parser; keep it as a JSON string so the strategy can still
        # surface the failure (strategy-side policy is a follow-up).
        try:
            action_input = json.dumps(action_input)
        except (TypeError, ValueError):
            action_input = "{}"
    return AgentScratchpadUnit.Action(action_name=action_name.strip(), action_input=action_input)


def parse_action(json_str: str) -> "AgentScratchpadUnit.Action | None":
    """Parse a JSON blob into an Action, or return None when it is not one.

    Returns None (instead of the raw string, as the previous in-place
    heuristic did) so the caller can distinguish a parse failure from a
    valid action and surface it instead of silently ending the round.
    """
    try:
        payload = json.loads(json_str, strict=False)
    except (TypeError, ValueError):
        return None
    # cohere always returns a list
    if isinstance(payload, list):
        if len(payload) != 1:
            return None
        payload = payload[0]
    if not isinstance(payload, dict):
        return None
    # Unwrap recognized single-key wrappers, e.g. {"tool_call": {...}}.
    if len(payload) == 1:
        key, value = next(iter(payload.items()))
        if key.lower() in WRAPPER_KEYS and isinstance(value, (dict, list)):
            if isinstance(value, list):
                if len(value) != 1:
                    return None
                value = value[0]
            if not isinstance(value, dict):
                return None
            payload = value
    # Unwrap OpenAI-style function envelopes, e.g.
    # {"function": {"name": "tool", "arguments": {...}}} (optionally alongside
    # a "type": "function" key). Explicit canonical name keys (action, tool,
    # tool_name, name) take precedence over the envelope, and a "function"
    # value that is not a dict with a string "name" leaves the payload
    # untouched.
    lowered = {key.lower(): value for key, value in payload.items()}
    has_explicit_name = any(isinstance(lowered.get(key), str) for key in ACTION_NAME_KEYS)
    if not has_explicit_name:
        function = lowered.get("function")
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            arguments = function.get("arguments")
            if arguments is None:
                arguments = function.get("input")
            if arguments is None:
                arguments = {}
            payload = {"action": function["name"], "action_input": arguments}
    return _extract_action(payload)


# Maximum number of trailing characters that could still be the start of a
# (split) think tag at a chunk boundary: longest tag length minus one.
_MAX_PARTIAL_TAG = max(len(THINK_START), len(THINK_END)) - 1


def _partial_tag_suffix(text: str) -> int:
    """Length of the longest suffix of text that is a prefix of a think tag.

    Used to hold back a chunk tail that may complete into a think tag on the
    next chunk, so tags split across stream chunks are still stripped.
    """
    limit = min(_MAX_PARTIAL_TAG, len(text))
    for length in range(limit, 0, -1):
        suffix = text[-length:]
        if THINK_START.startswith(suffix) or THINK_END.startswith(suffix):
            return length
    return 0


class ReactState(Enum):
    THINKING = ("Thought:", "THINKING")
    ANSWER = ("FinalAnswer:", "ANSWER")

    def __init__(self, prefix: str, state: str):
        self.prefix = prefix
        self.prefix_lower = prefix.lower()
        self.state = state


_TEXT_PREFIXES = (ReactState.THINKING.prefix_lower, ReactState.ANSWER.prefix_lower)
_ACTION_PREFIXES = ("action:", "action input:", "action_input:")
_ALL_PREFIXES = _TEXT_PREFIXES + _ACTION_PREFIXES


def _marker_prefix(text: str, previous: str, action_position: bool) -> str:
    """Return the matching full or partial marker, keeping the buffer bounded."""
    if previous not in PREFIX_DELIMITERS:
        return ""
    markers = _ALL_PREFIXES if action_position or previous == "\t" else _TEXT_PREFIXES
    candidate = text.lower()
    return candidate if any(marker.startswith(candidate) for marker in markers) else ""


class ReactChunk:
    def __init__(self, state: ReactState, content: str, parse_failed: bool = False):
        self.state = state
        self.content = content
        # True when a JSON blob was captured but could not be parsed as an
        # Action, so the strategy can surface the failure instead of ending
        # the round silently (see issue #3699).
        self.parse_failed = parse_failed


class CotAgentOutputParser:
    @classmethod
    def handle_react_stream_output(
        cls, llm_response: Generator[LLMResultChunk, None, None], usage_dict: dict
    ) -> Generator[Union[ReactChunk, AgentScratchpadUnit.Action], None, None]:
        cur_state = ReactState.THINKING
        last_character = ""
        prefix = ""
        action_position = True
        pending_action_json = False
        json_cache = ""
        json_stack: list[str] = []
        json_in_string = False
        json_escape = False

        def emit_json_blob(blob: str) -> ReactChunk | AgentScratchpadUnit.Action:
            # Inline examples and final answers are text, even if they name a real tool.
            if cur_state is ReactState.ANSWER or not action_position:
                return ReactChunk(cur_state, blob)

            action = parse_action(blob)
            if action is not None:
                return action
            return ReactChunk(
                cur_state, blob, parse_failed=pending_action_json or _is_action_shaped(blob)
            )

        _in_think = False
        _think_buf = ""
        _think_depth = 0
        for response in llm_response:
            if response.delta.usage:
                usage_dict["usage"] = response.delta.usage
            raw = response.delta.message.content
            if isinstance(raw, str):
                response_content = raw
            elif isinstance(raw, list):
                # Plugins (e.g. Gemini) send content as list; some items may be non-text (e.g. image)
                parts = [
                    s
                    for c in raw
                    if isinstance(s := (getattr(c, "data", None) or getattr(c, "text", None)), str)
                ]
                response_content = "".join(parts)
            else:
                continue
            if not response_content:
                continue
            # When include_thoughts=True, Gemini injects think tags around
            # model reasoning; strip them across chunks so the ReAct parser
            # only sees Thought:/Action:/FinalAnswer: from the model reply.
            # Nested tags are supported via a depth counter, and a chunk tail
            # that could still be the start of a tag is held back in
            # _think_buf until the next chunk, so tags split across chunks
            # are stripped as well.
            buf = _think_buf + response_content
            _think_buf = ""
            out = []
            i = 0
            while i < len(buf):
                if _in_think:
                    end_j = buf.find(THINK_END, i)
                    start_j = buf.find(THINK_START, i)
                    if end_j == -1 and start_j == -1:
                        _think_buf = buf[i:]
                        break
                    if start_j != -1 and (end_j == -1 or start_j < end_j):
                        _think_depth += 1
                        i = start_j + len(THINK_START)
                    else:
                        j = end_j
                        _think_depth -= 1
                        if _think_depth <= 0:
                            _in_think = False
                            _think_depth = 0
                        i = j + len(THINK_END)
                else:
                    j = buf.find(THINK_START, i)
                    if j == -1:
                        hold = _partial_tag_suffix(buf[i:])
                        out.append(buf[i : len(buf) - hold])
                        _think_buf = buf[len(buf) - hold :]
                        break
                    out.append(buf[i:j])
                    _in_think = True
                    _think_depth = 1
                    i = j + len(THINK_START)
            response_content = "".join(out)
            if not response_content:
                continue

            for delta in response_content:
                if json_stack:
                    json_cache += delta
                    if json_in_string:
                        if json_escape:
                            json_escape = False
                        elif delta == "\\":
                            json_escape = True
                        elif delta == '"':
                            json_in_string = False
                    elif delta == '"':
                        json_in_string = True
                    elif delta in "{[":
                        json_stack.append("}" if delta == "{" else "]")
                    elif delta == json_stack[-1]:
                        json_stack.pop()
                        if not json_stack:
                            yield emit_json_blob(json_cache)
                            json_cache = ""
                            pending_action_json = False
                            last_character = delta
                    continue

                if cur_state is ReactState.THINKING:
                    marker = _marker_prefix(prefix + delta, last_character, action_position)
                    if prefix and not marker:
                        # A partial marker can end at a word boundary, e.g.
                        # "Action FinalAnswer:". Reconsider the current character.
                        yield ReactChunk(cur_state, prefix)
                        last_character = prefix[-1]
                        prefix = ""
                        action_position = False
                        pending_action_json = False
                        marker = _marker_prefix(delta, last_character, action_position)
                    if marker:
                        prefix += delta
                        if marker not in _ALL_PREFIXES:
                            continue
                        pending_action_json = marker in _ACTION_PREFIXES
                        action_position = pending_action_json
                        if marker == ReactState.ANSWER.prefix_lower:
                            cur_state = ReactState.ANSWER
                        elif marker == "action_input:":
                            # Keep the legacy free-text label in diagnostics (#3699).
                            yield ReactChunk(cur_state, prefix)
                        prefix = ""
                        last_character = delta
                        continue

                if delta in "{[":
                    json_cache = delta
                    json_stack.append("}" if delta == "{" else "]")
                    continue

                # Adjacent roots keep their original position (#3705). Whitespace
                # after a citation like "[1] " must not start a new action.
                if delta in "\r\n":
                    action_position = True
                elif not delta.isspace() or last_character in {"}", "]"}:
                    action_position = False
                    pending_action_json = False
                last_character = delta
                yield ReactChunk(cur_state, delta)

        if json_cache:
            yield emit_json_blob(json_cache)
        if prefix:
            yield ReactChunk(cur_state, prefix)

        # Flush the chunk tail held back as a possible partial think tag.
        # (If the stream ended inside an unclosed think block, the buffered
        # content is still dropped, as before.)
        if _think_buf and not _in_think:
            yield ReactChunk(cur_state, _think_buf)
            _think_buf = ""
