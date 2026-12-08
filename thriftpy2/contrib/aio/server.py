from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from thriftpy2.transport import TTransportException

from .protocol.binary import TAsyncBinaryProtocolFactory
from .transport.buffered import TAsyncBufferedTransportFactory

if TYPE_CHECKING:
    from .processor import TAsyncProcessor
    from .protocol.base import TAsyncProtocolFactory
    from .socket import StreamHandler, TAsyncServerSocket
    from .transport.base import TAsyncTransportFactory

logger = logging.getLogger(__name__)


class TAsyncServer:

    def __init__(self, processor: TAsyncProcessor, trans: TAsyncServerSocket,
                 itrans_factory: TAsyncTransportFactory | None = None,
                 iprot_factory: TAsyncProtocolFactory | None = None,
                 otrans_factory: TAsyncTransportFactory | None = None,
                 oprot_factory: TAsyncProtocolFactory | None = None,
                 loop: asyncio.AbstractEventLoop | None = None) -> None:
        self.processor = processor
        self.trans = trans

        self.itrans_factory: TAsyncTransportFactory = (
            itrans_factory or TAsyncBufferedTransportFactory()
        )
        self.iprot_factory: TAsyncProtocolFactory = (
            iprot_factory or TAsyncBinaryProtocolFactory()
        )
        self.otrans_factory: TAsyncTransportFactory = (
            otrans_factory or self.itrans_factory
        )
        self.oprot_factory: TAsyncProtocolFactory = (
            oprot_factory or self.iprot_factory
        )

        self.loop: asyncio.AbstractEventLoop | None = loop
        self.closed = False
        self.server: asyncio.AbstractServer | None = None

    def serve(self) -> None:
        self.init_server()
        loop = self.loop
        assert loop is not None
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(self.close())

    def init_server(self) -> None:
        self.trans.listen()
        if not self.loop:
            import warnings
            warnings.warn(
                "No event loop provided. Creating a new event loop automatically. "
                "It is recommended to explicitly pass a loop parameter for better control. "
                "Example: loop = asyncio.new_event_loop(); make_server(..., loop=loop)",
                DeprecationWarning,
                stacklevel=3
            )
            self.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self.loop)
        self.server = self.loop.run_until_complete(
            self.trans.accept(self.handle)
        )

    async def handle(self, client: StreamHandler) -> None:
        itrans = self.itrans_factory.get_transport(client)
        otrans = self.otrans_factory.get_transport(client)
        iprot = self.iprot_factory.get_protocol(itrans)
        oprot = self.oprot_factory.get_protocol(otrans)
        try:
            while not client.reader.at_eof():
                await self.processor.process(iprot, oprot)
        except TTransportException:
            pass
        except Exception as x:
            logger.exception(x)

        itrans.close()

    async def close(self) -> None:
        if self.closed:
            return
        server = self.server
        assert server is not None
        server.close()
        await server.wait_closed()
        self.closed = True
        self.server = None
