import pytest

from caroler.url import fingerprint, host_of, normalize


@pytest.mark.parametrize('raw, expected', [
    ('HTTP://Example.COM', 'http://example.com/'),
    ('https://example.com:443/a#frag', 'https://example.com/a'),
    ('http://example.com:8080/a?b=1', 'http://example.com:8080/a?b=1'),
    ('http://bücher.de/', 'http://xn--bcher-kva.de/'),
    ('http://example.com/café?q=é', 'http://example.com/caf%C3%A9?q=%C3%A9'),
    ('http://example.com/a%20b', 'http://example.com/a%20b'),  # existing escapes kept
    ('http://[::1]:80/x', 'http://[::1]/x'),
    ('  http://u:p@example.com/  ', 'http://u:p@example.com/'),
])
def test_normalize(raw, expected):
    assert normalize(raw) == expected


@pytest.mark.parametrize('bad', ['mailto:a@b.c', 'javascript:void(0)', '/relative', 'http://', 'http://a..b/',
                                 'http://example.com:99999/'])
def test_normalize_rejects(bad):
    with pytest.raises(ValueError):
        normalize(bad)


def test_host_and_fingerprint():
    assert host_of('http://example.com:8080/x') == 'example.com'
    assert fingerprint('GET', 'http://a/') == fingerprint('GET', 'http://a/')
    assert fingerprint('GET', 'http://a/') != fingerprint('HEAD', 'http://a/')
