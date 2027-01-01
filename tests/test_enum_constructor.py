from pathlib import Path

import pytest

from thriftpy2.parser import load

TEST_DIR = Path(__file__).parent


def test_enum_can_be_created_from_value():
    thrift = load(TEST_DIR / 'parser-cases/enums.thrift')
    assert thrift.Lang(1) == thrift.Lang.Go
    assert thrift.Country(2) == thrift.Country.UK


def test_enum_rejects_unknown_value():
    thrift = load(TEST_DIR / 'parser-cases/enums.thrift')
    with pytest.raises(ValueError):
        thrift.Lang(99)
    with pytest.raises(ValueError):
        thrift.Lang('Go')
