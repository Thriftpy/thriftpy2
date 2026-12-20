import mmap
import sys
from unittest import TestCase, skipIf

from thriftpy2.transport.memory import TMemoryBuffer
from thriftpy2._compat import CYTHON


class MemoryTransport(TestCase):
    @staticmethod
    def trans(data=b'', *args, **kwargs):
        return TMemoryBuffer(data)

    def test_write(self):
        m = self.trans()
        m.write(b"hello world")

        assert b"hello world" == m.getvalue()

    def test_read(self):
        m = self.trans(b"hello world")
        b = m.read(5)

        assert b"hello" == b


if CYTHON:
    from thriftpy2.transport.memory import TCyMemoryBuffer

    class CyMemoryTransport(MemoryTransport):
        @staticmethod
        def trans(*args, **kwargs):
            return TCyMemoryBuffer(*args, **kwargs)

        def test_write_move(self):
            m = self.trans(buf_size=10)
            m.write(b"helloworld")

            m.read(6)
            assert b"orld" == m.getvalue()

            m.write(b"he")
            assert b"orldhe" == m.getvalue()

        def test_write_grow(self):
            m = self.trans(buf_size=10)
            m.write(b"hello world")
            assert b"hello world" == m.getvalue()

            m.read(5)
            m.write(b"hello ")
            assert b" worldhello " == m.getvalue()

        def test_write_move_grow(self):
            m = self.trans(buf_size=10)
            m.write(b"helloworld")

            m.read(6)
            m.write(b"hellowaaa")
            assert b"orldhellowaaa" == m.getvalue()

        @skipIf(sys.maxsize <= 2 ** 32, "needs a 64-bit address space")
        def test_write_size_overflow(self):
            # 1 buffered byte plus 2 ** 31 - 1 new ones does not fit in the
            # int sizes of the buffer, so nothing may be copied into it
            m = self.trans(b"x")
            big = mmap.mmap(-1, 2 ** 31 - 1)
            try:
                with self.assertRaises(MemoryError):
                    m.write(big)
            finally:
                big.close()
            assert b"x" == m.getvalue()

        @skipIf(sys.maxsize <= 2 ** 32, "needs a 64-bit address space")
        def test_write_too_long(self):
            # a length past the int range must fail instead of being
            # truncated into a short or empty write
            for size in (2 ** 31, 2 ** 32 + 1):
                m = self.trans(b"x")
                big = mmap.mmap(-1, size)
                try:
                    with self.assertRaises(MemoryError):
                        m.write(big)
                    with self.assertRaises(MemoryError):
                        m.setvalue(big)
                finally:
                    big.close()

        def test_read(self):
            m = self.trans(b"hello world")
            b = m.read(5)

            assert b"hello" == b
            assert b" world" == m.getvalue()
