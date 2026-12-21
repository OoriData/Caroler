'''Smoke test: the installed package imports under its distribution name.'''

import caroler


def test_version():
    assert caroler.__version__.count('.') == 2
