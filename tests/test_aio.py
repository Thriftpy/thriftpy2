import asyncio
import contextlib
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

import thriftpy2
from thriftpy2.contrib.aio.protocol import (TAsyncBinaryProtocolFactory,
                                            TAsyncCompactProtocolFactory)
from thriftpy2.contrib.aio.socket import TAsyncSocket
from thriftpy2.contrib.aio.transport import (TAsyncBufferedTransportFactory,
                                             TAsyncFramedTransportFactory)
from thriftpy2.rpc import make_aio_client, make_aio_server
from thriftpy2.thrift import TApplicationException
from thriftpy2.transport import TTransportException

TEST_DIR = Path(__file__).parent


if sys.platform == "win32":
    pytest.skip("Unix domain socket is not supported on Windows",
                allow_module_level=True)


addressbook = thriftpy2.load(os.path.join(os.path.dirname(__file__),
                                          "addressbook.thrift"))


class Dispatcher:
    def __init__(self):
        self.ab = addressbook.AddressBook()
        self.ab.people = {}

    async def ping(self):
        return True

    async def hello(self, name):
        return "hello " + name

    async def add(self, person):
        self.ab.people[person.name] = person
        return True

    async def remove(self, name):
        if not name:
            # undeclared exception
            raise ValueError('name cannot be empty')
        try:
            self.ab.people.pop(name)
            return True
        except KeyError:
            raise addressbook.PersonNotExistsError(
                "{0} not exists".format(name))

    async def get(self, name):
        try:
            return self.ab.people[name]
        except KeyError:
            raise addressbook.PersonNotExistsError(
                "{0} not exists".format(name))

    async def book(self):
        return self.ab

    async def get_phonenumbers(self, name, count):
        p = [self.ab.people[name].phones[0]] if name in self.ab.people else []
        return p * count

    async def get_phones(self, name):
        phone_numbers = self.ab.people[name].phones
        return dict((p.type, p.number) for p in phone_numbers)

    async def sleep(self, ms):
        await asyncio.sleep(ms / 1000.0)
        return True


def _create_person():
    phone1 = addressbook.PhoneNumber()
    phone1.type = addressbook.PhoneType.MOBILE
    phone1.number = '555-1212'
    phone2 = addressbook.PhoneNumber()
    phone2.type = addressbook.PhoneType.HOME
    phone2.number = '555-1234'

    # empty struct
    phone3 = addressbook.PhoneNumber()

    alice = addressbook.Person()
    alice.name = "Alice"
    alice.phones = [phone1, phone2, phone3]
    alice.created_at = int(time.time())

    return alice


def _start_in_thread(server, timeout=5.0):
    """Run ``server.serve()`` in a daemon thread and wait until it listens."""
    thread = threading.Thread(target=server.serve, daemon=True)
    thread.start()
    deadline = time.monotonic() + timeout
    while server.server is None:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("aio server failed to start")
        time.sleep(0.01)


