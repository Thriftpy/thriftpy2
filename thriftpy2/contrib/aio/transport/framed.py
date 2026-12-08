from __future__ import annotations

import struct
from io import BytesIO
from typing import Any, cast

from .base import TAsyncTransportBase, readall
from .buffered import TAsyncBufferedTransport


class TAsyncFramedTransport(TAsyncTransportBase):
    """Class that wraps another transport and frames its I/O when writing."""
    def __init__(self, trans: TAsyncTransportBase) -> None:
        self._trans = trans
        self._rbuf = BytesIO()
        self._wbuf = BytesIO()

    def is_open(self) -> bool:
        return self._trans.is_open()

    async def open(self) -> None:
        return await self._trans.open()

    def close(self) -> None:
        return self._trans.close()

    async def read(self, sz: int) -> bytes:
        # Important: don't attempt to read the next frame if the caller
        # doesn't actually need any data.
        if sz == 0:
            return b''

        ret = self._rbuf.read(sz)
        if len(ret) != 0:
            return ret

        await self.read_frame()
        return self._rbuf.read(sz)

    async def read_frame(self) -> None:
        buff = await readall(self._trans.read, 4)
        sz, = struct.unpack('!i', buff)
        frame = await readall(self._trans.read, sz)
        self._rbuf = BytesIO(frame)

    def write(self, buf: bytes) -> None:
        self._wbuf.write(buf)

    async def flush(self) -> None:
        # reset wbuf before write/flush to preserve state on underlying failure
        out = self._wbuf.getvalue()
        self._wbuf = BytesIO()

        # N.B.: Doing this string concatenation is WAY cheaper than making
        # two separate calls to the underlying socket object. Socket writes in
        # Python turn out to be REALLY expensive, but it seems to do a pretty
        # good job of managing string buffer operations without excessive
        # copies
        self._trans.write(struct.pack("!i", len(out)) + out)
        await self._trans.flush()

    def getvalue(self) -> bytes:
        return cast(Any, self._trans).getvalue()


class TAsyncFramedTransportFactory:
    def get_transport(
        self, trans: TAsyncTransportBase
    ) -> TAsyncBufferedTransport:
        return TAsyncBufferedTransport(TAsyncFramedTransport(trans))
