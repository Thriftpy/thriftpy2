# cython: freethreading_compatible = True

from libc.stdlib cimport free, malloc
from libc.stdint cimport int8_t, int16_t, int32_t, int64_t, uint32_t, uint64_t
from libc.string cimport memcpy
from cpython cimport PyObject_GetBuffer, PyBuffer_Release, PyBUF_ANY_CONTIGUOUS, PyBUF_SIMPLE

from thriftpy2.protocol.exc import TProtocolException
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


cdef enum:
    T_STOP = 0
    T_BOOL = 2
    T_BYTE = 3
    T_DOUBLE = 4
    T_I16 = 6
    T_I32 = 8
    T_I64 = 10
    T_STRING = 11
    T_STRUCT = 12
    T_MAP = 13
    T_SET = 14
    T_LIST = 15
    T_BINARY = 18

cdef enum:
    C_STOP = 0x00
    C_TRUE = 0x01
    C_FALSE = 0x02
    C_BYTE = 0x03
    C_I16 = 0x04
    C_I32 = 0x05
    C_I64 = 0x06
    C_DOUBLE = 0x07
    C_BINARY = 0x08
    C_LIST = 0x09
    C_SET = 0x0A
    C_MAP = 0x0B
    C_STRUCT = 0x0C

cdef enum:
    COMPACT_PROTOCOL_ID = 0x82
    COMPACT_VERSION = 1
    VERSION_MASK = 0x1f
    TYPE_BITS = 0x07
    TYPE_SHIFT_AMOUNT = 5
    MAX_VARINT_SHIFT = 63


cdef inline bint is_bin_type(int ttype):
    return ttype == T_STRING or ttype == T_BINARY


cdef inline bint type_compatible(int wire_type, int spec_type):
    return wire_type == spec_type or (is_bin_type(wire_type) and is_bin_type(spec_type))


cdef inline int to_ctype(int ttype) except -1:
    if ttype == T_STOP:
        return C_STOP
    elif ttype == T_BOOL:
        return C_TRUE
    elif ttype == T_BYTE:
        return C_BYTE
    elif ttype == T_I16:
        return C_I16
    elif ttype == T_I32:
        return C_I32
    elif ttype == T_I64:
        return C_I64
    elif ttype == T_DOUBLE:
        return C_DOUBLE
    elif ttype == T_STRING or ttype == T_BINARY:
        return C_BINARY
    elif ttype == T_STRUCT:
        return C_STRUCT
    elif ttype == T_LIST:
        return C_LIST
    elif ttype == T_SET:
        return C_SET
    elif ttype == T_MAP:
        return C_MAP
    raise TProtocolException(TProtocolException.INVALID_DATA,
                             f"Unknown thrift type: {ttype}")


cdef inline int to_ttype(int ctype) except -1:
    if ctype == C_STOP:
        return T_STOP
    elif ctype == C_TRUE or ctype == C_FALSE:
        return T_BOOL
    elif ctype == C_BYTE:
        return T_BYTE
    elif ctype == C_I16:
        return T_I16
    elif ctype == C_I32:
        return T_I32
    elif ctype == C_I64:
        return T_I64
    elif ctype == C_DOUBLE:
        return T_DOUBLE
    elif ctype == C_BINARY:
        return T_BINARY
    elif ctype == C_LIST:
        return T_LIST
    elif ctype == C_SET:
        return T_SET
    elif ctype == C_MAP:
        return T_MAP
    elif ctype == C_STRUCT:
        return T_STRUCT
    raise TProtocolException(TProtocolException.INVALID_DATA,
                             f"Invalid compact type {ctype}")


cdef int raise_int_limit(int bits) except -1:
    if bits == 8:
        msg = "i8 requires -128 <= number <= 127"
    elif bits == 16:
        msg = "i16 requires -32768 <= number <= 32767"
    elif bits == 32:
        msg = "i32 requires -2147483648 <= number <= 2147483647"
    else:
        msg = "i64 requires -9223372036854775808 <= number <= 9223372036854775807"
    raise TProtocolException(TProtocolException.INVALID_DATA, msg)


cdef inline int64_t check_int(object val, int bits) except? -1:
    cdef int64_t n
    try:
        n = val
    except OverflowError:
        raise_int_limit(bits)

    # a value is in range when truncating it to the target width is lossless
    if bits == 8:
        if n != <int8_t>n:
            raise_int_limit(bits)
    elif bits == 16:
        if n != <int16_t>n:
            raise_int_limit(bits)
    elif bits == 32:
        if n != <int32_t>n:
            raise_int_limit(bits)
    return n


