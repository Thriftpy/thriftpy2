from __future__ import annotations

import asyncio
import errno
import os
import socket
import ssl
import struct
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from thriftpy2.transport import TTransportException
from thriftpy2.transport._ssl import (
    create_thriftpy_context,
    RESTRICTED_SERVER_CIPHERS,
    DEFAULT_CIPHERS
)

from .transport.base import TAsyncTransportBase


MAC_OR_BSD = sys.platform == 'darwin' or sys.platform.startswith('freebsd')


class TAsyncSocket(TAsyncTransportBase):
    """Socket implementation for client side."""

    def __init__(self, host: str | None = None, port: int | None = None,
                 unix_socket: str | None = None,
                 sock: socket.socket | None = None,
                 socket_family: socket.AddressFamily = socket.AF_INET,
                 socket_timeout: float | None = 3000,
                 connect_timeout: float | None = None,
                 ssl_context: ssl.SSLContext | None = None,
                 validate: bool = True,
                 cafile: str | None = None, capath: str | None = None,
                 certfile: str | None = None, keyfile: str | None = None,
                 ciphers: str | None = DEFAULT_CIPHERS) -> None:
        """Initialize a TSocket

        TSocket can be initialized in 3 ways:
        * host + port. can configure to use AF_INET/AF_INET6
        * unix_socket
        * socket. should pass already opened socket here.

        @param host(str)    The host to connect to.
        @param port(int)    The (TCP) port to connect to.
        @param unix_socket(str) The filename of a unix socket to connect to.
        @param sock(socket)     Initialize with opened socket directly.
            If this param used, the host, port and unix_socket params will
            be ignored.
        @param socket_family(str) socket.AF_INET or socket.AF_INET6. only
            take effect when using host/port
        @param socket_timeout   socket timeout in ms
        @param connect_timeout  connect timeout in ms, covering address
            resolution, TCP/Unix connect, and TLS handshake; defaults to
            socket_timeout if not set.
        @param validate(bool)       Set to False to disable SSL certificate
            validation and hostname validation. Default enabled.
        @param cafile(str)          Path to a file of concatenated CA
            certificates in PEM format.
        @param capath(str)           path to a directory containing several CA
            certificates in PEM format, following an OpenSSL specific layout.
        @param certfile(str)        The certfile string must be the path to a
            single file in PEM format containing the certificate as well as
            any number of CA certificates needed to establish the
            certificate’s authenticity.
        @param keyfile(str)         The keyfile string, if not present,
            the private key will be taken from certfile as well.
        @param ciphers(list<str>)   The cipher suites to allow
        @param ssl_context(SSLContext)  Customize the SSLContext, can be used
            to persist SSLContext object. Caution it's easy to get wrong, only
            use if you know what you're doing.
        """
        self.sock_factory: Callable[
            ..., Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]
        ]
        self._preopened_sock: bool = False
        if sock:
            self.unix_socket = None
            self.host = None
            self.port = None
            self.raw_sock = sock
            self.sock_factory = asyncio.open_connection
            self._preopened_sock = True
        elif unix_socket:
            self.unix_socket = unix_socket
            self.host = None
            self.port = None
            self.raw_sock = None
            self.sock_factory = asyncio.open_unix_connection
        else:
            self.unix_socket = None
            self.host = host
            self.port = port
            self.raw_sock = None
            self.sock_factory = asyncio.open_connection

        self.socket_family = socket_family
        self.socket_timeout = socket_timeout / 1000 if socket_timeout else None
        self.connect_timeout = connect_timeout / 1000 if connect_timeout \
            else self.socket_timeout

        if ssl_context:
            self.ssl_context = ssl_context
            self.server_hostname = host
        elif certfile or keyfile:
            self.server_hostname = host
            self.ssl_context = create_thriftpy_context(server_side=False,
                                                       ciphers=ciphers)

            if cafile or capath:
                self.ssl_context.load_verify_locations(cafile=cafile,
                                                       capath=capath)

            if certfile:
                self.ssl_context.load_cert_chain(certfile, keyfile=keyfile)

            if not validate:
                self.ssl_context.check_hostname = False
                self.ssl_context.verify_mode = ssl.CERT_NONE
        else:
            self.ssl_context = None
            self.server_hostname = None

    def _configure_sock(self, sock: Any) -> None:
        unix_family = getattr(socket, 'AF_UNIX', None)
        is_unix = bool(self.unix_socket) or (
            unix_family is not None and getattr(sock, 'family', None) == unix_family
        )
        if not is_unix:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        # socket options
        linger = struct.pack('ii', 0, 0)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

    def set_handle(self, sock: socket.socket) -> None:
        self.raw_sock = sock
        self._preopened_sock = True

    def set_timeout(self, ms: float | None) -> None:
        """Backward compat api, will bind the timeout to both connect_timeout
        and socket_timeout.
        """
        self.socket_timeout = ms / 1000 if (ms and ms > 0) else None
        self.connect_timeout = self.socket_timeout

    def is_open(self) -> bool:
        if self.raw_sock is not None:
            return True
        writer = getattr(self, 'writer', None)
        return writer is not None and not writer.is_closing()

    async def open(self) -> None:
        """Open the async connection using ``self.sock_factory``.

        ``self.sock_factory`` is awaited directly with ``host``/``port``/
        ``family`` (for TCP) or ``path`` (for Unix sockets) under
        ``self.connect_timeout`` so connection setup is non-blocking and
        cancellable.
        """
        preopened = self._preopened_sock and self.raw_sock is not None
        if not preopened and self.is_open():
            self.close()
        if (
            not preopened
            and not self.unix_socket
            and (self.host is None or self.port is None)
        ):
            raise TTransportException(
                type=TTransportException.NOT_OPEN,
                message="Cannot open socket without host/port, unix_socket, or pre-opened handle",
            )

        addr = self.unix_socket or (self.host, self.port)
        transport_adopted = False

        try:
            kwargs: dict[str, Any] = {'ssl': self.ssl_context}
            if self.server_hostname:
                kwargs['server_hostname'] = self.server_hostname

            if preopened:
                coro = self.sock_factory(sock=self.raw_sock, **kwargs)
            elif self.unix_socket:
                coro = self.sock_factory(path=self.unix_socket, **kwargs)
            else:
                coro = self.sock_factory(
                    host=self.host,
                    port=self.port,
                    family=self.socket_family,
                    **kwargs,
                )

            connect_task = asyncio.ensure_future(coro)
            try:
                reader, writer = await asyncio.wait_for(
                    connect_task,
                    self.connect_timeout or None,
                )
            except BaseException:
                # Cancel if still pending, or close any completed writer that
                # raced with wait_for cancellation (Python 3.10/3.11) so it
                # cannot leak.
                if not connect_task.done():
                    connect_task.cancel()
                elif (
                    not connect_task.cancelled()
                    and connect_task.exception() is None
                ):
                    _, leaked_writer = connect_task.result()
                    leaked_writer.close()
                    transport_adopted = True
                    self.raw_sock = None
                    self._preopened_sock = False
                raise

            # Once writer is constructed, asyncio owns the underlying fd.
            transport_adopted = True
            self._preopened_sock = False
            try:
                raw_sock = writer.get_extra_info('socket')
                if raw_sock is not None:
                    self._configure_sock(raw_sock)
            except BaseException:
                self.raw_sock = None
                writer.close()
                raise

            self.reader, self.writer = reader, writer
            self.raw_sock = raw_sock

        except (socket.error, OSError, asyncio.TimeoutError) as exc:
            if preopened and not transport_adopted:
                self.close()
            raise TTransportException(
                type=TTransportException.NOT_OPEN,
                message=f"Could not connect to {addr}",
            ) from exc
        except BaseException:
            if preopened and not transport_adopted:
                self.close()
            raise

    async def read(self, sz: int) -> bytes:
        try:
            buff = await asyncio.wait_for(
                self.reader.read(sz),
                self.socket_timeout
            )
        except socket.error as e:
            if e.errno == errno.ECONNRESET and MAC_OR_BSD:
                # freebsd and Mach don't follow POSIX semantic of recv
                # and fail with ECONNRESET if peer performed shutdown.
                # See corresponding comment and code in TSocket::read()
                # in lib/cpp/src/transport/TSocket.cpp.
                self.close()
                # Trigger the check to raise the END_OF_FILE exception below.
                buff = b''
            else:
                raise

        if len(buff) == 0:
            raise TTransportException(type=TTransportException.END_OF_FILE,
                                      message='TSocket read 0 bytes')
        return buff

    def write(self, buf: bytes) -> None:
        self.writer.write(buf)

    async def flush(self) -> None:
        await asyncio.wait_for(self.writer.drain(), self.socket_timeout)

    def close(self) -> None:
        writer = getattr(self, 'writer', None)
        raw_sock = self.raw_sock
        if raw_sock is None and writer is None:
            return

        if writer is not None and not writer.is_closing():
            try:
                writer.close()
            except (socket.error, OSError):
                pass

        if self._preopened_sock and raw_sock is not None:
            # Pre-opened raw socket (sock= or set_handle()); asyncio-owned
            # connections use TransportSocket, whose fd is closed by writer.
            try:
                raw_sock.close()
            except (socket.error, OSError):
                pass

        self.raw_sock = None
        self._preopened_sock = False


