# cython: freethreading_compatible = True

import sys

from libc.stdlib cimport free, malloc
from libc.stdint cimport int16_t, int32_t, int64_t
from libc.string cimport memcpy
from cpython cimport PyObject_GetBuffer, PyBuffer_Release, PyBUF_ANY_CONTIGUOUS, PyBUF_SIMPLE
from cpython.bytes cimport PyBytes_AS_STRING, PyBytes_FromStringAndSize
from cpython.unicode cimport (
    PyUnicode_AsUTF8AndSize,
    PyUnicode_AsUTF8String,
    PyUnicode_DecodeUTF8,
)

from thriftpy2.thrift import TDecodeException
from thriftpy2.transport.cybase cimport CyTransportBase, STACK_STRING_LEN

# How deep structs and containers may nest, the outermost struct included,
# before reading, writing or skipping raises RecursionError instead of
# overflowing the native stack. Same default as Apache Thrift.
cdef enum:
    C_DEFAULT_MAX_DEPTH = 64

DEFAULT_MAX_DEPTH = C_DEFAULT_MAX_DEPTH


cdef inline int check_depth(int budget, const char *where) except -1:
    if budget <= 0:
        raise RecursionError(
            "maximum nesting depth exceeded" + (<bytes>where).decode())
    return 0


cdef extern from "Python.h":
    bint PyUnicode_IS_ASCII(object o)


cdef extern from "endian_port.h":
    int16_t htobe16(int16_t n)
    int32_t htobe32(int32_t n)
    int64_t htobe64(int64_t n)
    int16_t be16toh(int16_t n)
    int32_t be32toh(int32_t n)
    int64_t be64toh(int64_t n)

DEF VERSION_MASK = -65536
DEF VERSION_1 = -2147418112
DEF TYPE_MASK = 0x000000ff

ctypedef enum TType:
    T_STOP = 0,
    T_VOID = 1,
    T_BOOL = 2,
    T_BYTE = 3,
    T_I08 = 3,
    T_I16 = 6,
    T_I32 = 8,
    T_U64 = 9,
    T_I64 = 10,
    T_DOUBLE = 4,
    T_STRING = 11,
    T_UTF7 = 11,
    T_NARY = 11
    T_STRUCT = 12,
    T_MAP = 13,
    T_SET = 14,
    T_LIST = 15,
    T_UTF8 = 16,
    T_UTF16 = 17,
    T_BINARY = 18

BIN_TYPES = (T_BINARY, T_STRING)


cdef inline bint is_bin_type(TType ttype) noexcept:
    return ttype == T_STRING or ttype == T_BINARY


cdef inline bint same_type(TType wire_type, TType spec_type) noexcept:
    # string and binary share a wire type, so they are interchangeable
    return wire_type == spec_type or (
        is_bin_type(wire_type) and is_bin_type(spec_type))


class ProtocolError(Exception):
    pass


cdef inline char read_i08(CyTransportBase buf) except? -1:
    cdef char data = 0
    buf.c_read(1, &data)
    return data


cdef inline int16_t read_i16(CyTransportBase buf) except? -1:
    cdef char data[2]
    buf.c_read(2, data)
    return be16toh((<int16_t*>data)[0])


cdef inline int32_t read_i32(CyTransportBase buf) except? -1:
    cdef char data[4]
    buf.c_read(4, data)
    return be32toh((<int32_t*>data)[0])


cdef inline int64_t read_i64(CyTransportBase buf) except? -1:
    cdef char data[8]
    buf.c_read(8, data)
    return be64toh((<int64_t*>data)[0])


cdef inline int write_i08(CyTransportBase buf, char val) except -1:
    buf.c_write(&val, 1)
    return 0


cdef inline int write_i16(CyTransportBase buf, int16_t val) except -1:
    val = htobe16(val)
    buf.c_write(<char*>(&val), 2)
    return 0


cdef inline int write_i32(CyTransportBase buf, int32_t val) except -1:
    val = htobe32(val)
    buf.c_write(<char*>(&val), 4)
    return 0


cdef inline int write_i64(CyTransportBase buf, int64_t val) except -1:
    val = htobe64(val)
    buf.c_write(<char*>(&val), 8)
    return 0


cdef inline int write_double(CyTransportBase buf, double val) except -1:
    cdef int64_t v
    memcpy(&v, &val, 8)
    v = htobe64(v)
    buf.c_write(<char*>(&v), 8)
    return 0


