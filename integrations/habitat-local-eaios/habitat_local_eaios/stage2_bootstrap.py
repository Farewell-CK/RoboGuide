"""Measure complete synchronous planning requests issued during original agent initialization."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Any

from .model import IntegrationError
from .stage2_context import MAX_CONTEXT_BYTES, Stage2BudgetExceeded, serialized_message_bytes

_gate: ContextVar[Callable[[Any], None] | None] = ContextVar("stage2_bootstrap_gate", default=None)
_lock = Lock()
_hooks: dict[type[Any], tuple[Any, int]] = {}


def _resource_type() -> type[Any] | None:
    """The vendor initializes a fresh synchronous SDK client inside init_agent."""
    try:
        resource = importlib.import_module("openai.resources.chat.completions").Completions
        if not isinstance(resource, type):
            raise IntegrationError("invalid synchronous SDK completions resource")
        return resource
    except ModuleNotFoundError as error:
        if error.name == "openai":
            return None  # Dependency-free policy fixtures cannot send through this SDK.
        raise


@contextmanager
def bootstrap_scope(
    name: str, contract: dict[str, Any], record: Callable[[dict[str, Any]], None]
) -> Iterator[None]:
    """Meter only this execution context, including calls on newly constructed clients."""
    resource = _resource_type()
    if resource is None:
        yield
        return

    def check(messages: Any) -> None:
        """Measure the complete original planning input before sending it."""
        if not isinstance(messages, list):
            raise IntegrationError("bootstrap needs the complete original SDK messages array")
        size = serialized_message_bytes(messages)
        document = {
            "agent_name": name,
            "phase": "bootstrap",
            "serialized_message_bytes": size,
            "contract": contract,
            "max_serialized_message_bytes": MAX_CONTEXT_BYTES,
        }
        oversized = size > MAX_CONTEXT_BYTES
        record(
            dict(document, event="bootstrap-budget-exhausted" if oversized else "bootstrap-request")
        )
        if oversized:
            raise Stage2BudgetExceeded(
                name,
                "stage2_bootstrap_context_exhausted",
                phase="bootstrap",
                serialized_message_bytes=size,
                contract=contract,
            )

    with _lock:
        if resource in _hooks:
            original, count = _hooks[resource]
        else:
            original, count = resource.create, 0

            def create(instance: Any, *args: Any, **kwargs: Any) -> Any:
                """Apply the gate active in the calling initialization context."""
                active = _gate.get()
                if active is not None:
                    active(kwargs.get("messages"))
                return original(instance, *args, **kwargs)

            resource.create = create
        _hooks[resource] = (original, count + 1)
    token = _gate.set(check)
    try:
        yield
    finally:
        _gate.reset(token)
        with _lock:
            original, count = _hooks[resource]
            if count == 1:
                resource.create = original
                del _hooks[resource]
            else:
                _hooks[resource] = (original, count - 1)