cdef inline uint64_t to_zigzag(int64_t n):
    return (<uint64_t>n << 1) ^ <uint64_t>(n >> 63)


cdef inline int64_t from_zigzag(uint64_t n):
    return <int64_t>((n >> 1) ^ (~(n & 1) + 1))


# ---- write helpers ----

cdef inline int write_ubyte(CyTransportBase buf, int val) except -1:
    cdef char data = <char>(val & 0xff)
    buf.c_write(&data, 1)
    return 0


cdef inline int write_varint(CyTransportBase buf, uint64_t n) except -1:
    cdef char out[10]
    cdef int idx = 0

    while n & ~(<uint64_t>0x7f):
        out[idx] = <char>((n & 0x7f) | 0x80)
        n >>= 7
        idx += 1
    out[idx] = <char>n
    buf.c_write(out, idx + 1)
    return 0


cdef inline int write_double(CyTransportBase buf, double val) except -1:
    cdef uint64_t v
    cdef char out[8]
    cdef int i

    memcpy(&v, &val, 8)
    for i in range(8):
        out[i] = <char>(v & 0xff)
        v >>= 8
    buf.c_write(out, 8)
    return 0


cdef inline int write_bytes(CyTransportBase buf, val) except -1:
    cdef Py_buffer in_buffer

    PyObject_GetBuffer(val, &in_buffer, PyBUF_SIMPLE | PyBUF_ANY_CONTIGUOUS)
    try:
        if in_buffer.len > 0x7fffffff:
            raise TProtocolException(TProtocolException.SIZE_LIMIT,
                                     f"Size {in_buffer.len} exceeds the limit")
        write_varint(buf, <uint64_t>in_buffer.len)
        buf.c_write(<char*>in_buffer.buf, <int>in_buffer.len)
    finally:
        PyBuffer_Release(&in_buffer)
    return 0


cdef inline int write_field_header(CyTransportBase buf, int ctype, int fid,
                                   int last_fid) except -1:
    cdef int delta = fid - last_fid

    if 0 < delta <= 15:
        write_ubyte(buf, (delta << 4) | ctype)
    else:
        if fid != <int16_t>fid:
            raise_int_limit(16)
        write_ubyte(buf, ctype)
        write_varint(buf, to_zigzag(fid))
    return 0


cdef inline int write_collection_begin(CyTransportBase buf, int e_type,
                                       Py_ssize_t size) except -1:
    cdef int ctype = to_ctype(e_type)

    if size <= 14:
        write_ubyte(buf, (<int>size << 4) | ctype)
    else:
        write_ubyte(buf, 0xf0 | ctype)
        write_varint(buf, <uint64_t>size)
    return 0


cdef write_struct(CyTransportBase buf, obj, int budget):
    cdef dict thrift_spec = obj.thrift_spec
    cdef tuple field_spec
    cdef int fid
    cdef int last_fid = 0
    cdef int f_type

    check_depth(budget, " while writing a Thrift struct")
    budget -= 1
    for fid_obj, field_spec in thrift_spec.items():
        if fid_obj is None:
            continue
        fid = fid_obj
        f_type = field_spec[0]
        f_name = field_spec[1]
        if len(field_spec) <= 3:
            container_spec = None
        else:
            container_spec = field_spec[2]

        val = getattr(obj, f_name, None)
        if val is None:
            continue

        if f_type == T_BOOL:
            # booleans are folded into the field header
            write_field_header(buf, C_TRUE if val else C_FALSE, fid, last_fid)
        else:
            write_field_header(buf, to_ctype(f_type), fid, last_fid)
            c_write_val(buf, f_type, val, container_spec, budget)
        last_fid = fid

    write_ubyte(buf, C_STOP)


