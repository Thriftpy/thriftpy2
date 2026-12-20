from __future__ import annotations

from typing import TYPE_CHECKING, Any

from thriftpy2.thrift import TPayload, TType

from thriftpy2.protocol.exc import TProtocolException
from thriftpy2.protocol.binary import (
    DEFAULT_MAX_DEPTH,
    VERSION_MASK,
    VERSION_1,
    TYPE_MASK,
    check_depth,
    unpack_i8,
    unpack_i16,
    unpack_i32,
    unpack_i64,
    unpack_double,
    write_message_begin,
    write_val
)

from .base import TAsyncProtocolBase

if TYPE_CHECKING:
    from ..transport.base import TAsyncTransportBase

BIN_TYPES = (TType.STRING, TType.BINARY)


async def read_message_begin(inbuf: TAsyncTransportBase,
                             strict: bool = True) -> tuple[str, int, int]:
    sz = unpack_i32(await inbuf.read(4))
    if sz < 0:
        version = sz & VERSION_MASK
        if version != VERSION_1:
            raise TProtocolException(
                type=TProtocolException.BAD_VERSION,
                message=f'Bad version in read_message_begin: {sz}')
        name_sz = unpack_i32(await inbuf.read(4))
        name = await inbuf.read(name_sz)
        name = name.decode('utf-8')

        type_ = sz & TYPE_MASK
    else:
        if strict:
            raise TProtocolException(type=TProtocolException.BAD_VERSION,
                                     message='No protocol version header')

        name = (await inbuf.read(sz)).decode('utf-8')
        type_ = unpack_i8(await inbuf.read(1))

    seqid = unpack_i32(await inbuf.read(4))

    return name, type_, seqid


async def read_field_begin(inbuf: TAsyncTransportBase) -> tuple[int, int]:
    f_type = unpack_i8(await inbuf.read(1))
    if f_type == TType.STOP:
        return f_type, 0

    return f_type, unpack_i16(await inbuf.read(2))


async def read_list_begin(inbuf: TAsyncTransportBase) -> tuple[int, int]:
    e_type = unpack_i8(await inbuf.read(1))
    sz = unpack_i32(await inbuf.read(4))
    return e_type, sz


async def read_map_begin(
    inbuf: TAsyncTransportBase,
) -> tuple[int, int, int]:
    k_type = unpack_i8(await inbuf.read(1))
    v_type = unpack_i8(await inbuf.read(1))
    sz = unpack_i32(await inbuf.read(4))
    return k_type, v_type, sz


async def read_val(inbuf: TAsyncTransportBase, ttype: int, spec: Any = None,
                   decode_response: bool = True, strict_decode: bool = False,
                   budget: int = DEFAULT_MAX_DEPTH) -> Any:
    if ttype == TType.BOOL:
        return bool(unpack_i8(await inbuf.read(1)))

    elif ttype == TType.BYTE:
        return unpack_i8(await inbuf.read(1))

    elif ttype == TType.I16:
        return unpack_i16(await inbuf.read(2))

    elif ttype == TType.I32:
        return unpack_i32(await inbuf.read(4))

    elif ttype == TType.I64:
        return unpack_i64(await inbuf.read(8))

    elif ttype == TType.DOUBLE:
        return unpack_double(await inbuf.read(8))

    elif ttype == TType.BINARY:
        sz = unpack_i32(await inbuf.read(4))
        return await inbuf.read(sz)

    elif ttype == TType.STRING:
        sz = unpack_i32(await inbuf.read(4))
        byte_payload = await inbuf.read(sz)

        # Since we cannot tell if we're getting STRING or BINARY
        # if not asked not to decode, try both
        if decode_response:
            try:
                return byte_payload.decode('utf-8')
            except UnicodeDecodeError:
                if strict_decode:
                    raise
        return byte_payload

    elif ttype == TType.SET or ttype == TType.LIST:
        if isinstance(spec, tuple):
            v_type, v_spec = spec[0], spec[1]
        else:
            v_type, v_spec = spec, None

        check_depth(budget, " while reading a Thrift container")
        budget -= 1
        result = []
        r_type, sz = await read_list_begin(inbuf)
        # the v_type is useless here since we already get it from spec
        if (r_type != v_type
                and not (r_type in BIN_TYPES and v_type in BIN_TYPES)):
            for _ in range(sz):
                await skip(inbuf, r_type, budget)
            return []

        for i in range(sz):
            result.append(
                await read_val(inbuf, v_type, v_spec, decode_response,
                               strict_decode, budget)
            )
        return result

    elif ttype == TType.MAP:
        if isinstance(spec[0], int):
            k_type = spec[0]
            k_spec = None
        else:
            k_type, k_spec = spec[0]

        if isinstance(spec[1], int):
            v_type = spec[1]
            v_spec = None
        else:
            v_type, v_spec = spec[1]

        check_depth(budget, " while reading a Thrift container")
        budget -= 1
        result = {}
        sk_type, sv_type, sz = await read_map_begin(inbuf)
        k_mismatch = sk_type != k_type and not (
            sk_type in BIN_TYPES and k_type in BIN_TYPES)
        v_mismatch = sv_type != v_type and not (
            sv_type in BIN_TYPES and v_type in BIN_TYPES)
        if k_mismatch or v_mismatch:
            for _ in range(sz):
                await skip(inbuf, sk_type, budget)
                await skip(inbuf, sv_type, budget)
            return {}

        for i in range(sz):
            k_val = await read_val(inbuf, k_type, k_spec, decode_response,
                                   strict_decode, budget)
            v_val = await read_val(inbuf, v_type, v_spec, decode_response,
                                   strict_decode, budget)
            result[k_val] = v_val

        return result

    elif ttype == TType.STRUCT:
        obj = spec()
        await read_struct(inbuf, obj, decode_response, strict_decode, budget)
        return obj


