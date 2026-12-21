# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''URL normalization and request fingerprints, stdlib only.'''

import hashlib
from urllib.parse import quote, urlsplit, urlunsplit

DEFAULT_PORTS = {'http': 80, 'https': 443}

# Characters left as-is when percent-encoding; '%' keeps existing escapes intact
_PATH_SAFE = "/%:@!$&'()*+,;=-._~"
_QUERY_SAFE = _PATH_SAFE + '?'


def normalize(url: str) -> str:
    '''
    Canonical form of an absolute http(s) URL, for deduplication and fetching.

    Lowercases scheme and host, IDNA-encodes the host, drops the default port and the fragment,
    gives an empty path as '/', and percent-encodes non-ASCII in path and query.
    Raises ValueError for anything else: other schemes, no host, bad port, bad IDNA label.
    '''
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS:
        raise ValueError(f'Not an http(s) URL: {url!r}')
    host = parts.hostname  # already lowercased by urlsplit
    if not host:
        raise ValueError(f'URL has no host: {url!r}')
    host = host.encode('idna').decode('ascii')  # UnicodeError is a ValueError
    if ':' in host:  # IPv6 literal
        host = f'[{host}]'
    port = parts.port  # raises ValueError if malformed
    netloc = host if port in (None, DEFAULT_PORTS[scheme]) else f'{host}:{port}'
    userinfo, at, _ = parts.netloc.rpartition('@')
    if at:
        netloc = f'{userinfo}@{netloc}'
    path = quote(parts.path, safe=_PATH_SAFE) or '/'
    return urlunsplit((scheme, netloc, path, quote(parts.query, safe=_QUERY_SAFE), ''))


def host_of(url: str) -> str:
    '''The host a (normalized) URL belongs to: the politeness and scoping key.'''
    return urlsplit(url).hostname or ''


def fingerprint(method: str, url: str) -> str:
    '''Stable request identity: same method + normalized URL means the same request.'''
    return hashlib.blake2b(f'{method} {url}'.encode(), digest_size=16).hexdigest()