class _TestAIO:
    # Base test case for all async tests
    TRANSPORT_FACTORY = NotImplemented
    PROTOCOL_FACTORY = NotImplemented

    @classmethod
    def setup_class(cls):
        cls._start_server()
        cls._start_ipv6_server()
        cls.person = _create_person()

    @classmethod
    def teardown_class(cls):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            for server in (cls.server, cls.ipv6_server):
                try:
                    loop.run_until_complete(server.close())
                except Exception:  # noqa Probably already closed earlier
                    pass
        finally:
            loop.close()

    @classmethod
    def _start_server(cls):
        cls.server = make_aio_server(
            addressbook.AddressBookService,
            Dispatcher(),
            trans_factory=cls.TRANSPORT_FACTORY,
            proto_factory=cls.PROTOCOL_FACTORY,
            loop=asyncio.new_event_loop(),
            **cls.server_kwargs(),
        )
        _start_in_thread(cls.server)

    @classmethod
    def _start_ipv6_server(cls):
        cls.ipv6_server = make_aio_server(
            addressbook.AddressBookService,
            Dispatcher(),
            trans_factory=cls.TRANSPORT_FACTORY,
            proto_factory=cls.PROTOCOL_FACTORY,
            loop=asyncio.new_event_loop(),
            socket_family=socket.AF_INET6,
            **cls.ipv6_server_kwargs(),
        )
        _start_in_thread(cls.ipv6_server)

    @classmethod
    def server_kwargs(cls):
        name = cls.__name__.lower()
        return {'unix_socket': '/tmp/aio_thriftpy_test_{}.sock'.format(name)}

    @classmethod
    def ipv6_server_kwargs(cls):
        name = cls.__name__.lower()
        return {
            'unix_socket': '/tmp/aio_thriftpy_test_{}_ipv6.sock'.format(name)
        }

    @classmethod
    def client_kwargs(cls):
        return cls.server_kwargs()

    @classmethod
    def ipv6_client_kwargs(cls):
        return cls.ipv6_server_kwargs()

    async def client(self, timeout: int = 3000000):
        return await make_aio_client(
            addressbook.AddressBookService,
            trans_factory=self.TRANSPORT_FACTORY,
            proto_factory=self.PROTOCOL_FACTORY,
            timeout=timeout,
            **self.client_kwargs(),
        )

    async def ipv6_client(self, timeout: int = 3000000):
        return await make_aio_client(
            addressbook.AddressBookService,
            trans_factory=self.TRANSPORT_FACTORY,
            proto_factory=self.PROTOCOL_FACTORY,
            timeout=timeout,
            socket_family=socket.AF_INET6,
            **self.ipv6_client_kwargs(),
        )

    @pytest.mark.asyncio
    async def test_void_api(self):
        c = await self.client()
        assert await c.ping() is None
        c.close()

    @pytest.mark.asyncio
    async def test_api_ipv6(self):
        c = await self.ipv6_client()
        assert await c.ping() is None
        c.close()

    @pytest.mark.asyncio
    async def test_string_api(self):
        c = await self.client()
        assert await c.hello("world") == "hello world"
        c.close()

    @pytest.mark.asyncio
    async def test_required_argument(self):
        c = await self.client()
        assert await c.hello("") == "hello "

        with pytest.raises(TApplicationException):
            await c.hello()
        c.close()

    @pytest.mark.asyncio
    async def test_huge_res(self):
        c = await self.client()
        big_str = "world" * 100000
        assert await c.hello(big_str) == "hello " + big_str
        c.close()

    @pytest.mark.asyncio
    async def test_tstruct_req(self):
        c = await self.client()
        assert await c.add(self.person) is True
        c.close()

    @pytest.mark.asyncio
    async def test_tstruct_res(self):
        c = await self.client()
        assert self.person == await c.get("Alice")
        c.close()

    @pytest.mark.asyncio
    async def test_complex_tstruct(self):
        c = await self.client()
        assert len(await c.get_phonenumbers("Alice", 0)) == 0
        assert len(await c.get_phonenumbers("Alice", 1000)) == 1000
        c.close()

    @pytest.mark.asyncio
    async def test_exception(self):
        c = await self.client()
        with pytest.raises(addressbook.PersonNotExistsError):
            await c.remove("Bob")
        c.close()

    @pytest.mark.asyncio
    async def test_undeclared_exception(self):
        c = await self.client()
        with pytest.raises(TTransportException):
            await c.remove('')
        c.close()

    @pytest.mark.asyncio
    async def test_client_socket_timeout(self):
        c = await self.client(timeout=500)
        with pytest.raises(asyncio.TimeoutError):
            await c.sleep(1000)
        c.close()