cdef inline int write_string(CyTransportBase buf, bytes val) except -1:
    cdef int val_len = len(val)
    write_i32(buf, val_len)
    buf.c_write(PyBytes_AS_STRING(val), val_len)
    return 0


cdef inline int write_unicode(CyTransportBase buf, str val) except -1:
    cdef:
        const char *data
        Py_ssize_t size

    if PyUnicode_IS_ASCII(val):
        # an ASCII str already holds its UTF-8 form, no copy is made
        data = PyUnicode_AsUTF8AndSize(val, &size)
        write_i32(buf, <int>size)
        buf.c_write(data, <int>size)
        return 0

    # Encode into a temporary bytes instead of PyUnicode_AsUTF8AndSize,
    # which would keep a UTF-8 copy alive on the str object.
    try:
        encoded = PyUnicode_AsUTF8String(val)
    except UnicodeEncodeError:
        # rejected by write_string with a TypeError, as before
        encoded = val
    return write_string(buf, encoded)


cdef inline int write_buffer(CyTransportBase buf, val) except -1:
    cdef Py_buffer in_buffer
    PyObject_GetBuffer(val, &in_buffer, PyBUF_SIMPLE | PyBUF_ANY_CONTIGUOUS)
    try:
        write_i32(buf, in_buffer.len)
        buf.c_write(<char *>in_buffer.buf, in_buffer.len)
    finally:
        PyBuffer_Release(&in_buffer)
    return 0


cdef inline int write_list(CyTransportBase buf, object val, spec,
                           int budget) except -1:
    cdef TType e_type
    cdef int val_len

    if isinstance(spec, int):
        e_type = spec
        e_spec = None
    else:
        e_type = spec[0]
        e_spec = spec[1]

    if e_type == T_BINARY:
        e_type = T_STRING

    val_len = len(val)
    write_i08(buf, e_type)
    write_i32(buf, val_len)

    # scalar elements are written in place instead of dispatching on the
    # type for every element
    if e_type == T_I32:
        for e_val in val:
            write_i32(buf, e_val)
    elif e_type == T_I64:
        for e_val in val:
            write_i64(buf, e_val)
    elif e_type == T_I16:
        for e_val in val:
            write_i16(buf, e_val)
    elif e_type == T_I08:
        for e_val in val:
            write_i08(buf, e_val)
    elif e_type == T_DOUBLE:
        for e_val in val:
            write_double(buf, e_val)
    elif e_type == T_BOOL:
        for e_val in val:
            write_i08(buf, 1 if e_val else 0)
    else:
        for e_val in val:
            c_write_val(buf, e_type, e_val, e_spec, budget)
    return 0


cdef inline int write_dict(CyTransportBase buf, object val, spec,
                           int budget) except -1:
    cdef int val_len
    cdef TType v_type, k_type

    key = spec[0]
    if isinstance(key, int):
        k_type = key
        k_spec = None
    else:
        k_type = key[0]
        k_spec = key[1]

    if k_type == T_BINARY:
        k_type = T_STRING

    value = spec[1]
    if isinstance(value, int):
        v_type = value
        v_spec = None
    else:
        v_type = value[0]
        v_spec = value[1]

    if v_type == T_BINARY:
        v_type = T_STRING

    val_len = len(val)

    write_i08(buf, k_type)
    write_i08(buf, v_type)
    write_i32(buf, val_len)

    for k, v in val.items():
        c_write_val(buf, k_type, k, k_spec, budget)
        c_write_val(buf, v_type, v, v_spec, budget)
    return 0


cdef inline read_struct(CyTransportBase buf, obj, bint decode_response,
                        bint strict_decode, int budget):
    cdef dict field_specs = obj.thrift_spec
    cdef int fid
    cdef TType field_type, ttype
    cdef tuple field_spec
    cdef str name

    check_depth(budget, " while reading a Thrift struct")
    budget -= 1
    while True:
        field_type = <TType>read_i08(buf)
        if field_type == T_STOP:
            break

        fid = read_i16(buf)
        found = field_specs.get(fid)
        if found is None:
            c_skip(buf, field_type, budget)
            continue

        field_spec = found
        ttype = field_spec[0]
        if not same_type(field_type, ttype):
            c_skip(buf, field_type, budget)
            continue

        name = field_spec[1]
        if len(field_spec) <= 3:
            spec = None
        else:
            spec = field_spec[2]

        setattr(obj, name, c_read_val(buf, ttype, spec, decode_response,
                                      strict_decode, budget))

    return obj