class TAsyncServerSocket:
    """Socket implementation for server side."""

    def __init__(self, host: str | None = None, port: int | None = None,
                 unix_socket: str | None = None,
                 socket_family: socket.AddressFamily = socket.AF_INET,
                 client_timeout: float | None = 3000,
                 backlog: int = 128,
                 ssl_context: ssl.SSLContext | None = None,
                 certfile: str | None = None, keyfile: str | None = None,
                 ciphers: str | None = RESTRICTED_SERVER_CIPHERS) -> None:
        """Initialize a TServerSocket

        TSocket can be initialized in 2 ways:
        * host + port. can configure to use AF_INET/AF_INET6
        * unix_socket

        @param host(str)    The host to connect to
        @param port(int)    The (TCP) port to connect to
        @param unix_socket(str) The filename of a unix socket to connect to
        @param socket_family(str) socket.AF_INET or socket.AF_INET6. only
            take effect when using host/port
        @param client_timeout   idle timeout in ms for each client
            connection, applied to every read and flush like the
            sync server does with settimeout. None disables it.
        @param backlog          backlog for server socket
        @param certfile(str)        The server cert pem filename
        @param keyfile(str)         The server cert key filename
        @param ciphers(list<str>)   The cipher suites to allow
        @param ssl_context(SSLContext)  Customize the SSLContext, can be used
            to persist SSLContext object. Caution it's easy to get wrong, only
            use if you know what you're doing.
        """
        if unix_socket:
            self.unix_socket = unix_socket
            self.host = None
            self.port = None
            self.sock_factory = asyncio.start_unix_server
        else:
            self.unix_socket = None
            self.host = host
            self.port = port
            self.sock_factory = asyncio.start_server

        self.socket_family = socket_family
        self.client_timeout = client_timeout / 1000 if client_timeout else None
        self.backlog = backlog

        if ssl_context:
            self.ssl_context = ssl_context
        elif certfile:
            if not os.access(certfile, os.R_OK):
                raise OSError(f'No such certfile found: {certfile}')

            self.ssl_context = create_thriftpy_context(server_side=True,
                                                       ciphers=ciphers)
            self.ssl_context.load_cert_chain(certfile, keyfile=keyfile)
        else:
            self.ssl_context = None

    def _init_sock(self) -> None:
        if self.unix_socket:
            # try remove the sock file it already exists
            _sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                _sock.connect(self.unix_socket)
            except (socket.error, OSError) as err:
                if err.errno == errno.ECONNREFUSED:
                    os.unlink(self.unix_socket)
        else:
            _sock = socket.socket(self.socket_family, socket.SOCK_STREAM)

        _sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # valid socket https://github.com/python/cpython/issues/128916
        valid_family = (socket.AF_INET, socket.AF_INET6)
        if _sock.family in valid_family and hasattr(socket, "SO_REUSEPORT"):
            try:
                _sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except socket.error as err:
                if err.errno in (errno.ENOPROTOOPT, errno.EINVAL):
                    pass
                else:
                    raise
        _sock.settimeout(None)
        self.raw_sock = _sock

    def listen(self) -> None:
        self._init_sock()

        addr = self.unix_socket or (self.host, self.port)
        self.raw_sock.bind(addr)
        self.raw_sock.listen(self.backlog)

    async def accept(
        self, callback: Callable[[StreamHandler], Awaitable[None]]
    ) -> asyncio.AbstractServer:
        server = await self.sock_factory(
            self._create_client_connected_cb(callback),
            sock=self.raw_sock,
            ssl=self.ssl_context
        )
        return server

    def _create_client_connected_cb(
        self, callback: Callable[[StreamHandler], Awaitable[None]]
    ) -> Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]:

        async def client_connected_cb(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                await callback(
                    StreamHandler(reader, writer, self.client_timeout))
            finally:
                writer.close()

        return client_connected_cb

    def close(self) -> None:
        if not self.raw_sock:
            return

        try:
            self.raw_sock.shutdown(socket.SHUT_RDWR)
            self.raw_sock.close()
        except (socket.error, OSError):
            pass


class StreamHandler(TAsyncTransportBase):
    def __init__(self, reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter,
                 timeout: float | None = None) -> None:
        """
        @param timeout  idle timeout in seconds for read and flush, None
            means wait forever.
        """
        self.reader, self.writer = reader, writer
        self.timeout = timeout

    async def read(self, sz: int) -> bytes:
        try:
            buff = await asyncio.wait_for(self.reader.read(sz), self.timeout)
        except asyncio.TimeoutError:
            raise TTransportException(type=TTransportException.TIMED_OUT,
                                      message='TSocket read timed out')
        except socket.error as e:
            if e.errno == errno.ECONNRESET and MAC_OR_BSD:
                # freebsd and Mach don't follow POSIX semantic of recv
                # and fail with ECONNRESET if peer performed shutdown.
                # See corresponding comment and code in TSocket::read()
                # in lib/cpp/src/transport/TSocket.cpp.
                self.close()
                # Trigger the check to raise the END_OF_FILE exception below.
                buff = b''
            else:
                raise

        if len(buff) == 0:
            raise TTransportException(type=TTransportException.END_OF_FILE,
                                      message='TSocket read 0 bytes')
        return buff

    def write(self, buf: bytes) -> None:
        self.writer.write(buf)

    async def flush(self) -> None:
        try:
            await asyncio.wait_for(self.writer.drain(), self.timeout)
        except asyncio.TimeoutError:
            # close() would keep the fd open until the peer drains the
            # buffered data, drop the connection right away instead
            self.writer.transport.abort()
            raise TTransportException(type=TTransportException.TIMED_OUT,
                                      message='TSocket write timed out')

    def close(self) -> None:
        try:
            self.writer.close()
        except (socket.error, OSError):
            pass

    async def open(self) -> None:
        pass