class SSLServerMixin:

    @classmethod
    def setup_class(cls):
        # bind to port 0 and read back what the kernel picked
        cls.port = 0
        cls.ipv6_port = 0
        super().setup_class()

    @classmethod
    def _start_server(cls):
        super()._start_server()
        cls.port = cls.server.server.sockets[0].getsockname()[1]

    @classmethod
    def _start_ipv6_server(cls):
        super()._start_ipv6_server()
        cls.ipv6_port = cls.ipv6_server.server.sockets[0].getsockname()[1]

    @classmethod
    def server_kwargs(cls):
        return {
            'host': 'localhost',
            'port': cls.port,
            'certfile': TEST_DIR / "ssl/server.pem",
            'keyfile': TEST_DIR / "ssl/server.key",
        }

    @classmethod
    def ipv6_server_kwargs(cls):
        kw = cls.server_kwargs()
        kw['port'] = cls.ipv6_port
        return kw

    @classmethod
    def client_kwargs(cls):
        kw = cls.server_kwargs()
        kw['cafile'] = TEST_DIR / "ssl/CA.pem"
        return kw

    @classmethod
    def ipv6_client_kwargs(cls):
        kw = cls.client_kwargs()
        kw['port'] = cls.ipv6_port
        return kw

    async def client_with_url(self, timeout: int = 3000):
        kw = self.client_kwargs()
        kw['url'] = "thrift://{}:{}".format(kw.pop('host'), kw.pop('port'))
        return await make_aio_client(
            addressbook.AddressBookService,
            trans_factory=self.TRANSPORT_FACTORY,
            proto_factory=self.PROTOCOL_FACTORY,
            timeout=timeout,
            **kw,
        )

    @pytest.mark.asyncio
    async def test_clients(self):
        c1 = await self.client()
        c2 = await self.client_with_url()
        assert await c1.hello("world") == await c2.hello("world")
        c1.close()
        c2.close()


class TestAIOBufferedBinary(_TestAIO):
    TRANSPORT_FACTORY = TAsyncBufferedTransportFactory()
    PROTOCOL_FACTORY = TAsyncBinaryProtocolFactory()


class TestAIOBufferedCompact(_TestAIO):
    TRANSPORT_FACTORY = TAsyncBufferedTransportFactory()
    PROTOCOL_FACTORY = TAsyncCompactProtocolFactory()


class TestAIOFramedBinary(_TestAIO):
    TRANSPORT_FACTORY = TAsyncFramedTransportFactory()
    PROTOCOL_FACTORY = TAsyncBinaryProtocolFactory()


class TestAIOFramedCompact(_TestAIO):
    TRANSPORT_FACTORY = TAsyncFramedTransportFactory()
    PROTOCOL_FACTORY = TAsyncCompactProtocolFactory()


class TestAIOBufferedBinarySSL(SSLServerMixin, TestAIOBufferedBinary):
    pass


class TestAIOBufferedCompactSSL(SSLServerMixin, TestAIOBufferedCompact):
    pass


class TestAIOFramedBinarySSL(SSLServerMixin, TestAIOFramedBinary):
    pass


class TestAIOFramedCompactSSL(SSLServerMixin, TestAIOFramedCompact):
    pass