cdef c_write_val(CyTransportBase buf, int ttype, val, spec, int budget):
    cdef int e_type, k_type, v_type
    cdef Py_ssize_t size

    if ttype == T_BOOL:
        write_ubyte(buf, C_TRUE if val else C_FALSE)

    elif ttype == T_BYTE:
        write_ubyte(buf, <int>check_int(val, 8))

    elif ttype == T_I16:
        write_varint(buf, to_zigzag(check_int(val, 16)))

    elif ttype == T_I32:
        write_varint(buf, to_zigzag(check_int(val, 32)))

    elif ttype == T_I64:
        write_varint(buf, to_zigzag(check_int(val, 64)))

    elif ttype == T_DOUBLE:
        write_double(buf, val)

    elif ttype == T_BINARY:
        if isinstance(val, str):
            val = val.encode()
        write_bytes(buf, val)

    elif ttype == T_STRING:
        if not isinstance(val, bytes):
            val = val.encode("utf-8")
        write_bytes(buf, val)

    elif ttype == T_LIST or ttype == T_SET:
        check_depth(budget, " while writing a Thrift container")
        budget -= 1
        if isinstance(spec, tuple):
            e_type = spec[0]
            e_spec = spec[1]
        else:
            e_type = spec
            e_spec = None

        write_collection_begin(buf, e_type, len(val))
        for e_val in val:
            c_write_val(buf, e_type, e_val, e_spec, budget)

    elif ttype == T_MAP:
        check_depth(budget, " while writing a Thrift container")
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

        size = len(val)
        if size == 0:
            write_ubyte(buf, 0)
        else:
            write_varint(buf, <uint64_t>size)
            write_ubyte(buf, (to_ctype(k_type) << 4) | to_ctype(v_type))
            for k, v in val.items():
                c_write_val(buf, k_type, k, k_spec, budget)
                c_write_val(buf, v_type, v, v_spec, budget)

    elif ttype == T_STRUCT:
        write_struct(buf, val, budget)


# ---- read helpers ----

cdef inline int read_ubyte(CyTransportBase buf) except -1:
    cdef unsigned char data = 0
    buf.c_read(1, <char*>&data)
    return data


cdef inline int read_varint(CyTransportBase buf, uint64_t *out) except -1:
    cdef uint64_t result = 0
    cdef int shift = 0
    cdef int byte

    while True:
        if shift > MAX_VARINT_SHIFT:
            raise TProtocolException(TProtocolException.INVALID_DATA,
                                     "Variable-length int over 10 bytes")
        byte = read_ubyte(buf)
        result |= <uint64_t>(byte & 0x7f) << shift
        if not byte & 0x80:
            break
        shift += 7

    out[0] = result
    return 0


cdef inline int64_t read_int(CyTransportBase buf) except? -1:
    cdef uint64_t n
    read_varint(buf, &n)
    return from_zigzag(n)


cdef inline int32_t read_size(CyTransportBase buf) except -1:
    cdef uint64_t n
    read_varint(buf, &n)
    if n > 0x7fffffff:
        raise TProtocolException(TProtocolException.SIZE_LIMIT,
                                 f"Size {n} exceeds the limit")
    return <int32_t>n


cdef inline double read_double(CyTransportBase buf) except? -1:
    cdef unsigned char data[8]
    cdef uint64_t v = 0
    cdef double val
    cdef int i

    buf.c_read(8, <char*>data)
    for i in range(7, -1, -1):
        v = (v << 8) | data[i]
    memcpy(&val, &v, 8)
    return val


cdef inline read_binary(CyTransportBase buf, int32_t size):
    cdef char string_val[STACK_STRING_LEN]
    cdef char *data

    if size == 0:
        return b''

    if size > STACK_STRING_LEN:
        data = <char*>malloc(size)
        if data == NULL:
            raise MemoryError()
        try:
            buf.c_read(size, data)
            return data[:size]
        finally:
            free(data)

    buf.c_read(size, string_val)
    return string_val[:size]


cdef inline read_string(CyTransportBase buf, bint decode_response, bint strict_decode):
    py_data = read_binary(buf, read_size(buf))
    if not decode_response:
        return py_data

    try:
        return py_data.decode("utf-8")
    except UnicodeDecodeError:
        if strict_decode:
            raise
        return py_data


cdef inline int skip_bytes(CyTransportBase buf, int32_t size) except -1:
    cdef char tmp[STACK_STRING_LEN]
    cdef int32_t chunk

    while size > 0:
        chunk = size if size < STACK_STRING_LEN else STACK_STRING_LEN
        buf.c_read(chunk, tmp)
        size -= chunk
    return 0


cdef int read_collection_begin(CyTransportBase buf, int *e_type,
                               int32_t *size) except -1:
    cdef int size_type = read_ubyte(buf)

    size[0] = size_type >> 4
    if size[0] == 15:
        size[0] = read_size(buf)
    e_type[0] = to_ttype(size_type & 0x0f) if size[0] > 0 else T_STOP
    return 0


cdef int read_map_begin(CyTransportBase buf, int *k_type, int *v_type,
                        int32_t *size) except -1:
    cdef int types

    size[0] = read_size(buf)
    if size[0] > 0:
        types = read_ubyte(buf)
        k_type[0] = to_ttype(types >> 4)
        v_type[0] = to_ttype(types & 0x0f)
    else:
        k_type[0] = T_STOP
        v_type[0] = T_STOP
    return 0


