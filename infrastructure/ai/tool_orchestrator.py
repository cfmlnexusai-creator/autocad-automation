"""The bounded planning loop that connects OpenAI to the MCP server.

MCP tool schemas are converted into OpenAI function definitions, so the model
plans against whatever the server exposes. Only tools on the planning-safe
allow-list are offered: nothing the model can call during planning is able to
modify a drawing.

The loop is bounded on purpose -- a confused model costs money and time, so it
gets a fixed budget of tool calls and must finish inside it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from domain.exceptions import ToolOrchestrationError
from infrastructure.ai.openai_client import OpenAIClient
from infrastructure.logging.setup import get_logger
from infrastructure.mcp.client import McpStdioClient, McpTool

log = get_logger("ai.orchestrator")

#: Tool results longer than this are truncated before going back to the model.
MAX_RESULT_CHARS = 30_000
#: Calling the same CALCULATION tool more often than this means the model is
#: doing per-entity work the engine should be doing. The guard is deliberately
#: limited to stateless calculators: a data tool is legitimately retried after
#: a rejected argument, and blocking that just breaks the job.
REPEAT_LIMIT = 4
RATE_LIMITED_PREFIXES = ("calculate_",)


@dataclass
class ToolTrace:
    """Everything the model asked for and got back, saved for debugging."""

    entries: list[dict[str, Any]] = field(default_factory=list)

    def record(self, name: str, arguments: dict, result: Any, ms: int, truncated: bool) -> None:
        self.entries.append(
            {
                "sequence": len(self.entries) + 1,
                "tool": name,
                "arguments": arguments,
                "result_preview": _preview(result),
                "result_truncated": truncated,
                "duration_ms": ms,
            }
        )

    def as_list(self) -> list[dict[str, Any]]:
        return self.entries


def _preview(result: Any, limit: int = 1200) -> Any:
    text = json.dumps(result, default=str)
    return result if len(text) <= limit else {"preview": text[:limit] + "..."}


#: Tool definitions are resent on every turn of a planning session, so a long
#: docstring is paid for once per turn, not once per job.
MAX_TOOL_DESCRIPTION = 360


def _trim(description: str, limit: int = MAX_TOOL_DESCRIPTION) -> str:
    """Keep the leading sentences that fit; never cut mid-sentence."""
    text = " ".join(description.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    stop = cut.rfind(". ")
    return (cut[: stop + 1] if stop > limit // 2 else cut).strip()


def mcp_tools_to_openai(
    tools: list[McpTool], allowed: frozenset[str], compact: bool = True
) -> list[dict[str, Any]]:
    """Convert MCP tool schemas into OpenAI function definitions."""
    definitions = []
    for tool in tools:
        if tool.name not in allowed:
            continue
        schema = dict(tool.input_schema or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        description = _trim(tool.description) if compact else tool.description[:1024]
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": description,
                    "parameters": _sanitise_schema(schema, compact=compact),
                },
            }
        )
    return definitions


#: Dropped from tool parameter schemas when compacting -- they document, they
#: do not constrain. Parameter descriptions are kept: they are what tells the
#: model how to fill a field it has never seen.
_SCHEMA_NOISE = {"title", "examples"}


def _sanitise_schema(schema: Any, compact: bool = True) -> Any:
    """OpenAI rejects a few JSON Schema keywords Pydantic emits."""
    if isinstance(schema, dict):
        out = {}
        for key, value in schema.items():
            if key in ("$defs", "definitions"):
                out[key] = {k: _sanitise_schema(v, compact) for k, v in value.items()}
            elif key == "oneOf":
                out["anyOf"] = [_sanitise_schema(v, compact) for v in value]
            elif key == "discriminator":
                continue
            elif compact and key in _SCHEMA_NOISE:
                continue
            else:
                out[key] = _sanitise_schema(value, compact)
        return out
    if isinstance(schema, list):
        return [_sanitise_schema(v, compact) for v in schema]
    return schema


class ToolOrchestrator:
    """Runs the model/tool conversation until a terminal tool is called."""

    def __init__(
        self,
        client: OpenAIClient,
        mcp: McpStdioClient,
        allowed_tools: frozenset[str],
        max_tool_calls: int = 24,
    ) -> None:
        self.client = client
        self.mcp = mcp
        self.allowed = allowed_tools
        self.max_tool_calls = max_tool_calls
        self.trace = ToolTrace()
        self._blocked: dict[str, int] = {}

    def _repeats(self, name: str) -> int:
        return sum(1 for entry in self.trace.entries if entry["tool"] == name)

    @staticmethod
    def _rate_limited(name: str) -> bool:
        return name.startswith(RATE_LIMITED_PREFIXES)

    def run(
        self,
        messages: list[dict[str, Any]],
        terminal_tools: dict[str, Callable[[dict], tuple[bool, Any]]],
        extra_tool_defs: list[dict[str, Any]] | None = None,
    ) -> tuple[str, Any, list[dict[str, Any]]]:
        """Drive the conversation.

        ``terminal_tools`` maps a tool name to a handler returning
        ``(finished, payload)``. When a handler reports finished, the loop stops
        and returns its payload; when it does not, the payload is fed back to
        the model as the tool's result and the conversation continues -- that is
        how a rejected plan becomes a revision request.

        Returns (reason, payload, messages).
        """
        import time

        tool_defs = mcp_tools_to_openai(self.mcp.tools, self.allowed)
        tool_defs += extra_tool_defs or []
        known = {d["function"]["name"] for d in tool_defs}
        calls_made = 0
        rejected_submissions: set[str] = set()

        while calls_made < self.max_tool_calls:
            turn = self.client.chat(messages, tools=tool_defs)
            messages.append(turn.message)

            if not turn.tool_calls:
                return ("no_tool_call", turn.content, messages)

            for call in turn.tool_calls:
                name = call.function.name
                calls_made += 1
                started = time.perf_counter()

                try:
                    arguments = OpenAIClient.parse_arguments(call.function.arguments)
                except Exception as exc:
                    result: Any = {"ok": False, "error": {"message": str(exc)}}
                    arguments = {}
                else:
                    if name in terminal_tools:
                        finished, payload = terminal_tools[name](arguments)
                        ms = int((time.perf_counter() - started) * 1000)
                        self.trace.record(name, arguments, payload if finished else payload, ms, False)
                        if finished:
                            return ("submitted", payload, messages)
                        signature = json.dumps(payload, sort_keys=True, default=str)
                        if signature in rejected_submissions:
                            raise ToolOrchestrationError(
                                "The planner repeated a rejected submission without resolving "
                                "its validation errors.", details={"feedback": payload},
                            )
                        rejected_submissions.add(signature)
                        result = payload
                    elif name not in known:
                        result = {
                            "ok": False,
                            "error": {
                                "message": f"unknown tool {name!r}",
                                "available": sorted(known),
                            },
                        }
                    elif self._rate_limited(name) and self._blocked.get(name, 0) >= 2:
                        # Told twice and still repeating: stop now rather than
                        # draining the budget on a loop that will not resolve.
                        raise ToolOrchestrationError(
                            f"The planner kept calling {name} per item after being told to "
                            "stop, and never submitted a plan.",
                            details={
                                "tool": name,
                                "calls": self._repeats(name),
                                "hint": (
                                    "This usually means the geometry belongs in a "
                                    "*_from_data operation, or that draw_rectangle's two "
                                    "corners would do the job directly."
                                ),
                            },
                        )
                    elif self._rate_limited(name) and self._repeats(name) >= REPEAT_LIMIT:
                        self._blocked[name] = self._blocked.get(name, 0) + 1
                        # Repeatedly calling the same calculation tool is the
                        # signature of per-entity work. Say so rather than
                        # letting the budget drain silently.
                        result = {
                            "ok": False,
                            "error": {
                                "code": "TOOL_REPEATED",
                                "message": (
                                    f"{name} has already been called {self._repeats(name)} "
                                    "times. Stop calling it per item: if this geometry comes "
                                    "from an input file, use a *_from_data operation, which "
                                    "expands over every row by itself. Call "
                                    "submit_drawing_plan NOW -- with requires_clarification "
                                    "set to true and your questions listed, if you are stuck "
                                    "because something was never specified."
                                ),
                            },
                        }
                        log.warning("blocked repeated call to %s", name)
                    else:
                        result = self.mcp.call(name, arguments)

                ms = int((time.perf_counter() - started) * 1000)
                text = json.dumps(result, default=str)
                truncated = len(text) > MAX_RESULT_CHARS
                if truncated:
                    compact = {
                        "truncated": True,
                        "hint": "Request a single operation or a smaller input range.",
                    }
                    if isinstance(result, dict):
                        dataset = result.get("dataset")
                        if isinstance(dataset, dict):
                            compact["dataset"] = {
                                key: dataset[key] for key in ("name", "fields", "record_count")
                                if key in dataset
                            }
                        for key in ("operations", "rules", "not_implemented"):
                            if key in result:
                                compact[key] = result[key]
                    if len(json.dumps(compact)) > MAX_RESULT_CHARS:
                        compact.pop("operations", None)
                    text = json.dumps(compact)
                    log.warning("truncated result of %s (%d chars)", name, len(text))
                if name not in terminal_tools:
                    self.trace.record(name, arguments, result, ms, truncated)

                messages.append(
                    {"role": "tool", "tool_call_id": call.id, "name": name, "content": text}
                )

                if calls_made >= self.max_tool_calls:
                    break

        raise ToolOrchestrationError(
            f"The planner used its budget of {self.max_tool_calls} tool calls without "
            "producing a plan.",
            details={
                "tools_called": [e["tool"] for e in self.trace.entries],
                "hint": "Raise MAX_TOOL_CALLS, or simplify the request.",
            },
        )