@pytest.mark.parametrize("use_unix_socket", [False, True])
@pytest.mark.asyncio
async def test_server_client_timeout_is_idle_timeout(use_unix_socket):
    """client_timeout bounds idle time between reads, not connection age."""
    if use_unix_socket:
        server_kwargs = {"unix_socket": "/tmp/aio_thriftpy_idle_timeout.sock"}
    else:
        server_kwargs = {"host": "127.0.0.1", "port": 0}
    server = make_aio_server(
        addressbook.AddressBookService,
        Dispatcher(),
        client_timeout=500,
        loop=asyncio.new_event_loop(),
        **server_kwargs,
    )
    _start_in_thread(server)
    try:
        if use_unix_socket:
            client_kwargs = server_kwargs
        else:
            port = server.trans.raw_sock.getsockname()[1]
            client_kwargs = {"host": "127.0.0.1", "port": port}

        c = await make_aio_client(addressbook.AddressBookService,
                                  **client_kwargs)
        try:
            # a long lived connection that keeps making requests stays open
            for _ in range(5):
                await asyncio.sleep(0.1)
                await c.ping()
            # a request whose handler runs longer than client_timeout
            # is not cut short
            assert await c.sleep(1000) is True
        finally:
            c.close()

        # an idle connection is closed by the server after client_timeout,
        # well before the 3s default that would apply if the value were
        # dropped on the way to the server socket
        if use_unix_socket:
            reader, writer = await asyncio.open_unix_connection(
                server_kwargs["unix_socket"])
        else:
            reader, writer = await asyncio.open_connection(
                "127.0.0.1", port)
        try:
            assert await asyncio.wait_for(reader.read(1), 2) == b""
        finally:
            writer.close()
    finally:
        server.loop.call_soon_threadsafe(server.loop.stop)


@pytest.mark.asyncio
async def test_client_connect_timeout():
    with pytest.raises(TTransportException):
        c = await make_aio_client(
            addressbook.AddressBookService,
            unix_socket='/tmp/test.sock',
            connect_timeout=1000
        )
        await c.hello('test')


async def _slow_io(*args):
    await asyncio.sleep(0.1)
    return b"x"


def _slow_socket(socket_timeout, connect_timeout):
    """Create a connected-like TAsyncSocket whose read and drain take 100ms."""
    sock = TAsyncSocket(socket_timeout=socket_timeout,
                        connect_timeout=connect_timeout)
    sock.reader = AsyncMock(spec=asyncio.StreamReader)
    sock.reader.read.side_effect = _slow_io
    sock.writer = AsyncMock(spec=asyncio.StreamWriter)
    sock.writer.drain.side_effect = _slow_io
    return sock


@pytest.mark.asyncio
async def test_client_read_uses_socket_timeout():
    sock = _slow_socket(socket_timeout=10, connect_timeout=1000)
    with pytest.raises(asyncio.TimeoutError):
        await sock.read(1)


@pytest.mark.asyncio
async def test_client_flush_uses_socket_timeout():
    sock = _slow_socket(socket_timeout=10, connect_timeout=1000)
    with pytest.raises(asyncio.TimeoutError):
        await sock.flush()


@pytest.mark.asyncio
async def test_client_read_without_socket_timeout():
    sock = _slow_socket(socket_timeout=None, connect_timeout=10)
    assert await sock.read(1) == b"x"


@pytest.mark.asyncio
async def test_client_flush_without_socket_timeout():
    sock = _slow_socket(socket_timeout=None, connect_timeout=10)
    await sock.flush()


@pytest.mark.asyncio
async def test_client_open_async_connect_times_out_without_blocking():
    open_started = asyncio.Event()

    async def _stalled_connect(*args, **kwargs):
        open_started.set()
        await asyncio.sleep(10)

    sock = TAsyncSocket(host="127.0.0.1", port=65530,
                        connect_timeout=80, socket_timeout=5000)
    loop = asyncio.get_running_loop()
    ticks = 0

    async def _ticker():
        nonlocal ticks
        await open_started.wait()
        while True:
            await asyncio.sleep(0.005)
            ticks += 1

    ticker_task = asyncio.create_task(_ticker())
    try:
        with patch.object(sock, "sock_factory", side_effect=_stalled_connect), \
                patch.object(loop, "run_in_executor",
                             side_effect=AssertionError("no thread pool")):
            with pytest.raises(TTransportException) as exc_info:
                await sock.open()
    finally:
        ticker_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ticker_task

    assert exc_info.value.type == TTransportException.NOT_OPEN
    assert open_started.is_set()
    assert ticks >= 3
    assert not sock.is_open()
    sock.close()


