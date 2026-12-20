from io import BytesIO

import pytest

from thriftpy2._compat import CYTHON
from thriftpy2.protocol import compact
from thriftpy2.protocol.exc import TProtocolException
from thriftpy2.thrift import TPayload, TType
from thriftpy2.utils import hexlify
if CYTHON:
    from thriftpy2.protocol import cycompact
    from thriftpy2.transport.memory import TCyMemoryBuffer
else:
    pytest.skip("cython not enabled.", allow_module_level=True)


class TItem(TPayload):
    thrift_spec = {
        1: (TType.I32, "id", False),
        2: (TType.LIST, "phones", (TType.STRING), False),
    }
    default_spec = [("id", None), ("phones", None)]


class TPkg(TPayload):
    thrift_spec = {
        1: (TType.I32, "id", False),
        2: (TType.LIST, "items", (TType.STRUCT, TItem), False),
    }
    default_spec = [("id", None), ("items", None)]


class TAllTypes(TPayload):
    # field ids are deliberately sparse and unordered to cover both the
    # short (delta) and the long field header forms
    thrift_spec = {
        1: (TType.BOOL, "flag", False),
        2: (TType.BOOL, "flag2", False),
        3: (TType.BYTE, "b", False),
        4: (TType.I16, "i16", False),
        30: (TType.I32, "i32", False),
        5: (TType.I64, "i64", False),
        6: (TType.DOUBLE, "d", False),
        7: (TType.STRING, "s", False),
        8: (TType.BINARY, "bin", False),
        9: (TType.LIST, "bools", TType.BOOL, False),
        10: (TType.SET, "ints", TType.I32, False),
        11: (TType.MAP, "m", (TType.STRING, (TType.LIST, TType.I64)), False),
        12: (TType.STRUCT, "item", TItem, False),
        -3: (TType.I32, "neg", False),
        300: (TType.LIST, "items", (TType.STRUCT, TItem), False),
    }
    default_spec = [("flag", None), ("flag2", None), ("b", None),
                    ("i16", None), ("i32", None), ("i64", None), ("d", None),
                    ("s", None), ("bin", None), ("bools", None),
                    ("ints", None), ("m", None), ("item", None),
                    ("neg", None), ("items", None)]


def full_struct():
    return TAllTypes(
        flag=True, flag2=False, b=-7, i16=-32768, i32=2147483647,
        i64=-9223372036854775808, d=-1.5, s="你好", bin=b"\x00\xff",
        bools=[True, False, True], ints=list(range(20)),
        m={"a": [1, -1], "b": []},
        item=TItem(id=1, phones=["x"]), neg=-1,
        items=[TItem(id=i, phones=["p"] * i) for i in range(3)],
    )


def py_write(fn):
    b = BytesIO()
    fn(compact.TCompactProtocol(b))
    return b.getvalue()


def cy_write(fn):
    b = TCyMemoryBuffer()
    fn(cycompact.TCyCompactProtocol(b))
    return b.getvalue()


VALUE_CASES = [
    (TType.BOOL, True, None),
    (TType.BOOL, False, None),
    (TType.BYTE, 77, None),
    (TType.BYTE, -128, None),
    (TType.I16, 12345, None),
    (TType.I16, -32768, None),
    (TType.I32, 1234567890, None),
    (TType.I32, -2147483648, None),
    (TType.I64, 1234567890123456789, None),
    (TType.I64, -9223372036854775808, None),
    (TType.I64, 9223372036854775807, None),
    (TType.DOUBLE, 1234567890.1234567890, None),
    (TType.DOUBLE, float("-inf"), None),
    (TType.STRING, "hello world!", None),
    (TType.STRING, "你好世界", None),
    (TType.STRING, "", None),
    (TType.STRING, "x" * 5000, None),
    (TType.BINARY, b"\x00\x01\xff", None),
    (TType.LIST, [1, 2, 3, 4, 5], TType.I16),
    (TType.LIST, list(range(100)), TType.I32),
    (TType.LIST, [], TType.I32),
    (TType.LIST, [True, False, True], TType.BOOL),
    (TType.SET, ["a", "b"], TType.STRING),
    (TType.MAP, {"a": 2}, (TType.STRING, TType.I16)),
    (TType.MAP, {}, (TType.STRING, TType.I16)),
    (TType.MAP, {"a": [True, False]}, (TType.STRING, (TType.LIST, TType.BOOL))),
    (TType.MAP, {1: {"x": 1.5}}, (TType.I32, (TType.MAP, (TType.STRING, TType.DOUBLE)))),
    (TType.LIST, [TItem(id=1, phones=["a"]), TItem()], (TType.STRUCT, TItem)),
    (TType.STRUCT, TItem(id=123, phones=["123456", "abcdef"]), TItem),
]