cdef int read_field_header(CyTransportBase buf, int *ctype, int *fid,
                           int last_fid) except -1:
    cdef int header = read_ubyte(buf)
    cdef int delta

    ctype[0] = header & 0x0f
    if ctype[0] == C_STOP:
        return 0

    delta = header >> 4
    if delta == 0:
        fid[0] = <int16_t>read_int(buf)
    else:
        fid[0] = last_fid + delta
    return 0


cdef inline int skip_field(CyTransportBase buf, int ctype, int budget) except -1:
    # a boolean field carries its value in the field header
    if ctype != C_TRUE and ctype != C_FALSE:
        c_skip(buf, to_ttype(ctype), budget)
    return 0


cdef int c_skip(CyTransportBase buf, int ttype, int budget) except -1:
    cdef int k_type, v_type
    cdef int ctype = 0, fid = 0, last_fid = 0
    cdef int32_t size, i

    if ttype == T_BOOL or ttype == T_BYTE:
        read_ubyte(buf)
    elif ttype == T_I16 or ttype == T_I32 or ttype == T_I64:
        read_int(buf)
    elif ttype == T_DOUBLE:
        skip_bytes(buf, 8)
    elif ttype == T_STRING or ttype == T_BINARY:
        skip_bytes(buf, read_size(buf))
    elif ttype == T_STRUCT:
        check_depth(budget, " while skipping a Thrift struct")
        budget -= 1
        while True:
            read_field_header(buf, &ctype, &fid, last_fid)
            if ctype == C_STOP:
                break
            last_fid = fid
            skip_field(buf, ctype, budget)
    elif ttype == T_LIST or ttype == T_SET:
        check_depth(budget, " while skipping a Thrift container")
        budget -= 1
        read_collection_begin(buf, &v_type, &size)
        for i in range(size):
            c_skip(buf, v_type, budget)
    elif ttype == T_MAP:
        check_depth(budget, " while skipping a Thrift container")
        budget -= 1
        read_map_begin(buf, &k_type, &v_type, &size)
        for i in range(size):
            c_skip(buf, k_type, budget)
            c_skip(buf, v_type, budget)
    elif ttype == T_STOP:
        raise TProtocolException(TProtocolException.INVALID_DATA,
                                 "Cannot skip STOP as a Thrift value")
    else:
        raise TProtocolException(
            TProtocolException.INVALID_DATA,
            f"Invalid type {ttype} while skipping a Thrift value")
    return 0


cdef read_struct(CyTransportBase buf, obj, bint decode_response,
                 bint strict_decode, int budget):
    cdef dict field_specs = obj.thrift_spec
    cdef tuple field_spec
    cdef int ctype = 0, fid = 0, last_fid = 0
    cdef int wire_type, f_type

    check_depth(budget, " while reading a Thrift struct")
    budget -= 1
    while True:
        read_field_header(buf, &ctype, &fid, last_fid)
        if ctype == C_STOP:
            break
        last_fid = fid

        field_spec = field_specs.get(fid)
        if field_spec is None:
            skip_field(buf, ctype, budget)
            continue

        wire_type = to_ttype(ctype)
        f_type = field_spec[0]
        if not type_compatible(wire_type, f_type):
            skip_field(buf, ctype, budget)
            continue

        if f_type == T_BOOL:
            val = ctype == C_TRUE
        else:
            spec = field_spec[2] if len(field_spec) > 3 else None
            val = c_read_val(buf, f_type, spec, decode_response, strict_decode,
                             budget)
        setattr(obj, field_spec[1], val)

    return obj