cdef inline int write_struct(CyTransportBase buf, obj, int budget) except -1:
    cdef int fid
    cdef TType f_type
    cdef dict thrift_spec = obj.thrift_spec
    cdef tuple field_spec
    cdef str f_name

    check_depth(budget, " while writing a Thrift struct")
    budget -= 1
    for fid, field_spec in thrift_spec.items():
        f_type = field_spec[0]
        f_name = field_spec[1]
        if len(field_spec) <= 3:
            container_spec = None
        else:
            container_spec = field_spec[2]

        v = getattr(obj, f_name, None)
        if v is None:
            continue
        if f_type == T_BINARY:
            write_i08(buf, T_STRING)
        else:
            write_i08(buf, f_type)
        write_i16(buf, fid)
        try:
            c_write_val(buf, f_type, v, container_spec, budget)
        except (TypeError, AttributeError, AssertionError, OverflowError) as e:
            raise TDecodeException(obj.__class__.__name__, fid, f_name, v,
                                   f_type, container_spec)

    write_i08(buf, T_STOP)
    return 0


cdef inline int check_size(int32_t size) except -1:
    if size < 0:
        raise ProtocolError('Negative length %d in a Thrift value' % size)
    return 0


cdef inline bytes c_read_binary(CyTransportBase buf, int32_t size):
    cdef bytes data

    check_size(size)
    if size == 0:
        # never write into the shared empty bytes object
        return b''

    # read straight into a fresh bytes object instead of copying through
    # a temporary buffer
    data = PyBytes_FromStringAndSize(NULL, size)
    buf.c_read(size, PyBytes_AS_STRING(data))
    return data


cdef inline object decode_utf8(char *data, int32_t size, bint strict_decode,
                               object raw):
    try:
        return PyUnicode_DecodeUTF8(data, size, NULL)
    except UnicodeDecodeError:
        if strict_decode:
            raise
        if raw is None:
            return PyBytes_FromStringAndSize(data, size)
        return raw


cdef inline object c_read_string(CyTransportBase buf, int32_t size,
                                 bint strict_decode):
    cdef char string_val[STACK_STRING_LEN]
    cdef bytes data

    check_size(size)
    if size <= STACK_STRING_LEN:
        # decode from the stack, a bytes object is only made when the
        # value is not valid UTF-8
        buf.c_read(size, string_val)
        return decode_utf8(string_val, size, strict_decode, None)

    data = c_read_binary(buf, size)
    return decode_utf8(PyBytes_AS_STRING(data), size, strict_decode, data)


cdef inline int skip_bytes(CyTransportBase buf, int32_t size) except -1:
    cdef char skipped[STACK_STRING_LEN]
    cdef int32_t chunk

    check_size(size)
    while size > 0:
        chunk = size if size < STACK_STRING_LEN else STACK_STRING_LEN
        buf.c_read(chunk, skipped)
        size -= chunk
    return 0


cdef list read_list(CyTransportBase buf, spec, bint decode_response,
                    bint strict_decode, int budget):
    cdef TType v_type, orig_type
    cdef int32_t size, i
    cdef list result

    check_depth(budget, " while reading a Thrift container")
    budget -= 1
    if isinstance(spec, int):
        v_type = spec
        v_spec = None
    else:
        v_type = spec[0]
        v_spec = spec[1]

    orig_type = <TType>read_i08(buf)
    size = read_i32(buf)

    if not same_type(orig_type, v_type):
        for i in range(size):
            c_skip(buf, orig_type, budget)
        return []

    # The list grows as elements arrive rather than being sized up front
    # from the untrusted length. Scalar and string elements are read in
    # place instead of going through c_read_val for every element.
    result = []
    if v_type == T_I32:
        for i in range(size):
            result.append(read_i32(buf))
    elif v_type == T_I64:
        for i in range(size):
            result.append(read_i64(buf))
    elif v_type == T_I16:
        for i in range(size):
            result.append(read_i16(buf))
    elif v_type == T_I08:
        for i in range(size):
            result.append(read_i08(buf))
    elif v_type == T_BOOL:
        for i in range(size):
            result.append(<bint>read_i08(buf))
    elif v_type == T_STRING and decode_response:
        for i in range(size):
            result.append(c_read_string(buf, read_i32(buf), strict_decode))
    elif is_bin_type(v_type):
        for i in range(size):
            result.append(c_read_binary(buf, read_i32(buf)))
    else:
        for i in range(size):
            result.append(c_read_val(buf, v_type, v_spec, decode_response,
                                     strict_decode, budget))
    return result


