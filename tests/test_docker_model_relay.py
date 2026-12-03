"""Untrusted worker protocol and real loopback bridge boundary."""

import asyncio
import base64
import http.client
import json
import sys
from pathlib import Path

import pytest

from kairos_runtime.docker_backend import model_relay as relay_module
from kairos_runtime.docker_backend.model_relay import ModelRelay


class Writer:
    def __init__(self):
        self.frames = []
        self.closed = False

    def write(self, data):
        self.frames.append(json.loads(data))

    async def drain(self):
        await asyncio.sleep(0)

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


def feed(reader, frame):
    reader.feed_data(json.dumps(frame).encode() + b"\n")


def request(request_id=1, **overrides):
    return {
        "type": "request",
        "id": request_id,
        "body": {"model": "test-model", "stream": True, **overrides},
    }


async def eventually(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.001)


async def setup_relay(transport):
    reader, writer = asyncio.StreamReader(), Writer()
    relay = ModelRelay(reader, writer, transport, "test-model")
    feed(reader, {"type": "ready", "protocol": 1})
    await relay.start()
    return relay, reader, writer


def test_close_preserves_caller_cancelled_at_runner_completion():
    async def run():
        async def transport(body):
            yield b""

        relay, _reader, writer = await setup_relay(transport)
        closer = None
        relay._runner.add_done_callback(lambda completed: closer.cancel())
        closer = asyncio.create_task(relay.aclose())
        with pytest.raises(asyncio.CancelledError):
            await closer
        assert writer.closed

    asyncio.run(run())


def test_end_turn_preserves_caller_cancelled_at_request_completion():
    async def run():
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def transport(body):
            try:
                entered.set()
                await asyncio.Event().wait()
                yield b""
            finally:
                stopped.set()

        relay, reader, writer = await setup_relay(transport)
        try:
            relay.allow_turn("turn")
            feed(reader, request())
            await entered.wait()
            closer = None
            relay._request.add_done_callback(lambda completed: closer.cancel())
            closer = asyncio.create_task(relay.end_turn("turn"))
            with pytest.raises(asyncio.CancelledError):
                await closer
            assert stopped.is_set()
            feed(reader, request(2))
            await eventually(lambda: any(frame.get("id") == 2 for frame in writer.frames))
            assert writer.frames[-1]["status"] == 403
        finally:
            await relay.aclose()

    asyncio.run(run())


def test_close_shares_blocked_attempt_and_can_retry_after_failure():
    async def run():
        class GatedWriter(Writer):
            def __init__(self):
                super().__init__()
                self.entered, self.release = asyncio.Event(), asyncio.Event()
                self.failure = RuntimeError("synthetic relay close failure")
                self.attempts = 0

            async def wait_closed(self):
                self.attempts += 1
                self.entered.set()
                await self.release.wait()
                if self.failure is not None:
                    raise self.failure

        async def transport(body):
            yield b""

        reader, writer = asyncio.StreamReader(), GatedWriter()
        relay = ModelRelay(reader, writer, transport, "test-model")
        feed(reader, {"type": "ready", "protocol": 1})
        await relay.start()
        first, second = asyncio.create_task(relay.aclose()), None
        try:
            await writer.entered.wait()
            second = asyncio.create_task(relay.aclose())
            first.cancel()
            await asyncio.sleep(0)
            first.cancel()
            await asyncio.sleep(0)
            assert not first.done()
            assert not second.done()
            writer.release.set()
            with pytest.raises(RuntimeError) as caught:
                await first
            assert isinstance(caught.value.__cause__, asyncio.CancelledError)
            with pytest.raises(RuntimeError):
                await second
            assert writer.attempts == 1
            writer.failure = None
            await relay.aclose()
            await relay.aclose()
            assert writer.attempts == 2
            assert writer.closed
        finally:
            writer.release.set()
            await asyncio.gather(first, *([second] if second else []), return_exceptions=True)

    asyncio.run(run())


def test_request_drain_survives_repeated_cancel_and_concurrent_close():
    async def run():
        entered, cleanup_started, release, stopped = (asyncio.Event() for _ in range(4))

        async def transport(body):
            try:
                entered.set()
                await asyncio.Event().wait()
                yield b""
            finally:
                cleanup_started.set()
                await release.wait()
                stopped.set()

        relay, reader, writer = await setup_relay(transport)
        relay.allow_turn("turn")
        feed(reader, request())
        await entered.wait()
        ending, closing = asyncio.create_task(relay.end_turn("turn")), None
        try:
            await cleanup_started.wait()
            ending.cancel()
            await asyncio.sleep(0)
            ending.cancel()
            closing = asyncio.create_task(relay.aclose())
            await asyncio.sleep(0)
            assert not ending.done()
            assert not stopped.is_set()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await ending
            await closing
            assert stopped.is_set()
            assert writer.closed
        finally:
            release.set()
            await asyncio.gather(ending, *([closing] if closing else []), return_exceptions=True)
            await relay.aclose()

    asyncio.run(run())


