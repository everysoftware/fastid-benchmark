"""Диагностический ASGI wrapper: только безопасные метрики token endpoint."""  # noqa: INP001

import asyncio
import json
import os
import time
from pathlib import Path


class RequestProbe:
    def __init__(self, application, log_path="/tmp/benchmark-request-probe.jsonl", slow_seconds=2, interval_seconds=1):  # noqa: S108 -- Explicit container-only diagnostic destination.
        self.application = application
        self.log_path = Path(log_path)
        self.slow_seconds = slow_seconds
        self.interval_seconds = interval_seconds
        self.started = 0
        self.finished = 0
        self.active = {}
        self.aggregate_task = None

    def emit(self, event, **fields):
        record = {"event": event, "pid": os.getpid(), "monotonic": time.monotonic(), **fields}
        try:
            # One append syscall per short JSON record, shared safely across worker PIDs.
            descriptor = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(descriptor, (json.dumps(record) + "\n").encode())
            finally:
                os.close(descriptor)
        except OSError:
            # Diagnostics must not change application response handling if logging fails.
            pass

    async def aggregates(self):
        while True:
            await asyncio.sleep(self.interval_seconds)
            now = time.monotonic()
            self.emit(
                "aggregate",
                started=self.started,
                finished=self.finished,
                active=len(self.active),
                slow_active=sum(now - item["start"] >= self.slow_seconds for item in self.active.values()),
                stages={
                    stage: sum(item["stage"] == stage for item in self.active.values())
                    for stage in {item["stage"] for item in self.active.values()}
                },
            )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") != "/api/v1/token":
            return await self.application(scope, receive, send)
        if self.aggregate_task is None or self.aggregate_task.done():
            self.aggregate_task = asyncio.create_task(self.aggregates())
        self.started += 1
        request_id = self.started
        state = {"start": time.monotonic(), "stage": "app", "status": None}
        self.active[request_id] = state

        async def report_slow():
            await asyncio.sleep(self.slow_seconds)
            self.emit(
                "slow_threshold",
                request_id=request_id,
                path="/api/v1/token",
                duration=time.monotonic() - state["start"],
                stage=state["stage"],
                status=state["status"],
            )

        async def observed_receive():
            state["stage"] = "receive"
            message = await receive()
            state["stage"] = "app"
            return message

        async def observed_send(message):
            state["stage"] = "send"
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
            await send(message)
            state["stage"] = (
                "response_complete"
                if message["type"] == "http.response.body" and not message.get("more_body")
                else "app"
            )

        slow_task = asyncio.create_task(report_slow())
        outcome = "completed"
        try:
            return await self.application(scope, observed_receive, observed_send)
        except BaseException:
            outcome = "interrupted"
            raise
        finally:
            duration = time.monotonic() - state["start"]
            slow_task.cancel()
            self.active.pop(request_id)
            self.finished += 1
            if duration >= self.slow_seconds:
                self.emit(
                    "slow_end",
                    request_id=request_id,
                    path="/api/v1/token",
                    duration=duration,
                    stage=state["stage"],
                    status=state["status"],
                    outcome=outcome,
                )


async def fastid_application(scope, receive, send):
    from fastid.core.app import core_app  # noqa: PLC0415 -- Keep wrapper unit-testable without the FastID image.

    return await core_app(scope, receive, send)


app = RequestProbe(fastid_application)
