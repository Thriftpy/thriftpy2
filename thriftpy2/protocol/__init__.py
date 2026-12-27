from typing import TYPE_CHECKING

from .base import TProtocolBase
from .binary import TBinaryProtocol, TBinaryProtocolFactory
from .json import TJSONProtocol, TJSONProtocolFactory
from .apache_json import TApacheJSONProtocol, TApacheJSONProtocolFactory
from .compact import TCompactProtocol, TCompactProtocolFactory
from .multiplex import TMultiplexedProtocol, TMultiplexedProtocolFactory
from .header import THeaderProtocol, THeaderProtocolFactory

from thriftpy2._compat import PYPY, CYTHON
if not PYPY:
    # enable cython binary by default for CPython.
    if CYTHON:
        if TYPE_CHECKING:
            TCyBinaryProtocol = TBinaryProtocol
            TCyBinaryProtocolFactory = TBinaryProtocolFactory
            TCyCompactProtocol = TCompactProtocol
            TCyCompactProtocolFactory = TCompactProtocolFactory
        else:
            from .cybin import TCyBinaryProtocol, TCyBinaryProtocolFactory
            from .cycompact import TCyCompactProtocol, TCyCompactProtocolFactory
        TBinaryProtocol = TCyBinaryProtocol  # noqa
        TBinaryProtocolFactory = TCyBinaryProtocolFactory  # noqa
        TCompactProtocol = TCyCompactProtocol  # noqa
        TCompactProtocolFactory = TCyCompactProtocolFactory  # noqa
else:
    # disable cython protocols for PYPY since they're slower.
    TCyBinaryProtocol = TBinaryProtocol
    TCyBinaryProtocolFactory = TBinaryProtocolFactory
    TCyCompactProtocol = TCompactProtocol
    TCyCompactProtocolFactory = TCompactProtocolFactory

__all__ = ['TProtocolBase', 'TBinaryProtocol', 'TBinaryProtocolFactory',
           'TCyBinaryProtocol', 'TCyBinaryProtocolFactory',
           'TJSONProtocol', 'TJSONProtocolFactory',
           'TApacheJSONProtocol', 'TApacheJSONProtocolFactory',
           'TMultiplexedProtocol', 'TMultiplexedProtocolFactory',
           'TCompactProtocol', 'TCompactProtocolFactory',
           'TCyCompactProtocol', 'TCyCompactProtocolFactory',
           'THeaderProtocol', 'THeaderProtocolFactory']