cdef dict read_map(CyTransportBase buf, spec, bint decode_response,
                   bint strict_decode, int budget):
    cdef TType v_type, k_type, orig_type, orig_key_type
    cdef int32_t size, i
    cdef dict result

    check_depth(budget, " while reading a Thrift container")
    budget -= 1
    key = spec[0]
    if isinstance(key, int):
        k_type = key
        k_spec = None
    else:
        k_type = key[0]
        k_spec = key[1]

    value = spec[1]
    if isinstance(value, int):
        v_type = value
        v_spec = None
    else:
        v_type = value[0]
        v_spec = value[1]

    orig_key_type = <TType>read_i08(buf)
    orig_type = <TType>read_i08(buf)
    size = read_i32(buf)
    if not same_type(orig_key_type, k_type) or not same_type(orig_type, v_type):
        for i in range(size):
            c_skip(buf, orig_key_type, budget)
            c_skip(buf, orig_type, budget)
        return {}

    result = {}
    for i in range(size):
        k = c_read_val(buf, k_type, k_spec, decode_response, strict_decode,
                       budget)
        result[k] = c_read_val(buf, v_type, v_spec, decode_response,
                               strict_decode, budget)
    return result


cdef c_read_val(CyTransportBase buf, TType ttype, spec, bint decode_response,
                bint strict_decode, int budget):
    cdef int64_t n
    cdef double double_value

    if ttype == T_BOOL:
        return <bint>read_i08(buf)

    elif ttype == T_I08:
        return read_i08(buf)

    elif ttype == T_I16:
        return read_i16(buf)

    elif ttype == T_I32:
        return read_i32(buf)

    elif ttype == T_I64:
        return read_i64(buf)

    elif ttype == T_DOUBLE:
        n = read_i64(buf)
        memcpy(&double_value, &n, 8)
        return double_value

    elif ttype == T_BINARY:
        return c_read_binary(buf, read_i32(buf))

    elif ttype == T_STRING:
        if decode_response:
            return c_read_string(buf, read_i32(buf), strict_decode)
        else:
            return c_read_binary(buf, read_i32(buf))

    elif ttype == T_SET or ttype == T_LIST:
        return read_list(buf, spec, decode_response, strict_decode, budget)

    elif ttype == T_MAP:
        return read_map(buf, spec, decode_response, strict_decode, budget)

    elif ttype == T_STRUCT:
        return read_struct(buf, spec(), decode_response, strict_decode, budget)


cdef int c_write_val(CyTransportBase buf, TType ttype, val, spec,
                     int budget) except -1:
    if ttype == T_BOOL:
        write_i08(buf, 1 if val else 0)

    elif ttype == T_I08:
        write_i08(buf, val)

    elif ttype == T_I16:
        write_i16(buf, val)

    elif ttype == T_I32:
        write_i32(buf, val)

    elif ttype == T_I64:
        write_i64(buf, val)

    elif ttype == T_DOUBLE:
        write_double(buf, val)

    elif ttype == T_BINARY:
        if isinstance(val, str):
            val = val.encode()
        write_buffer(buf, val)

    elif ttype == T_STRING:
        # str subclasses such as StrEnum keep going through their encode
        if type(val) is str:
            write_unicode(buf, <str>val)
        elif isinstance(val, bytes):
            write_string(buf, val)
        else:
            try:
                val = val.encode("utf-8")
            except Exception:
                pass
            write_string(buf, val)

    elif ttype == T_SET or ttype == T_LIST:
        check_depth(budget, " while writing a Thrift container")
        write_list(buf, val, spec, budget - 1)

    elif ttype == T_MAP:
        check_depth(budget, " while writing a Thrift container")
        write_dict(buf, val, spec, budget - 1)

    elif ttype == T_STRUCT:
        write_struct(buf, val, budget)

    return 0