cdef c_read_val(CyTransportBase buf, int ttype, spec, bint decode_response,
                bint strict_decode, int budget):
    cdef int e_type, k_type, v_type, wire_k_type, wire_v_type
    cdef int32_t size, i

    if ttype == T_BOOL:
        return read_ubyte(buf) == C_TRUE

    elif ttype == T_BYTE:
        return <int8_t>read_ubyte(buf)

    elif ttype == T_I16 or ttype == T_I32 or ttype == T_I64:
        return read_int(buf)

    elif ttype == T_DOUBLE:
        return read_double(buf)

    elif ttype == T_BINARY:
        return read_binary(buf, read_size(buf))

    elif ttype == T_STRING:
        return read_string(buf, decode_response, strict_decode)

    elif ttype == T_LIST or ttype == T_SET:
        check_depth(budget, " while reading a Thrift container")
        budget -= 1
        if isinstance(spec, tuple):
            v_type = spec[0]
            v_spec = spec[1]
        else:
            v_type = spec
            v_spec = None

        read_collection_begin(buf, &e_type, &size)
        if size == 0:
            return []
        if not type_compatible(e_type, v_type):
            for i in range(size):
                c_skip(buf, e_type, budget)
            return []

        return [c_read_val(buf, v_type, v_spec, decode_response, strict_decode,
                           budget)
                for i in range(size)]

    elif ttype == T_MAP:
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

        read_map_begin(buf, &wire_k_type, &wire_v_type, &size)
        if size == 0:
            return {}
        if not (type_compatible(wire_k_type, k_type)
                and type_compatible(wire_v_type, v_type)):
            for i in range(size):
                c_skip(buf, wire_k_type, budget)
                c_skip(buf, wire_v_type, budget)
            return {}

        result = {}
        for i in range(size):
            k_val = c_read_val(buf, k_type, k_spec, decode_response,
                               strict_decode, budget)
            result[k_val] = c_read_val(buf, v_type, v_spec, decode_response,
                                       strict_decode, budget)
        return result

    elif ttype == T_STRUCT:
        return read_struct(buf, spec(), decode_response, strict_decode, budget)


def skip(CyTransportBase buf, int ttype):
    c_skip(buf, ttype, DEFAULT_MAX_DEPTH)


def read_val(CyTransportBase buf, int ttype, spec=None, decode_response=True,
             strict_decode=False):
    return c_read_val(buf, ttype, spec, decode_response, strict_decode,
                      DEFAULT_MAX_DEPTH)


def write_val(CyTransportBase buf, int ttype, val, spec=None):
    c_write_val(buf, ttype, val, spec, DEFAULT_MAX_DEPTH)


cdef class TCyCompactProtocol(object):
    """Compact implementation of the Thrift protocol driver, in Cython.

    Wire compatible with :class:`thriftpy2.protocol.compact.TCompactProtocol`,
    but requires a Cython transport such as ``TCyBufferedTransport``.
    """
    cdef public CyTransportBase trans
    cdef public bint decode_response
    cdef public bint strict_decode
    cdef public int max_depth

    PROTOCOL_ID = COMPACT_PROTOCOL_ID
    VERSION = COMPACT_VERSION

    def __init__(self, trans, decode_response=True, strict_decode=False,
                 max_depth=DEFAULT_MAX_DEPTH):
        self.trans = trans
        self.decode_response = decode_response
        self.strict_decode = strict_decode
        self.max_depth = max_depth

    def skip(self, ttype):
        c_skip(self.trans, ttype, self.max_depth)

    def read_message_begin(self):
        cdef int proto_id, ver_type, version, ttype
        cdef uint64_t seqid

        proto_id = read_ubyte(self.trans)
        if proto_id != COMPACT_PROTOCOL_ID:
            raise TProtocolException(
                TProtocolException.BAD_VERSION,
                f'Bad protocol id in the message: {proto_id}')

        ver_type = read_ubyte(self.trans)
        ttype = (ver_type >> TYPE_SHIFT_AMOUNT) & TYPE_BITS
        version = ver_type & VERSION_MASK
        if version != COMPACT_VERSION:
            raise TProtocolException(
                TProtocolException.BAD_VERSION,
                f'Bad version: {version} (expect {COMPACT_VERSION})')

        read_varint(self.trans, &seqid)
        name = read_string(self.trans, self.decode_response, self.strict_decode)
        return name, ttype, <int32_t><uint32_t>seqid

    def read_message_end(self):
        pass

    def write_message_begin(self, name, int ttype, int32_t seqid):
        write_ubyte(self.trans, COMPACT_PROTOCOL_ID)
        write_ubyte(self.trans, COMPACT_VERSION | (ttype << TYPE_SHIFT_AMOUNT))
        write_varint(self.trans, <uint32_t>seqid)
        c_write_val(self.trans, T_STRING, name, None, DEFAULT_MAX_DEPTH)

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


class TCyCompactProtocolFactory(object):
    def __init__(self, decode_response=True, strict_decode=False,
                 max_depth=DEFAULT_MAX_DEPTH):
        self.decode_response = decode_response
        self.strict_decode = strict_decode
        self.max_depth = max_depth

    def get_protocol(self, trans):
        return TCyCompactProtocol(trans, self.decode_response,
                                  self.strict_decode, self.max_depth)