def test_request_cleanup_is_not_reused_by_a_later_turn():
    async def run():
        entered = [asyncio.Event(), asyncio.Event()]
        stopped = []

        async def transport(body):
            index = int(body["input"][0]["content"])
            try:
                entered[index].set()
                await asyncio.Event().wait()
                yield b""
            finally:
                stopped.append(index)

        relay, reader, _writer = await setup_relay(transport)
        try:
            for index in range(2):
                relay.allow_turn(str(index))
                feed(reader, request(index + 1, input=[{"role": "user", "content": str(index)}]))
                await asyncio.wait_for(entered[index].wait(), 2)
                await relay.end_turn(str(index))
            assert stopped == [0, 1]
        finally:
            await relay.aclose()

    asyncio.run(run())


def test_streams_only_active_turn_and_never_forwards_envelope_headers():
    async def run():
        seen = []

        async def transport(body):
            seen.append(body)
            yield b"data: first\n\n"
            yield b"data: [DONE]\n\n"

        relay, reader, writer = await setup_relay(transport)
        try:
            feed(reader, request())
            await eventually(lambda: writer.frames)
            assert writer.frames[-1]["status"] == 403
            assert not seen
            relay.allow_turn("turn-1")
            feed(reader, request(2))
            await eventually(lambda: any(f["type"] == "end" for f in writer.frames))
            assert seen == [request()["body"]]
            assert (
                b"".join(base64.b64decode(f["data"]) for f in writer.frames if f["type"] == "chunk")
                == b"data: first\n\ndata: [DONE]\n\n"
            )
            await relay.end_turn("turn-1")
            feed(reader, request(3))
            await eventually(lambda: writer.frames[-1]["id"] == 3)
            assert writer.frames[-1]["status"] == 403
        finally:
            await relay.aclose()
        assert writer.closed

    asyncio.run(run())


@pytest.mark.parametrize(
    "overrides",
    [
        {"model": "other"},
        {"headers": {"Authorization": "secret"}},
        {"url": "https://evil.invalid"},
        {"stream": False},
        {"input": "x" * (2 * 1024 * 1024)},
        {"tools": [{"type": []}]},
        {"tools": None},
        {"tool_choice": {"type": "web_search"}},
    ],
)
def test_rejects_invalid_model_routes_headers_and_oversized_body(overrides):
    async def run():
        seen = []

        async def transport(body):
            seen.append(body)
            yield b"wrong"

        relay, reader, writer = await setup_relay(transport)
        try:
            relay.allow_turn("turn")
            feed(reader, request(**overrides))
            await eventually(lambda: writer.frames)
            assert writer.frames[-1]["type"] == "error"
            assert not seen
        finally:
            await relay.aclose()

    asyncio.run(run())


def test_cancellation_revokes_admission_and_closes_generator():
    async def run():
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def transport(body):
            try:
                entered.set()
                await asyncio.Event().wait()
                yield b"unreachable"
            finally:
                stopped.set()

        relay, reader, writer = await setup_relay(transport)
        relay.allow_turn("turn")
        feed(reader, request())
        await entered.wait()
        await relay.end_turn("turn")
        assert stopped.is_set()
        assert writer.frames[-1]["type"] == "error"
        feed(reader, request(2))
        await eventually(lambda: writer.frames[-1]["id"] == 2)
        assert writer.frames[-1]["status"] == 403
        await relay.aclose()

    asyncio.run(run())


def test_generic_transport_errors_response_bound_and_turn_budget(monkeypatch):
    async def run():
        count = 0

        async def transport(body):
            nonlocal count
            count += 1
            if count == 1:
                raise RuntimeError("Bearer SUPER_SECRET")
            yield b"x" * 9

        monkeypatch.setattr(relay_module, "MAX_RESPONSE_BYTES", 8)
        monkeypatch.setattr(relay_module, "MAX_REQUESTS_PER_TURN", 2)
        relay, reader, writer = await setup_relay(transport)
        try:
            relay.allow_turn("turn")
            for index in range(1, 4):
                feed(reader, request(index))
                await eventually(
                    lambda index=index: any(
                        f["id"] == index and f["type"] == "error" for f in writer.frames
                    )
                )
            assert writer.frames[-1]["status"] == 429
            assert count == 2
            assert "SUPER_SECRET" not in json.dumps(writer.frames)
            assert not any(f["type"] == "chunk" for f in writer.frames)
        finally:
            await relay.aclose()

    asyncio.run(run())


