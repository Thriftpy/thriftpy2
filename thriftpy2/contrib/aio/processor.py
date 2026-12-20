from __future__ import annotations

import types
from typing import TYPE_CHECKING

from thriftpy2.thrift import (ProcessInResult, TApplicationException,
                              TMessageType, TPayload, TType)

if TYPE_CHECKING:
    from .protocol.base import TAsyncProtocolBase


class TAsyncProcessor:

    def __init__(self, service: types.ModuleType, handler: object) -> None:
        self._service = service
        self._handler = handler

    async def process_in(self, iprot: TAsyncProtocolBase) -> ProcessInResult:
        api, type, seqid = await iprot.read_message_begin()
        if api not in self._service.thrift_services:
            await iprot.skip(TType.STRUCT)
            await iprot.read_message_end()
            return api, seqid, TApplicationException(TApplicationException.UNKNOWN_METHOD), None  # noqa

        args = getattr(self._service, api + "_args")()
        await iprot.read_struct(args)
        await iprot.read_message_end()
        result = getattr(self._service, api + "_result")()

        # convert kwargs to args, following the IDL declaration order
        api_args = [item[1] for item in args.thrift_spec.values()]

        async def call():
            f = getattr(self._handler, api)
            return await f(*(args.__dict__[k] for k in api_args))

        return api, seqid, result, call

    async def send_exception(self, oprot: TAsyncProtocolBase, api: str,
                             exc: TApplicationException, seqid: int) -> None:
        oprot.write_message_begin(api, TMessageType.EXCEPTION, seqid)
        oprot.write_struct(exc)
        oprot.write_message_end()
        await oprot.trans.flush()

    async def send_result(self, oprot: TAsyncProtocolBase, api: str,
                          result: TPayload, seqid: int) -> None:
        oprot.write_message_begin(api, TMessageType.REPLY, seqid)
        oprot.write_struct(result)
        oprot.write_message_end()
        await oprot.trans.flush()

    def handle_exception(self, e: Exception, result: TPayload) -> bool:
        for k in sorted(result.thrift_spec):
            if result.thrift_spec[k][1] == "success":
                continue

            _, exc_name, exc_cls, _ = result.thrift_spec[k]
            if isinstance(e, exc_cls):
                setattr(result, exc_name, e)
                return True
        return False

    async def process(self, iprot: TAsyncProtocolBase,
                      oprot: TAsyncProtocolBase) -> None:
        api, seqid, result, call = await self.process_in(iprot)

        if isinstance(result, TApplicationException):
            return (await self.send_exception(oprot, api, result, seqid))

        assert call is not None
        try:
            result.success = await call()
        except Exception as e:
            # raise if api don't have throws
            if not self.handle_exception(e, result):
                raise

        if not result.oneway:
            await self.send_result(oprot, api, result, seqid)