async def read_struct(inbuf: TAsyncTransportBase, obj: TPayload,
                      decode_response: bool = True,
                      strict_decode: bool = False,
                      budget: int = DEFAULT_MAX_DEPTH) -> None:
    check_depth(budget, " while reading a Thrift struct")
    budget -= 1
    while True:
        f_type, fid = await read_field_begin(inbuf)
        if f_type == TType.STOP:
            break

        if fid not in obj.thrift_spec:
            await skip(inbuf, f_type, budget)
            continue

        if len(obj.thrift_spec[fid]) == 3:
            sf_type, f_name, f_req = obj.thrift_spec[fid]
            f_container_spec = None
        else:
            sf_type, f_name, f_container_spec, f_req = obj.thrift_spec[fid]

        # STRING and BINARY are interchangeable on the wire, anything else
        # that does not match the spec is skipped.
        if f_type != sf_type:
            if f_type in BIN_TYPES and sf_type in BIN_TYPES:
                f_type = sf_type
            else:
                await skip(inbuf, f_type, budget)
                continue

        _buf = await read_val(
            inbuf, f_type, f_container_spec, decode_response, strict_decode,
            budget)
        setattr(obj, f_name, _buf)


async def skip(inbuf: TAsyncTransportBase, ftype: int,
               budget: int = DEFAULT_MAX_DEPTH) -> None:
    if ftype == TType.BOOL or ftype == TType.BYTE:
        await inbuf.read(1)

    elif ftype == TType.I16:
        await inbuf.read(2)

    elif ftype == TType.I32:
        await inbuf.read(4)

    elif ftype == TType.I64:
        await inbuf.read(8)

    elif ftype == TType.DOUBLE:
        await inbuf.read(8)

    elif ftype in BIN_TYPES:
        _size = await inbuf.read(4)
        await inbuf.read(unpack_i32(_size))

    elif ftype == TType.SET or ftype == TType.LIST:
        check_depth(budget, " while skipping a Thrift container")
        v_type, sz = await read_list_begin(inbuf)
        for i in range(sz):
            await skip(inbuf, v_type, budget - 1)

    elif ftype == TType.MAP:
        check_depth(budget, " while skipping a Thrift container")
        k_type, v_type, sz = await read_map_begin(inbuf)
        for i in range(sz):
            await skip(inbuf, k_type, budget - 1)
            await skip(inbuf, v_type, budget - 1)

    elif ftype == TType.STRUCT:
        check_depth(budget, " while skipping a Thrift struct")
        while True:
            f_type, fid = await read_field_begin(inbuf)
            if f_type == TType.STOP:
                break
            await skip(inbuf, f_type, budget - 1)
    else:
        raise TProtocolException(
            TProtocolException.INVALID_DATA,
            f"Invalid type {ftype} while skipping a Thrift value")


class TAsyncBinaryProtocol(TAsyncProtocolBase):
    """Binary implementation of the Thrift protocol driver."""

    def __init__(self, trans: TAsyncTransportBase,
                 strict_read: bool = True, strict_write: bool = True,
                 decode_response: bool = True, strict_decode: bool = False,
                 max_depth: int = DEFAULT_MAX_DEPTH) -> None:
        TAsyncProtocolBase.__init__(self, trans)
        self.strict_read = strict_read
        self.strict_write = strict_write
        self.decode_response = decode_response
        self.strict_decode = strict_decode
        self.max_depth = max_depth

    async def skip(self, ttype: int) -> None:
        await skip(self.trans, ttype, self.max_depth)

    async def read_message_begin(self) -> tuple[str, int, int]:
        api, ttype, seqid = await read_message_begin(
            self.trans, strict=self.strict_read)
        return api, ttype, seqid

    async def read_message_end(self) -> None:
        pass

    def write_message_begin(self, name: str, ttype: int, seqid: int) -> None:
        write_message_begin(
            self.trans, name, ttype,
            seqid, strict=self.strict_write
        )

    def write_message_end(self) -> None:
        pass

    async def read_struct(self, obj: TPayload) -> None:
        return await read_struct(self.trans, obj, self.decode_response,
                                 self.strict_decode, self.max_depth)

    def write_struct(self, obj: TPayload) -> None:
        write_val(self.trans, TType.STRUCT, obj, budget=self.max_depth)


class TAsyncBinaryProtocolFactory:
    def __init__(self, strict_read: bool = True, strict_write: bool = True,
                 decode_response: bool = True, strict_decode: bool = False,
                 max_depth: int = DEFAULT_MAX_DEPTH) -> None:
        self.strict_read = strict_read
        self.strict_write = strict_write
        self.decode_response = decode_response
        self.strict_decode = strict_decode
        self.max_depth = max_depth

    def get_protocol(
        self, trans: TAsyncTransportBase
    ) -> TAsyncBinaryProtocol:
        return TAsyncBinaryProtocol(
            trans,
            self.strict_read,
            self.strict_write,
            self.decode_response,
            self.strict_decode,
            self.max_depth,
        )