def test_real_bridge_http_stream_and_request_boundary():
    async def run():
        bridge = Path(__file__).resolve().parents[1] / "docker/external-sandbox/model_bridge.py"
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-u",
            str(bridge),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        seen = []

        async def transport(body):
            seen.append(body)
            yield b'data: {"ok":true}\n\n'

        relay = ModelRelay(process.stdout, process.stdin, transport, "test-model")

        def http_request(path="/responses", method="POST", headers=None, body=None):
            connection = http.client.HTTPConnection("127.0.0.1", 8765, timeout=3)
            try:
                connection.request(
                    method,
                    path,
                    body=body or json.dumps(request()["body"]),
                    headers=headers
                    or {
                        "Content-Type": "application/json",
                        "Authorization": "Bearer WORKER_SECRET",
                        "ChatGPT-Account-ID": "injected",
                    },
                )
                response = connection.getresponse()
                return response.status, dict(response.getheaders()), response.read()
            finally:
                connection.close()

        try:
            await relay.start()
            assert (await asyncio.to_thread(http_request))[0] == 403
            relay.allow_turn("turn")
            status, headers, body = await asyncio.to_thread(http_request)
            assert status == 200
            assert headers["Content-Type"] == "text/event-stream"
            assert body == b'data: {"ok":true}\n\n'
            assert seen == [request()["body"]]
            for path, method in [
                ("/responses?url=evil", "POST"),
                ("/v1/responses", "POST"),
                ("/responses", "GET"),
                ("http://evil.invalid/responses", "POST"),
            ]:
                assert (await asyncio.to_thread(http_request, path, method))[0] in {400, 404, 405}
            assert (
                await asyncio.to_thread(
                    http_request, headers={"Content-Length": "2097153"}, body="x"
                )
            )[0] == 413
            assert (
                await asyncio.to_thread(
                    http_request,
                    headers={"Transfer-Encoding": "chunked", "Content-Length": "2"},
                    body="{}",
                )
            )[0] == 400
            assert (await asyncio.to_thread(http_request, body="[]"))[0] == 400
            assert len(seen) == 1
        finally:
            await relay.aclose()
            if process.returncode is None:
                process.terminate()
            await process.wait()

    asyncio.run(run())


@pytest.mark.parametrize(
    "payload",
    [b"[]\n", b"not json\n", b'{"type":"request","id":true}\n', b"x" * (2 * 1024 * 1024 + 8192)],
)
def test_invalid_frames_close_channel_without_transport(payload):
    async def run():
        async def transport(body):
            pytest.fail("invalid frame reached transport")
            yield b""

        relay, reader, writer = await setup_relay(transport)
        relay.allow_turn("turn")
        reader.feed_data(payload)
        await eventually(lambda: writer.closed)
        with pytest.raises(RuntimeError, match="unavailable"):
            relay.allow_turn("another")
        await relay.aclose()

    asyncio.run(run())


def test_request_timeout_completes_io_and_closes_transport(monkeypatch):
    async def run():
        stopped = asyncio.Event()

        async def transport(body):
            try:
                await asyncio.Event().wait()
                yield b""
            finally:
                stopped.set()

        monkeypatch.setattr(relay_module, "REQUEST_TIMEOUT", 0.02)
        relay, reader, writer = await setup_relay(transport)
        relay.allow_turn("turn")
        feed(reader, request())
        await eventually(lambda: writer.frames)
        assert stopped.is_set()
        assert writer.frames[-1]["status"] == 502
        await relay.aclose()

    asyncio.run(run())


def test_close_revokes_pending_stream_and_stale_turn_cannot_revoke_new_turn():
    async def run():
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def transport(body):
            try:
                entered.set()
                yield b"data: started\n\n"
                await asyncio.Event().wait()
            finally:
                stopped.set()

        relay, reader, writer = await setup_relay(transport)
        relay.allow_turn("first")
        await relay.end_turn("first")
        relay.allow_turn("second")
        await relay.end_turn("first")
        feed(reader, request())
        await entered.wait()
        await relay.aclose()
        assert stopped.is_set()
        assert writer.closed
        assert writer.frames[-1]["type"] == "error"
        with pytest.raises(RuntimeError, match="unavailable"):
            relay.allow_turn("third")

    asyncio.run(run())


