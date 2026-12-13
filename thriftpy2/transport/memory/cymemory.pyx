# cython: freethreading_compatible = True

from libc.limits cimport INT_MAX
from libc.string cimport memcpy
from libc.stdlib cimport malloc, free
from thriftpy2.transport.cybase cimport (
    TCyBuffer,
    CyTransportBase,
    DEFAULT_BUFFER,
)
from cpython cimport bool, PyObject_GetBuffer, PyBuffer_Release, PyBUF_ANY_CONTIGUOUS, PyBUF_SIMPLE

from .. import TTransportException


cdef class TCyMemoryBuffer(CyTransportBase):
    cdef TCyBuffer buf

    def __init__(self, value=b'', int buf_size=DEFAULT_BUFFER):
        self.trans = None
        self.buf = TCyBuffer(buf_size)

        if value:
            self.setvalue(value)

    cdef int c_read(self, int sz, char* out) except? -1:
        if self.buf.data_size < sz:
            raise TTransportException(TTransportException.END_OF_FILE,
                                      "End of file reading from transport")

        if sz <= 0:
            out[0] = '\0'
        else:
            memcpy(out, self.buf.buf + self.buf.cur, sz)
            self.buf.cur += sz
            self.buf.data_size -= sz

        return sz

    cdef int c_write(self, const char* data, int sz) except -1:
        cdef int r = self.buf.write(sz, data)
        if r == -1:
            raise MemoryError("Write to memory error")
        return 0

    def c_write_buffer(self, const unsigned char[::1] data):
        cdef Py_buffer in_buffer
        PyObject_GetBuffer(data, &in_buffer, PyBUF_SIMPLE | PyBUF_ANY_CONTIGUOUS)
        try:
            # the buffer sizes are int, a longer input must not be truncated
            if in_buffer.len > INT_MAX:
                raise MemoryError("Write to memory error")
            self.c_write(<char *>in_buffer.buf, in_buffer.len)
        finally:
            PyBuffer_Release(&in_buffer)

    cdef _getvalue(self):
        cdef char *out
        cdef int size = self.buf.data_size

        if size <= 0:
            return b''

        out = <char*>malloc(size)
        try:
            memcpy(out, self.buf.buf + self.buf.cur, size)
            return out[:size]
        finally:
            free(out)

    def read(self, sz):
        # short reads are allowed here so this buffer can sit underneath a
        # buffered transport, c_read used by the protocols is exact
        if sz > self.buf.data_size:
            sz = self.buf.data_size
        return self.get_string(sz)

    def write(self, data):
        if isinstance(data, unicode):
            data = (<unicode>data).encode('utf-8')

        self.c_write_buffer(data)

    def is_open(self):
        return True

    def open(self):
        pass

    def close(self):
        pass

    def flush(self):
        pass

    def clean(self):
        self.buf.clean()

    def getvalue(self):
        return self._getvalue()

    def setvalue(self, value):
        if isinstance(value, unicode):
            value = (<unicode>value).encode('utf-8')
        self.buf.clean()
        self.c_write_buffer(value)
