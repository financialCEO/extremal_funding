from __future__ import annotations

import asyncio
from dataclasses import dataclass

from collections.abc import Coroutine
from typing import Any, Literal, TypeVar

from exchanges.common.reconnect import ReconnectBackoff


T = TypeVar("T")
MultiplexResult = Literal["stopped", "resubscribe"] | T


@dataclass
class LoopControl:
    stop: asyncio.Event
    resubscribe: asyncio.Event
    task: asyncio.Task[None] | None = None
    disconnect_ts: int | None = None


def start_loop(
    control: LoopControl,
    *,
    name: str,
    coro_factory,
    restart: bool,
) -> None:
    if control.task is None or control.task.done():
        control.stop.clear()
        control.task = asyncio.create_task(coro_factory(), name=name)
    elif restart:
        control.resubscribe.set()


async def multiplex_wait(
    stop: asyncio.Event,
    resubscribe: asyncio.Event,
    recv_coro: Coroutine[Any, Any, T],
) -> MultiplexResult[T]:
    recv_task = asyncio.create_task(recv_coro)
    resub_task = asyncio.create_task(resubscribe.wait())
    stop_task = asyncio.create_task(stop.wait())
    done, pending = await asyncio.wait(
        {recv_task, resub_task, stop_task},
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()
    if stop_task in done and stop.is_set():
        for task in pending:
            await asyncio.gather(task, return_exceptions=True)
        return "stopped"
    if resub_task in done:
        resubscribe.clear()
        for task in pending:
            await asyncio.gather(task, return_exceptions=True)
        return "resubscribe"
    if recv_task not in done:
        return "resubscribe"
    return recv_task.result()


def make_backoff(settings) -> ReconnectBackoff:
    return ReconnectBackoff(
        initial_s=settings.ws_reconnect_initial_s,
        max_s=settings.ws_reconnect_max_s,
    )


async def cancel_tasks(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
