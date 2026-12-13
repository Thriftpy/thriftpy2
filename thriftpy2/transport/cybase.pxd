# cython: freethreading_compatible = True

cdef enum:
    DEFAULT_BUFFER = 4096
    STACK_STRING_LEN = 4096

cdef class TCyBuffer(object):
    cdef:
        char *buf
        int cur, buf_size, data_size

        void move_to_start(self)
        void clean(self)
        int write(self, int sz, const char *value)
        int grow(self, int min_size)
        int read_trans(self, trans, int sz, char *out) except -3


cdef class CyTransportBase(object):
    cdef object trans

    # These return C ints so the protocol hot paths never box a result,
    # failures are reported by raising. c_read returns its size, which
    # may legitimately be -1 when a caller passes it through, so its
    # error value is not exclusive.
    cdef int c_read(self, int sz, char* out) except? -1
    cdef int c_write(self, const char* data, int sz) except -1
    cdef int c_flush(self) except -1

    cdef get_string(self, int sz)