cdef int c_skip(CyTransportBase buf, TType ttype, int budget) except -1:
    cdef TType v_type, k_type, f_type
    cdef int32_t size, i

    if ttype == T_BOOL or ttype == T_I08:
        read_i08(buf)
    elif ttype == T_I16:
        read_i16(buf)
    elif ttype == T_I32:
        read_i32(buf)
    elif ttype == T_I64 or ttype == T_DOUBLE:
        read_i64(buf)
    elif ttype == T_STRING or ttype == T_BINARY:
        skip_bytes(buf, read_i32(buf))
    elif ttype == T_SET or ttype == T_LIST:
        check_depth(budget, " while skipping a Thrift container")
        budget -= 1
        v_type = <TType>read_i08(buf)
        size = read_i32(buf)
        for i in range(size):
            c_skip(buf, v_type, budget)
    elif ttype == T_MAP:
        check_depth(budget, " while skipping a Thrift container")
        budget -= 1
        k_type = <TType>read_i08(buf)
        v_type = <TType>read_i08(buf)
        size = read_i32(buf)
        for i in range(size):
            c_skip(buf, k_type, budget)
            c_skip(buf, v_type, budget)
    elif ttype == T_STRUCT:
        check_depth(budget, " while skipping a Thrift struct")
        budget -= 1
        while 1:
            f_type = <TType>read_i08(buf)
            if f_type == T_STOP:
                break
            read_i16(buf)
            c_skip(buf, f_type, budget)
    else:
        raise ProtocolError('Invalid Thrift type %d while skipping a value' % ttype)
    return 0


def skip(CyTransportBase buf, TType ttype):
    c_skip(buf, ttype, DEFAULT_MAX_DEPTH)


def read_val(CyTransportBase buf, TType ttype, decode_response=True,
             strict_decode=False):
    return c_read_val(buf, ttype, None, decode_response, strict_decode,
                      DEFAULT_MAX_DEPTH)


def write_val(CyTransportBase buf, TType ttype, val, spec=None):
    c_write_val(buf, ttype, val, spec, DEFAULT_MAX_DEPTH)


cdef class TCyBinaryProtocol(object):
    cdef public CyTransportBase trans
    cdef public bint strict_read
    cdef public bint strict_write
    cdef public bint decode_response
    cdef public bint strict_decode
    cdef public int max_depth

    def __init__(self, trans, strict_read=True, strict_write=True,
                 decode_response=True, strict_decode=False,
                 max_depth=DEFAULT_MAX_DEPTH):
        self.trans = trans
        self.strict_read = strict_read
        self.strict_write = strict_write
        self.decode_response = decode_response
        self.strict_decode = strict_decode
        self.max_depth = max_depth

    def skip(self, ttype):
        c_skip(self.trans, <TType>(ttype), self.max_depth)

    def read_message_begin(self):
        cdef int32_t size, version, seqid
        cdef TType ttype

        size = read_i32(self.trans)
        if size < 0:
            version = size & VERSION_MASK
            if version != VERSION_1:
                raise ProtocolError('invalid version %d' % version)

            name = c_read_string(self.trans, read_i32(self.trans), False)
            ttype = <TType>(size & TYPE_MASK)
        else:
            if self.strict_read:
                raise ProtocolError('No protocol version header')

            name = c_read_string(self.trans, size, False)
            ttype = <TType>(read_i08(self.trans))

        seqid = read_i32(self.trans)

        return name, ttype, seqid

    def read_message_end(self):
        pass

    def write_message_begin(self, name, TType ttype, int32_t seqid):
        cdef int32_t version = VERSION_1 | ttype
        if self.strict_write:
            write_i32(self.trans, version)
            c_write_val(self.trans, T_STRING, name, None, C_DEFAULT_MAX_DEPTH)
        else:
            c_write_val(self.trans, T_STRING, name, None, C_DEFAULT_MAX_DEPTH)
            write_i08(self.trans, ttype)

        write_i32(self.trans, seqid)

    def write_message_end(self):
        pass

    def read_struct(self, obj):
        try:
            return read_struct(self.trans, obj, self.decode_response,
                               self.strict_decode, self.max_depth)
        except Exception:
            self.trans.clean()
            raise

    def write_struct(self, obj):
        try:
            write_struct(self.trans, obj, self.max_depth)
        except Exception:
            self.trans.clean()
            raise


class TCyBinaryProtocolFactory(object):
    def __init__(self, strict_read=True, strict_write=True,
                 decode_response=True, strict_decode=False,
                 max_depth=DEFAULT_MAX_DEPTH):
        self.strict_read = strict_read
        self.strict_write = strict_write
        self.decode_response = decode_response
        self.strict_decode = strict_decode
        self.max_depth = max_depth

    def get_protocol(self, trans):
        return TCyBinaryProtocol(
            trans, self.strict_read, self.strict_write, self.decode_response,
            self.strict_decode, self.max_depth)
