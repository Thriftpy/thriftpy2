from __future__ import annotations

from io import BytesIO
from typing import Any, cast

from .base import TAsyncTransportBase


class TAsyncBufferedTransport(TAsyncTransportBase):
    """Class that wraps another transport and buffers its I/O.

    The implementation uses a (configurable) fixed-size read buffer
    but buffers all writes until a flush is performed.
    """
    DEFAULT_BUFFER = 4096

    def __init__(self, trans: TAsyncTransportBase,
                 buf_size: int = DEFAULT_BUFFER) -> None:
        self._trans = trans
        self._wbuf = BytesIO()
        self._rbuf = BytesIO(b"")
        self._buf_size = buf_size

    def is_open(self) -> bool:
        return self._trans.is_open()

    async def open(self) -> None:
        return await self._trans.open()

    def close(self) -> None:
        return self._trans.close()

    async def _read(self, sz: int) -> bytes:
        ret = self._rbuf.read(sz)

        rest_len = sz - len(ret)
        if rest_len == 0:
            return ret

        buf = await self._trans.read(max(rest_len, self._buf_size))

        ret = ret + buf[:rest_len]
        buf = buf[rest_len:]

        self._rbuf = BytesIO(buf)
        return ret

    def write(self, buf: bytes) -> None:
        self._wbuf.write(buf)

    async def flush(self) -> None:
        out = self._wbuf.getvalue()
        # reset wbuf before write/flush to preserve state on underlying failure
        self._wbuf = BytesIO()
        self._trans.write(out)
        await self._trans.flush()

    def getvalue(self) -> bytes:
        return cast(Any, self._trans).getvalue()


class TAsyncBufferedTransportFactory:
    def get_transport(
        self, trans: TAsyncTransportBase
    ) -> TAsyncBufferedTransport:
        return TAsyncBufferedTransport(trans)