@pytest.mark.parametrize("ttype,val,spec", VALUE_CASES)
def test_value_same_as_pure_python(ttype, val, spec):
    expected = py_write(lambda p: p._write_val(ttype, val, spec))
    b = TCyMemoryBuffer()
    cycompact.write_val(b, ttype, val, spec)
    data = b.getvalue()
    assert hexlify(expected) == hexlify(data)

    if ttype == TType.SET:
        val = list(val)
    assert cycompact.read_val(TCyMemoryBuffer(data), ttype, spec) == val


def test_pack_hex():
    b = TCyMemoryBuffer()
    cycompact.write_val(b, TType.I32, 1234567890)
    assert "a4 8b b0 99 09" == hexlify(b.getvalue())

    b = TCyMemoryBuffer()
    cycompact.write_val(b, TType.DOUBLE, 1234567890.1234567890)
    assert "b7 e6 87 b4 80 65 d2 41" == hexlify(b.getvalue())


def test_struct_same_as_pure_python():
    obj = full_struct()
    expected = py_write(lambda p: p.write_struct(obj))
    data = cy_write(lambda p: p.write_struct(obj))
    assert hexlify(expected) == hexlify(data)

    result = TAllTypes()
    cycompact.TCyCompactProtocol(TCyMemoryBuffer(data)).read_struct(result)
    assert result == obj

    # and the pure python implementation reads what cython wrote
    result = TAllTypes()
    compact.TCompactProtocol(BytesIO(data)).read_struct(result)
    assert result == obj


def test_read_struct_recur():
    data = (b'\x15\xf6\x01\x19,\x15\xf6\x01\x19(\x06123456\x06'
            b'abcdef\x00\x15\x90\x07\x19(\x06123456\x06abcdef\x00\x00')
    pkg = TPkg()
    cycompact.TCyCompactProtocol(TCyMemoryBuffer(data)).read_struct(pkg)
    item1 = TItem(id=123, phones=["123456", "abcdef"])
    item2 = TItem(id=456, phones=["123456", "abcdef"])
    assert TPkg(id=123, items=[item1, item2]) == pkg


def test_skip_unknown_fields():
    data = cy_write(lambda p: p.write_struct(full_struct()))

    class TPartial(TPayload):
        thrift_spec = {
            7: (TType.STRING, "s", False),
            300: (TType.LIST, "items", (TType.STRUCT, TItem), False),
        }
        default_spec = [("s", None), ("items", None)]

    b = TCyMemoryBuffer(data)
    result = TPartial()
    cycompact.TCyCompactProtocol(b).read_struct(result)
    assert result.s == "你好"
    assert result.items == full_struct().items
    assert b.getvalue() == b""


def test_skip():
    data = cy_write(lambda p: p.write_struct(full_struct()))
    b = TCyMemoryBuffer(data + b"\x05")
    proto = cycompact.TCyCompactProtocol(b)
    proto.skip(TType.STRUCT)
    assert b.getvalue() == b"\x05"


def test_type_mismatch():
    data = cy_write(lambda p: p.write_struct(
        TItem(id=37, phones=["23424", "235125"])))

    class TMismatch(TPayload):
        thrift_spec = {
            1: (TType.STRING, "id", False),
            2: (TType.LIST, "phones", TType.I32, False),
        }
        default_spec = [("id", None), ("phones", None)]

    result = TMismatch()
    cycompact.TCyCompactProtocol(TCyMemoryBuffer(data)).read_struct(result)
    assert result.id is None
    assert result.phones == []