@pytest.mark.asyncio
async def test_client_open_falls_back_to_socket_timeout_when_connect_unset():
    async def _stalled_connect(*args, **kwargs):
        await asyncio.sleep(10)

    sock = TAsyncSocket(host="127.0.0.1", port=65530,
                        connect_timeout=None, socket_timeout=50)
    with patch.object(sock, "sock_factory", side_effect=_stalled_connect):
        with pytest.raises(TTransportException) as exc_info:
            await asyncio.wait_for(sock.open(), timeout=1.0)
    assert exc_info.value.type == TTransportException.NOT_OPEN
    assert not sock.is_open()


@pytest.mark.asyncio
async def test_client_open_is_cancellable_immediately_without_executor():
    started = asyncio.Event()

    async def _stalled_connect(*args, **kwargs):
        started.set()
        await asyncio.sleep(100)

    sock = TAsyncSocket(host="127.0.0.1", port=65530,
                        connect_timeout=100 * 1000, socket_timeout=100 * 1000)
    loop = asyncio.get_running_loop()

    with patch.object(sock, "sock_factory", side_effect=_stalled_connect), \
            patch.object(loop, "run_in_executor",
                         side_effect=AssertionError("no thread pool")):
        open_task = asyncio.create_task(sock.open())
        started_wait = asyncio.create_task(started.wait())
        done, _ = await asyncio.wait(
            {open_task, started_wait},
            timeout=1.0,
            return_when=asyncio.FIRST_COMPLETED,
        )
        started_wait.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await started_wait
        if open_task in done:
            await open_task
        assert started.is_set()
        open_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(open_task, timeout=1.0)

    assert not sock.is_open()
    sock.close()


