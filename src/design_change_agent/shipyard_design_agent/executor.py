"""A2A executor of the Design-Change Impact Agent (07 §3, 06 §8.2)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.types import Message
from a2a.utils.errors import InternalError, InvalidParamsError, UnsupportedOperationError
from pydantic import ValidationError
from shipyard_common.config import Settings
from shipyard_common.contracts import ImpactDelta, ImpactRequest

from .a2a_support import agent_message, invalid_params, single_data_part
from .impact_service import EnclaveDataError, ImpactError, derive_impact, load_change_order

log = logging.getLogger("shipyard.design_agent")


def impact_request(message: Message | None) -> ImpactRequest:
    """The request's single data part as ``ImpactRequest`` (unknown fields rejected), else JSON-RPC -32602."""
    data = single_data_part(message)
    try:
        return ImpactRequest.model_validate(data)
    except ValidationError as exc:
        raise invalid_params("ImpactRequest", exc) from None


def message_validator(settings: Settings) -> Callable[[Message | None], Awaitable[None]]:
    """Pre-check for the request handler: answers every ``-32602`` case before the SDK starts a task."""

    async def validate(message: Message | None) -> None:
        request = impact_request(message)
        try:
            await load_change_order(request, settings)
        except EnclaveDataError:
            return  # an internal error: reported by the executor
        except ImpactError as exc:
            raise InvalidParamsError(message=exc.message) from None
        except Exception:
            return  # storage or configuration errors are reported by the executor, without details

    return validate


class ImpactExecutor(AgentExecutor):
    """Replies with exactly one data part: ``ImpactDelta.model_validate(delta.dump()).dump()`` (SEC-05)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        request = impact_request(context.message)
        try:
            delta = await derive_impact(request, self.settings)
        except EnclaveDataError as exc:
            log.error("Impact derivation failed for %s / %s", request.change_order_id, request.hull_id)
            raise InternalError(message=exc.message) from None
        except ImpactError as exc:
            raise InvalidParamsError(message=exc.message) from None
        except Exception as exc:
            log.error(
                "Impact derivation failed for %s / %s (%s)",
                request.change_order_id,
                request.hull_id,
                type(exc).__name__,
            )
            raise InternalError(message=f"impact derivation failed for {request.change_order_id}") from None
        await event_queue.enqueue_event(agent_message(ImpactDelta.model_validate(delta.dump()).dump()))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise UnsupportedOperationError(message="Replies are immediate; there is nothing to cancel")
