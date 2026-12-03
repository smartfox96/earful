"""Response streams share an offset across the aiohttp reading methods."""

import pytest

from earful.scripted.http_aiohttp import _AioStream


async def test_http_response_stream_reads_and_yields_the_remaining_body():
    stream = _AioStream(b"first\nsecond\nlast")
    assert not stream.at_eof()
    assert await stream.read(0) == b""
    assert await stream.read(2) == b"fi"
    assert await stream.readline() == b"rst\n"
    assert [chunk async for chunk in stream.iter_chunked(4)] == [b"seco", b"nd\nl", b"ast"]
    assert stream.at_eof()
    assert await stream.readany() == b""
    assert [chunk async for chunk in stream.iter_any()] == []


async def test_http_response_stream_line_and_available_bytes_iteration():
    stream = _AioStream(b"first\nsecond\nlast")
    assert [line async for line in stream] == [b"first\n", b"second\n", b"last"]
    assert stream.at_eof()
    stream = _AioStream(b"first")
    assert await stream.read(1) == b"f"
    assert [chunk async for chunk in stream.iter_any()] == [b"irst"]
    assert await _AioStream(b"first").readany() == b"first"
    with pytest.raises(ValueError, match="chunk size must be positive"):
        await anext(stream.iter_chunked(0))