@pytest.mark.parametrize("socket_timeout", [5000, None])
@pytest.mark.asyncio
async def test_client_open_ssl_handshake_respects_connect_timeout(
    socket_timeout,
):
    """A stalled TLS handshake bounds on connect_timeout, not socket_timeout."""
    stop = asyncio.Event()

    async def _stall_server(reader, writer):
        try:
            await stop.wait()
        finally:
            writer.close()

    server = await asyncio.start_server(_stall_server, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    sock = TAsyncSocket(host="127.0.0.1", port=port,
                        connect_timeout=50, socket_timeout=socket_timeout,
                        ssl_context=ctx)
    try:
        start = asyncio.get_running_loop().time()
        with pytest.raises(TTransportException) as exc_info:
            await asyncio.wait_for(sock.open(), timeout=1.0)
        elapsed = asyncio.get_running_loop().time() - start
        assert exc_info.value.type == TTransportException.NOT_OPEN
        assert elapsed < 0.8
        assert not sock.is_open()
        sock.close()
    finally:
        stop.set()
        server.close()
        await asyncio.sleep(0)
        await server.wait_closed()


@pytest.mark.asyncio
async def test_client_open_ignores_shorter_socket_timeout():
    """Slow open succeeds within connect_timeout even if socket_timeout < open."""
    closed = False
    mock_writer = AsyncMock(spec=asyncio.StreamWriter)
    mock_writer.get_extra_info.return_value = None
    mock_writer.is_closing.side_effect = lambda: closed

    def _mark_closed():
        nonlocal closed
        closed = True

    mock_writer.close.side_effect = _mark_closed
    mock_reader = AsyncMock(spec=asyncio.StreamReader)

    async def _slow_open(*args, **kwargs):
        await asyncio.sleep(0.06)
        return mock_reader, mock_writer

    sock = TAsyncSocket(host="127.0.0.1", port=9090,
                        connect_timeout=1000, socket_timeout=10)
    with patch.object(sock, "sock_factory", side_effect=_slow_open):
        await sock.open()

    assert sock.reader is mock_reader
    assert sock.writer is mock_writer
    assert sock.is_open()
    sock.close()
    assert not sock.is_open()
    sock.close()
    mock_writer.close.assert_called_once()


@pytest.mark.asyncio
async def test_client_open_failure_leaves_socket_closed():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    unused_port = probe.getsockname()[1]
    probe.close()

    sock = TAsyncSocket(host="127.0.0.1", port=unused_port,
                        connect_timeout=500)
    with pytest.raises(TTransportException) as exc_info:
        await sock.open()
    assert exc_info.value.type == TTransportException.NOT_OPEN
    assert f"('127.0.0.1', {unused_port})" in exc_info.value.message
    assert not sock.is_open()
    sock.close()


@pytest.mark.asyncio
async def test_client_open_cleans_up_writer_if_sock_config_fails():
    mock_writer = AsyncMock(spec=asyncio.StreamWriter)
    mock_raw = Mock()
    mock_raw.setsockopt.side_effect = OSError("setsockopt failed")
    mock_writer.get_extra_info.return_value = mock_raw
    mock_reader = AsyncMock(spec=asyncio.StreamReader)

    async def _open_ok(*args, **kwargs):
        return mock_reader, mock_writer

    sock = TAsyncSocket(host="127.0.0.1", port=9090, connect_timeout=500)
    with patch.object(sock, "sock_factory", side_effect=_open_ok):
        with pytest.raises(TTransportException) as exc_info:
            await sock.open()

    assert exc_info.value.type == TTransportException.NOT_OPEN
    mock_writer.close.assert_called_once()
    assert not sock.is_open()


@pytest.mark.parametrize("connect_timeout", [500, 0, None])
@pytest.mark.asyncio
async def test_client_open_loopback_no_executor_options_and_reopen(
    connect_timeout,
):
    """Unmocked numeric TCP loopback open never uses run_in_executor."""
    async def _noop_server(reader, writer):
        try:
            with contextlib.suppress(ConnectionError):
                await reader.read(1)
        finally:
            writer.close()

    server = await asyncio.start_server(_noop_server, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    loop = asyncio.get_running_loop()
    sock = TAsyncSocket(host="127.0.0.1", port=port,
                        connect_timeout=connect_timeout, socket_timeout=None)
    try:
        with patch.object(loop, "run_in_executor",
                          side_effect=AssertionError("no thread pool")):
            await sock.open()
        assert sock.is_open()
        assert sock.raw_sock is not None
        nodelay = sock.raw_sock.getsockopt(
            socket.IPPROTO_TCP, socket.TCP_NODELAY
        )
        keepalive = sock.raw_sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_KEEPALIVE
        )
        assert nodelay != 0
        assert keepalive != 0

        sock.set_timeout(250)
        assert sock.socket_timeout == 0.25
        assert sock.connect_timeout == 0.25
        assert sock.raw_sock.gettimeout() == 0.0

        # Re-opening closes the previous writer without leaking it.
        first_writer = sock.writer
        with patch.object(loop, "run_in_executor",
                          side_effect=AssertionError("no thread pool")):
            await sock.open()
        assert first_writer.is_closing()
        assert sock.is_open()

        sock.close()
        assert not sock.is_open()
        sock.close()
    finally:
        sock.close()
        server.close()
        await asyncio.sleep(0)
        await server.wait_closed()


@pytest.mark.asyncio
async def test_client_open_unix_socket_options_and_close():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp_dir:
        sock_path = os.path.join(tmp_dir, "aio_open.sock")

        async def _noop_server(reader, writer):
            try:
                with contextlib.suppress(ConnectionError):
                    await reader.read(1)
            finally:
                writer.close()

        server = await asyncio.start_unix_server(_noop_server, path=sock_path)
        sock = TAsyncSocket(unix_socket=sock_path, connect_timeout=500)
        try:
            await sock.open()
            assert sock.is_open()
            assert sock.raw_sock is not None
            keepalive = sock.raw_sock.getsockopt(
                socket.SOL_SOCKET, socket.SO_KEEPALIVE
            )
            assert keepalive != 0
            sock.close()
            assert not sock.is_open()
        finally:
            sock.close()
            server.close()
            await asyncio.sleep(0)
            await server.wait_closed()


@pytest.mark.asyncio
async def test_client_open_preopened_sock_and_set_handle():
    # Pre-opened TCP socket via sock= works end-to-end through open().
    async def _ping_server(reader, writer):
        try:
            writer.write(b"ok")
            await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(_ping_server, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        raw_conn = socket.create_connection(("127.0.0.1", port))
        sock = TAsyncSocket(sock=raw_conn, connect_timeout=500)
        try:
            await sock.open()
            assert sock.is_open()
            assert await sock.read(2) == b"ok"
        finally:
            sock.close()
        assert not sock.is_open()

        # set_handle() on a host/port TAsyncSocket also wraps the given socket.
        raw_conn2 = socket.create_connection(("127.0.0.1", port))
        sock2 = TAsyncSocket(host="127.0.0.1", port=1, connect_timeout=500)
        sock2.set_handle(raw_conn2)
        try:
            await sock2.open()
            assert sock2.is_open()
            assert await sock2.read(2) == b"ok"
        finally:
            sock2.close()
        assert not sock2.is_open()

        # Failure while wrapping a pre-opened socket closes it and raises.
        bad_raw = Mock()
        sock3 = TAsyncSocket(sock=bad_raw, connect_timeout=500)
        with patch.object(sock3, "sock_factory",
                          side_effect=OSError("wrap failed")):
            with pytest.raises(TTransportException) as exc_info:
                await sock3.open()
        assert exc_info.value.type == TTransportException.NOT_OPEN
        bad_raw.close.assert_called_once()
        assert not sock3.is_open()
    finally:
        server.close()
        await asyncio.sleep(0)
        await server.wait_closed()


@pytest.mark.asyncio
async def test_client_open_closes_writer_on_wait_for_completion_race():
    mock_reader = AsyncMock(spec=asyncio.StreamReader)
    mock_writer = AsyncMock(spec=asyncio.StreamWriter)

    async def _fast_open(*args, **kwargs):
        return mock_reader, mock_writer

    async def _racing_wait_for(task, timeout):
        await task
        raise asyncio.TimeoutError

    sock = TAsyncSocket(host="127.0.0.1", port=9090, connect_timeout=50)
    with patch.object(sock, "sock_factory", side_effect=_fast_open), \
            patch("thriftpy2.contrib.aio.socket.asyncio.wait_for",
                  side_effect=_racing_wait_for):
        with pytest.raises(TTransportException) as exc_info:
            await sock.open()

    assert exc_info.value.type == TTransportException.NOT_OPEN
    mock_writer.close.assert_called_once()
    assert not sock.is_open()


def test_client_close_handles_preopened_sock_and_oserror():
    raw = Mock()
    raw.close.side_effect = OSError("already closed")
    sock = TAsyncSocket(sock=raw)
    assert sock.is_open()
    sock.close()
    raw.close.assert_called_once()
    assert not sock.is_open()
    sock.close()
    raw.close.assert_called_once()

    sock2 = TAsyncSocket(host="127.0.0.1", port=9090)
    sock2.writer = Mock()
    sock2.writer.is_closing.return_value = False
    sock2.writer.close.side_effect = OSError("writer error")
    sock2.raw_sock = Mock()
    sock2.close()
    sock2.writer.close.assert_called_once()
    assert sock2.raw_sock is None
    sock2.writer.is_closing.return_value = True
    assert not sock2.is_open()
    sock2.close()
    sock2.writer.close.assert_called_once()


@pytest.mark.asyncio
async def test_client_open_preopened_reopen_cancel_and_no_double_close():
    # 1. Reopening a pre-opened socket with no host/port raises NOT_OPEN cleanly.
    s_open = Mock()
    mock_reader = AsyncMock(spec=asyncio.StreamReader)
    mock_writer = AsyncMock(spec=asyncio.StreamWriter)
    mock_writer.get_extra_info.return_value = None
    mock_writer.is_closing.return_value = False
    sock = TAsyncSocket(sock=s_open)
    with patch.object(sock, "sock_factory", AsyncMock(return_value=(mock_reader, mock_writer))):
        await sock.open()
    sock.close()
    with pytest.raises(TTransportException) as exc_info:
        await sock.open()
    assert exc_info.value.type == TTransportException.NOT_OPEN

    # 2. Cancelling open() on a pre-opened socket before writer adoption closes the raw sock.
    s_cancel = Mock()
    started = asyncio.Event()

    async def _hang(*args, **kwargs):
        started.set()
        await asyncio.sleep(60)

    sock_cancel = TAsyncSocket(sock=s_cancel)
    with patch.object(sock_cancel, "sock_factory", side_effect=_hang):
        task = asyncio.create_task(sock_cancel.open())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    s_cancel.close.assert_called_once()
    assert not sock_cancel.is_open()

    # 3. If _configure_sock fails after writer adoption on a pre-opened socket,
    # only writer.close() runs (no double-close on the pre-opened raw socket).
    s_cfg = Mock()
    cfg_writer = AsyncMock(spec=asyncio.StreamWriter)
    bad_transport_sock = Mock()
    bad_transport_sock.family = socket.AF_INET
    bad_transport_sock.setsockopt.side_effect = OSError("setsockopt failed")
    cfg_writer.get_extra_info.return_value = bad_transport_sock
    sock_cfg = TAsyncSocket(sock=s_cfg)
    with patch.object(sock_cfg, "sock_factory", AsyncMock(return_value=(mock_reader, cfg_writer))):
        with pytest.raises(TTransportException) as exc_info:
            await sock_cfg.open()
    assert exc_info.value.type == TTransportException.NOT_OPEN
    cfg_writer.close.assert_called_once()
    s_cfg.close.assert_not_called()
    assert not sock_cfg.is_open()


class TestDeprecatedTimeoutKwarg:
    """
    Replace TAsyncSocket with a Mock object that raises a RuntimeError
    when called. This allows us to check that timeout vs. socket_timeout
    arguments are properly handled without actually creating the client.

    This class should be removed when the socket_timeout argument is removed.
    """
    def setup_method(self):
        # Create and apply a fresh patch for each test.
        self.patcher = patch(
            'thriftpy2.contrib.aio.rpc.TAsyncSocket',
            side_effect=RuntimeError,
        )
        self.async_sock = self.patcher.start()

    def teardown_method(self):
        self.patcher.stop()

    @pytest.mark.asyncio
    async def test_no_timeout_given(self):
        await self._make_client()
        assert self._given_timeout() == 3000  # Default value

    @pytest.mark.asyncio
    async def test_timeout_given(self):
        await self._make_client(timeout=1234)
        assert self._given_timeout() == 1234

    @pytest.mark.asyncio
    async def test_socket_timeout_given(self):
        await self._make_client(warning=DeprecationWarning, socket_timeout=555)
        assert self._given_timeout() == 555

    @staticmethod
    async def _make_client(warning=None, **kwargs):
        """
        Helper method to create the client and check that the proper warning
        is emitted (if any) and that the patch is properly applied by
        consuming the RuntimeError.
        """
        if warning:
            with pytest.warns(warning),\
                    pytest.raises(RuntimeError):  # Consume error
                await make_aio_client(addressbook.AddressBookService, **kwargs)
        else:
            with pytest.raises(RuntimeError):  # Consume error
                await make_aio_client(addressbook.AddressBookService, **kwargs)

    def _given_timeout(self):
        """Get the timeout provided to TAsyncSocket."""
        try:
            self.async_sock.assert_called_once()
        except AttributeError:  # Python 3.5
            assert self.async_sock.call_count == 1
        _args, kwargs = self.async_sock.call_args
        return kwargs['socket_timeout']