def test_map_type_mismatch():
    b = TCyMemoryBuffer()
    cycompact.write_val(b, TType.MAP, {1: "a", 2: "b"}, (TType.I32, TType.STRING))
    b.write(b"\x05")
    assert cycompact.read_val(b, TType.MAP, (TType.STRING, TType.STRING)) == {}
    assert b.getvalue() == b"\x05"


def test_message_begin():
    expected = py_write(lambda p: p.write_message_begin("test", 2, 1))
    data = cy_write(lambda p: p.write_message_begin("test", 2, 1))
    assert "82 41 01 04 74 65 73 74" == hexlify(data) == hexlify(expected)

    proto = cycompact.TCyCompactProtocol(TCyMemoryBuffer(data))
    assert proto.read_message_begin() == ("test", 2, 1)


def test_message_begin_negative_seqid():
    data = cy_write(lambda p: p.write_message_begin("a", 1, -1))
    proto = cycompact.TCyCompactProtocol(TCyMemoryBuffer(data))
    assert proto.read_message_begin() == ("a", 1, -1)


def test_message_begin_bad_protocol_id():
    proto = cycompact.TCyCompactProtocol(TCyMemoryBuffer(b"\x80\x21\x01\x00"))
    with pytest.raises(TProtocolException) as exc:
        proto.read_message_begin()
    assert exc.value.type == TProtocolException.BAD_VERSION


def test_message_begin_bad_version():
    proto = cycompact.TCyCompactProtocol(TCyMemoryBuffer(b"\x82\x22\x01\x00"))
    with pytest.raises(TProtocolException) as exc:
        proto.read_message_begin()
    assert exc.value.type == TProtocolException.BAD_VERSION


def test_decode_response():
    data = b"\x0c\xe4\xbd\xa0\xe5\xa5\xbd\xe4\xb8\x96\xe7\x95\x8c"
    assert cycompact.read_val(TCyMemoryBuffer(data), TType.STRING,
                              decode_response=False) == "你好世界".encode()


def test_strict_decode():
    data = b"\x0c\xe4\xbd\xa0\xe5\xa5\x00\xbd\xe4\xb8\x96\xe7\x95\x8c"
    assert cycompact.read_val(TCyMemoryBuffer(data), TType.STRING) == data[1:13]
    with pytest.raises(UnicodeDecodeError):
        cycompact.read_val(TCyMemoryBuffer(data), TType.STRING,
                           strict_decode=True)


@pytest.mark.parametrize("ttype,val", [
    (TType.BYTE, 128),
    (TType.I16, 32768),
    (TType.I16, -32769),
    (TType.I32, 2147483648),
    (TType.I32, -2147483649),
    (TType.I64, 9223372036854775808),
])
def test_integer_limits(ttype, val):
    with pytest.raises(TProtocolException) as exc:
        cycompact.write_val(TCyMemoryBuffer(), ttype, val)
    assert exc.value.type == TProtocolException.INVALID_DATA


def test_varint_too_long():
    b = TCyMemoryBuffer(b"\xff" * 11)
    with pytest.raises(TProtocolException):
        cycompact.read_val(b, TType.I64)


def test_unknown_compact_type():
    b = TCyMemoryBuffer(b"\x1d\x00")
    with pytest.raises(TProtocolException):
        cycompact.TCyCompactProtocol(b).read_struct(TItem())


def test_read_truncated():
    data = cy_write(lambda p: p.write_struct(full_struct()))
    from thriftpy2.transport import TTransportException
    with pytest.raises(TTransportException):
        cycompact.TCyCompactProtocol(
            TCyMemoryBuffer(data[:-5])).read_struct(TAllTypes())


def test_factory():
    factory = cycompact.TCyCompactProtocolFactory(decode_response=False,
                                                  strict_decode=True)
    proto = factory.get_protocol(TCyMemoryBuffer())
    assert isinstance(proto, cycompact.TCyCompactProtocol)
    assert proto.decode_response is False
    assert proto.strict_decode is True
