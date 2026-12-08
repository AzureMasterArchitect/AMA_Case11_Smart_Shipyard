"""A2A protocol 1.0 helpers for the JSON-RPC endpoints of this service (a2a-sdk 1.3)."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable
from typing import Any

from a2a.server.context import ServerCallContext
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import DefaultServerCallContextBuilder
from a2a.types import Message, Part, Role, SendMessageRequest, Task
from a2a.utils.constants import PROTOCOL_VERSION_1_0, VERSION_HEADER
from a2a.utils.errors import InvalidParamsError
from google.protobuf import struct_pb2
from google.protobuf.json_format import MessageToDict, ParseDict
from pydantic import ValidationError
from starlette.requests import Request

JSON_MEDIA_TYPE = "application/json"


class ProtocolContextBuilder(DefaultServerCallContextBuilder):
    """Serves protocol 1.0 only: a request without an ``A2A-Version`` header is treated as 1.0.

    The SDK would otherwise read a missing header as 0.3 and reject ``SendMessage`` (e.g. from curl or the
    API Management test console). An explicit other version is still rejected.
    """

    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        headers = context.state.setdefault("headers", {})
        if not headers.get(VERSION_HEADER.lower()):
            headers[VERSION_HEADER.lower()] = PROTOCOL_VERSION_1_0
        return context


class ValidatingRequestHandler(DefaultRequestHandler):
    """Rejects a request that would fail with JSON-RPC -32602 before the SDK starts a task.

    ``validate_message`` (sync or async) raises ``InvalidParamsError``. The executor still validates; this
    pre-check only spares expected client errors the SDK's failure path (error logs with tracebacks and a
    FAILED task kept in the task store).
    """

    def __init__(self, *, validate_message: Callable[[Message], object], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._validate_message = validate_message

    async def on_message_send(self, params: SendMessageRequest, context: ServerCallContext) -> Message | Task:
        checked = self._validate_message(params.message)
        if inspect.isawaitable(checked):
            await checked
        return await super().on_message_send(params, context)


def single_data_part(message: Message | None) -> dict[str, Any]:
    """The JSON object of the message's only part, which must be a data part (else JSON-RPC -32602)."""
    parts = list(message.parts) if message is not None else []
    if len(parts) != 1 or not parts[0].HasField("data"):
        raise InvalidParamsError(message="exactly one data part is required")
    data = MessageToDict(parts[0].data)
    if not isinstance(data, dict):
        raise InvalidParamsError(message="the data part must be a JSON object")
    return data


def invalid_params(model_name: str, exc: ValidationError) -> InvalidParamsError:
    """JSON-RPC -32602 naming the failing fields (field paths and messages only, no input values)."""
    fields = "; ".join(
        f"{'.'.join(str(p) for p in err.get('loc', ())) or '$'}: {err.get('msg', 'invalid value')}"
        for err in exc.errors()
    )
    return InvalidParamsError(message=f"invalid {model_name}: {fields}")


def agent_message(data: dict[str, Any]) -> Message:
    """A direct agent reply (no task) with exactly one ``application/json`` data part."""
    return Message(
        message_id=str(uuid.uuid4()),
        role=Role.ROLE_AGENT,
        parts=[Part(data=ParseDict(data, struct_pb2.Value()), media_type=JSON_MEDIA_TYPE)],
    )
