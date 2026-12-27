"""Host-only MCP tool dispatch shared by Console, Agent and the V2 broker.

The HTTP session, an active V2 grant and response streams are transport state,
never MCP arguments. Each host builds its own *closed* capability projection.
There is no generic network endpoint for calling tools from one of these sets.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import inspect
import re
from typing import Any

from jsonschema import Draft202012Validator
from mcp import types

_NAME = re.compile(r"[a-zA-Z0-9_.-]{1,128}")
_ACTIVE: ContextVar[tuple[str, ...]] = ContextVar("boyi_mcp_stack", default=())
_OBJECT = {"type": "object"}


class ToolRejected(ValueError):
    """Closed errors only. Never stringify a validation error containing user data."""


def active_tools() -> tuple[str, ...]:
    """Only canonical names, for diagnostics and tests. Not an authorization source."""
    return _ACTIVE.get()


def qualified_tool_name(scope: str, action: str) -> str:
    """Map versioned V2 services into MCP names without accepting names from callers."""
    raw = f"{scope}.{action}"
    # The V2 service grammar allows a single final @<major>, never in the action.
    name = raw.replace("@", ".v")
    if _NAME.fullmatch(name):
        return name
    return "v2.long." + sha256(raw.encode("utf-8")).hexdigest()


def call_request(name: str, arguments: Mapping[str, Any]) -> types.CallToolRequest:
    return types.CallToolRequest(
        method="tools/call", params=types.CallToolRequestParams(name=name, arguments=dict(arguments)),
    )


@dataclass(frozen=True)
class _Binding:
    tool: types.Tool
    validate: Draft202012Validator
    execute: Callable[[Any, dict[str, Any]], Any]


class ToolSet:
    """An in-process MCP server. Sync HTTP streams and async Agent tools share admission.

    The application owns the outer transport. Native results stay in-process
    (including the broker's non-serializable proof of the selected provider).
    Wire callers receive only the explicit CallToolResult built by their port.
    """

    def __init__(self) -> None:
        self._bindings: dict[str, _Binding] = {}

    def register(
        self,
        name: str,
        execute: Callable[[Any, dict[str, Any]], Any],
        *,
        description: str,
        schema: dict[str, Any] | None = None,
        read_only: bool = False,
        output_schema: dict[str, Any] | None = None,
    ) -> None:
        if not _NAME.fullmatch(name) or name in self._bindings or not callable(execute):
            raise ValueError("invalid or repeated MCP tool")
        spec = schema if schema is not None else _OBJECT
        if spec.get("type") != "object":
            raise ValueError("MCP tool inputs must be objects")
        tool = types.Tool(
            name=name, description=description, inputSchema=spec, outputSchema=output_schema,
            annotations=types.ToolAnnotations(readOnlyHint=read_only),
        )
        self._bindings[name] = _Binding(tool, Draft202012Validator(tool.inputSchema), execute)

    def read_only_subset(self, *names: str) -> ToolSet:
        """Bind only the named host reads, preserving their contracts and executors."""
        subset = ToolSet()
        for name in names:
            binding = self._bindings.get(name)
            if binding is None or binding.tool.annotations.readOnlyHint is not True:
                raise ToolRejected("MCP_READ_TOOL_REQUIRED")
            subset._bindings[name] = binding
        return subset

    def list_tools(self, permitted: Callable[[str], bool]) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[
            binding.tool.model_copy(deep=True) for name, binding in self._bindings.items() if permitted(name)
        ])

    def _resolve(self, request: types.CallToolRequest) -> tuple[_Binding, dict[str, Any]]:
        if not isinstance(request, types.CallToolRequest) or request.method != "tools/call":
            raise ToolRejected("MCP_CALL_REQUIRED")
        params = request.params
        if request.model_extra or params.model_extra or params.meta is not None or params.task is not None:
            raise ToolRejected("MCP_UNSUPPORTED_FIELD")
        binding = self._bindings.get(params.name)
        if binding is None:
            raise ToolRejected("MCP_TOOL_UNAVAILABLE")
        args = params.arguments
        if args is None or not binding.validate.is_valid(args):
            raise ToolRejected("MCP_ARGUMENTS_INVALID")
        return binding, args

    def call(self, request: types.CallToolRequest, *, context: Any) -> Any:
        binding, args = self._resolve(request)
        token = _ACTIVE.set((*active_tools(), binding.tool.name))
        try:
            return binding.execute(context, args)
        finally:
            _ACTIVE.reset(token)

    async def acall(self, request: types.CallToolRequest, *, context: Any) -> Any:
        # A signed snapshot may be tens of MiB. Keep validation off the event loop.
        binding, args = await asyncio.to_thread(self._resolve, request)
        token = _ACTIVE.set((*active_tools(), binding.tool.name))
        try:
            result = binding.execute(context, args)
            if inspect.isawaitable(result):
                return await result
            return result
        finally:
            _ACTIVE.reset(token)