def test_cancelled_start_closes_pipe():
    async def run():
        async def transport(body):
            yield b""

        reader, writer = asyncio.StreamReader(), Writer()
        relay = ModelRelay(reader, writer, transport, "test-model")
        task = asyncio.create_task(relay.start())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert writer.closed

    asyncio.run(run())


def test_hosted_tools_cannot_enable_network_services():
    async def run():
        seen = []

        async def transport(body):
            seen.append(body)
            yield b"data: done\n\n"

        relay, reader, writer = await setup_relay(transport)
        try:
            relay.allow_turn("turn")
            for index, kind in enumerate(
                ["web_search", "web_search_preview", "image_generation", "code_interpreter", "mcp"],
                1,
            ):
                feed(reader, request(index, tools=[{"type": kind}]))
                await eventually(lambda index=index: any(f["id"] == index for f in writer.frames))
                assert writer.frames[-1]["status"] == 400
            assert not seen
            feed(
                reader,
                request(
                    6,
                    tools=[
                        {"type": "function", "name": "exec_command"},
                        {"type": "custom", "name": "apply_patch"},
                    ],
                ),
            )
            await eventually(lambda: any(f["type"] == "end" for f in writer.frames))
            assert len(seen) == 1
        finally:
            await relay.aclose()

    asyncio.run(run())


def test_responses_lite_forwards_namespace_of_worker_tools():
    async def run():
        seen = []

        async def transport(body):
            seen.append(body)
            yield b"data: done\n\n"

        relay, reader, writer = await setup_relay(transport)
        try:
            relay.allow_turn("turn")
            tool = {
                "type": "namespace",
                "name": "workspace",
                "description": "Tools implemented by the worker.",
                "tools": [
                    {
                        "type": "function",
                        "name": "read_file",
                        "description": "Reads a file in the workspace.",
                        "parameters": {"type": "object", "properties": {}},
                        "strict": False,
                    }
                ],
            }
            frame = request(
                input=[{"type": "additional_tools", "role": "developer", "tools": [tool]}]
            )
            feed(reader, frame)
            await eventually(
                lambda: writer.frames and writer.frames[-1]["type"] in {"end", "error"}
            )
            assert writer.frames[0] == {"type": "start", "id": 1, "status": 200}
            assert seen == [frame["body"]]
        finally:
            await relay.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(
    "extra",
    [
        [{"type": "web_search"}],
        [{"type": "mcp"}],
        "invalid",
        [
            {
                "type": "namespace",
                "name": "mixed",
                "description": "",
                "tools": [
                    {"type": "function", "name": "read_file"},
                    {"type": "web_search"},
                ],
            }
        ],
        [{"type": "namespace", "name": "broken", "description": "", "tools": "invalid"}],
        [
            {
                "type": "namespace",
                "name": "nested",
                "description": "",
                "tools": [
                    {
                        "type": "namespace",
                        "name": "inner",
                        "description": "",
                        "tools": [
                            {"type": "function", "name": "read_file"},
                        ],
                    },
                ],
            }
        ],
    ],
)
@pytest.mark.parametrize("shape", ["field", "item", "search_output"])
def test_responses_lite_cannot_smuggle_hosted_tools_in_input(extra, shape):
    async def run():
        seen = []

        async def transport(body):
            seen.append(body)
            yield b"data: done\n\n"

        relay, reader, writer = await setup_relay(transport)
        try:
            relay.allow_turn("turn")
            item = (
                {"role": "developer", "additional_tools": extra}
                if shape == "field"
                else {"type": "additional_tools", "role": "developer", "tools": extra}
            )
            if shape == "search_output":
                item = {"type": "tool_search_output", "execution": "client", "tools": extra}
            feed(reader, request(input=[item]))
            await eventually(lambda: bool(writer.frames))
            assert writer.frames[0]["type"] == "error"
            assert writer.frames[0]["status"] == 400
            assert not seen
        finally:
            await relay.aclose()

    asyncio.run(run())


def test_only_client_executed_tool_search_is_allowed():
    from kairos_runtime.docker_backend.model_relay import _local_tool

    assert _local_tool({"type": "tool_search", "execution": "client"})
    assert not _local_tool({"type": "tool_search", "execution": "server"})
    assert not _local_tool({"type": "tool_search"})


def test_tool_search_output_requires_local_execution_and_safe_definitions():
    from kairos_runtime.docker_backend.model_relay import _local_input

    safe = {"type": "tool_search_output", "execution": "client", "tools": [{"type": "function"}]}
    assert _local_input([safe])
    assert not _local_input([{**safe, "execution": "server"}])
    assert not _local_input([{k: v for k, v in safe.items() if k != "execution"}])
