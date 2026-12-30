"""Synthetic ASGI receives only. No app launch, socket or timer waits."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app_engine import request_limits as limits


def scope(*lengths):
    return {"type": "http", "path": "/proxy/upload", "headers": [(b"content-length", v) for v in lengths]}


@pytest.mark.asyncio
@pytest.mark.parametrize("lengths", [(), (b"64",)])
async def test_length_is_lazy_and_once_per_request(monkeypatch, lengths):
    validate = Mock(wraps=limits._check_length)
    monkeypatch.setattr(limits, "_check_length", validate)
    receive = AsyncMock(side_effect=[{"type": "http.request", "body": b"x", "more_body": i < 63} for i in range(64)]
                         + [{"type": "http.disconnect"}])
    send = AsyncMock()

    async def consume(request, read, respond):
        validate.assert_not_called()
        for _ in range(64):
            assert (await read())["body"] == b"x"
        assert (await read())["type"] == "http.disconnect"

    await limits.RequestLimits(consume, proxy_bytes=64)(scope(*lengths), receive, send)
    validate.assert_called_once()
    assert receive.await_count == 65
    send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("lengths,status", [((b"1", b"1"), 400), ((b"+1",), 400), ((b"3",), 413)])
async def test_failed_check_remains_a_refusal_even_if_retried(monkeypatch, lengths, status):
    validate = Mock(wraps=limits._check_length)
    monkeypatch.setattr(limits, "_check_length", validate)
    receive, send = AsyncMock(), AsyncMock()

    async def retry(request, read, respond):
        with pytest.raises(limits._BudgetExceeded) as first:
            await read()
        assert first.value.status == status
        await read()

    await limits.RequestLimits(retry, proxy_bytes=2)(scope(*lengths), receive, send)
    validate.assert_called_once()
    receive.assert_not_awaited()
    assert send.await_args_list[0].args[0]["status"] == status


@pytest.mark.asyncio
async def test_no_length_check_before_authorized_receive(monkeypatch):
    validate, receive, send = Mock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(limits, "_check_length", validate)

    async def deny(request, read, respond):
        await respond({"type": "http.response.start", "status": 401})

    await limits.RequestLimits(deny)(scope(b"bad"), receive, send)
    validate.assert_not_called()
    receive.assert_not_awaited()
    assert send.await_args.args[0]["status"] == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["cumulative", "deadline", "started"])
async def test_valid_header_never_replaces_actual_byte_or_time_limits(monkeypatch, failure):
    clock = SimpleNamespace(time=Mock(side_effect=[0, 1, 11 if failure == "deadline" else 2]))

    async def ready(coro, *, timeout):
        assert timeout in (9, 8)
        return await coro

    monkeypatch.setattr(limits, "asyncio", SimpleNamespace(get_running_loop=lambda: clock, wait_for=ready,
                                                          TimeoutError=TimeoutError))
    receive = AsyncMock(side_effect=[{"type": "http.request", "body": b"ab", "more_body": True},
                                    {"type": "http.request", "body": b"c"}])
    send = AsyncMock()

    async def consume(request, read, respond):
        await read()
        if failure == "started":
            await respond({"type": "http.response.start", "status": 200})
        await read()
        pytest.fail("over-budget chunk reached handler")

    call = limits.RequestLimits(consume, proxy_bytes=2)(scope(b"2"), receive, send)
    if failure == "started":
        with pytest.raises(limits._BudgetExceeded) as error:
            await call
        assert error.value.status == 413 and send.await_count == 1
    else:
        await call
        assert send.await_args_list[0].args[0]["status"] == (408 if failure == "deadline" else 413)
    assert receive.await_count == (1 if failure == "deadline" else 2)
