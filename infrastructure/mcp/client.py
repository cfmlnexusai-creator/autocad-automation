"""MCP client.

Connects to our own AutoCAD MCP server over stdio, discovers its tools and
their schemas, and calls them on the planner's behalf. The planner therefore
sees whatever capabilities the server exposes -- adding a tool to the server
makes it available to the AI with no change here.

The session runs on a background thread with its own event loop, so the
synchronous planning loop can call tools without the caller needing to be
async.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from domain.exceptions import McpClientError
from infrastructure.logging.setup import get_logger

log = get_logger("mcp.client")


@dataclass
class McpTool:
    name: str
    description: str
    input_schema: dict[str, Any]


class McpStdioClient:
    """Synchronous facade over an async MCP stdio session."""

    def __init__(
        self,
        command: str | None = None,
        args: list[str] | None = None,
        cwd: str | Path | None = None,
        startup_timeout_s: float = 60.0,
        env: dict[str, str] | None = None,
    ) -> None:
        root = Path(cwd) if cwd else Path(__file__).resolve().parents[2]
        self.command = command or sys.executable
        self.args = args if args is not None else [str(root / "main.py"), "mcp"]
        self.cwd = str(root)
        self.startup_timeout_s = startup_timeout_s
        self.env = env

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._session = None
        self._stop_event: asyncio.Event | None = None
        self._serve_task: concurrent.futures.Future | None = None
        self.tools: list[McpTool] = []

    # -- lifecycle --------------------------------------------------------- #

    def __enter__(self) -> "McpStdioClient":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.stop()

    def start(self) -> list[McpTool]:
        if self._session is not None:
            return self.tools

        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="mcp-client-loop", daemon=True
        )
        self._thread.start()

        # The session's async context managers must be entered and exited in
        # the SAME task -- anyio cancel scopes are task-bound -- so one
        # long-lived task owns the connection from open to close.
        ready: concurrent.futures.Future = concurrent.futures.Future()
        self._serve_task = asyncio.run_coroutine_threadsafe(self._serve(ready), self._loop)

        try:
            self.tools = ready.result(timeout=self.startup_timeout_s)
        except Exception as exc:
            self.stop()
            raise McpClientError(
                f"Could not start the MCP server: {exc}",
                details={"command": self.command, "args": self.args},
            ) from exc

        log.info("MCP server ready with %d tools", len(self.tools))
        return self.tools

    def stop(self) -> None:
        if self._loop is None:
            return
        try:
            if self._stop_event is not None:
                self._loop.call_soon_threadsafe(self._stop_event.set)
            if self._serve_task is not None:
                self._serve_task.result(timeout=20)
        except Exception as exc:  # shutdown must never mask the real error
            log.warning("MCP shutdown was untidy: %s", exc)
        finally:
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._thread:
                self._thread.join(timeout=5)
            self._loop = None
            self._thread = None
            self._session = None
            self._stop_event = None
            self._serve_task = None

    def _run(self, coro, timeout: float):
        if self._loop is None:
            raise McpClientError("MCP client is not running.")
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    # -- async internals ---------------------------------------------------- #

    async def _serve(self, ready: "concurrent.futures.Future") -> None:
        """Own the session from open to close, then wait to be told to stop."""
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        self._stop_event = asyncio.Event()
        params = StdioServerParameters(command=self.command, args=self.args, cwd=self.cwd, env=self.env)
        try:
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self._session = session
                    listed = await session.list_tools()
                    ready.set_result(
                        [
                            McpTool(
                                name=t.name,
                                description=(t.description or "").strip(),
                                input_schema=t.inputSchema
                                or {"type": "object", "properties": {}},
                            )
                            for t in listed.tools
                        ]
                    )
                    await self._stop_event.wait()
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
            else:
                log.warning("MCP session ended: %s", exc)
        finally:
            self._session = None

    async def _call(self, name: str, arguments: dict) -> Any:
        result = await self._session.call_tool(name, arguments)  # type: ignore[union-attr]
        if getattr(result, "structuredContent", None):
            payload = result.structuredContent
            # FastMCP wraps non-dict returns; unwrap the single "result" key.
            if isinstance(payload, dict) and set(payload) == {"result"}:
                return payload["result"]
            return payload
        for block in result.content or []:
            text = getattr(block, "text", None)
            if text is None:
                continue
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"text": text}
        return {"ok": False, "error": {"message": "tool returned no content"}}

    # -- public API ---------------------------------------------------------- #

    def call(self, name: str, arguments: dict, timeout: float = 120.0) -> Any:
        if self._session is None:
            raise McpClientError("MCP client is not connected.")
        try:
            return self._run(self._call(name, arguments), timeout=timeout)
        except Exception as exc:
            log.warning("MCP tool %s failed: %s", name, exc)
            return {
                "ok": False,
                "error": {
                    "code": "MCP_TOOL_FAILED",
                    "layer": "infrastructure.mcp",
                    "message": str(exc),
                    "details": {"tool": name},
                },
            }

    def tool_names(self) -> list[str]:
        return [t.name for t in self.tools]
