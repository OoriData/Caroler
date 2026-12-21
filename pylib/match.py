# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
Matchers: composable predicates that decide which rules apply to a response.

    host('*.wikipedia.org') & path('/wiki/*')
    generator('WordPress') | link_rel('https://api.w.org/')
    is_html & ~css('body.error')

URL matchers also accept a Request, so they can serve rules on other stages later.
Content matchers use the response's lazily parsed tree (parsed once, shared), and are False for non-HTML.
'''

import re
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Match:
    '''A predicate with &, | and ~. Wrap any `(subject) -> bool` function to make one.'''
    test: Callable

    def __call__(self, subject) -> bool:
        return bool(self.test(subject))

    def __and__(self, other):
        return Match(lambda s: self(s) and other(s))

    def __or__(self, other):
        return Match(lambda s: self(s) or other(s))

    def __invert__(self):
        return Match(lambda s: not self(s))


def _url(subject) -> str:
    return getattr(subject, 'request', subject).url  # Response → its Request; a Request as is


# URL

def host(*globs) -> Match:
    '''Host matches any of the globs, e.g. host('example.com', '*.example.com').'''
    globs = [g.lower() for g in globs]
    return Match(lambda s: any(fnmatchcase(urlsplit(_url(s)).hostname or '', g) for g in globs))


def path(*globs) -> Match:
    '''URL path matches any of the globs, e.g. path('/wiki/*').'''
    return Match(lambda s: any(fnmatchcase(urlsplit(_url(s)).path, g) for g in globs))


def url_re(pattern) -> Match:
    '''Regular expression search over the whole (normalized) URL.'''
    regex = re.compile(pattern)
    return Match(lambda s: regex.search(_url(s)) is not None)


# Response

def status(*codes) -> Match:
    return Match(lambda r: r.status in codes)


def content_type(*globs) -> Match:
    '''Media type (no parameters, lowercased) matches any of the globs, e.g. content_type('application/*+xml').'''
    return Match(lambda r: any(fnmatchcase(r.media_type, g) for g in globs))


def header(name, glob='*') -> Match:
    '''The header is present, and its value matches the glob.'''
    name = name.lower()
    return Match(lambda r: name in r.headers and fnmatchcase(r.headers[name], glob))


is_html = content_type('text/html', 'application/xhtml+xml')


# Content (HTML)

def css(selector) -> Match:
    '''Some element matches the CSS selector.'''
    return Match(lambda r: r.tree is not None and r.tree.css_first(selector) is not None)


def generator(prefix) -> Match:
    '''<meta name="generator"> content starts with prefix (case-insensitive), e.g. generator('WordPress').'''
    prefix = prefix.lower()

    def test(r):
        if r.tree is None:
            return False
        return any((node.attributes.get('content') or '').lower().startswith(prefix)
                   for node in r.tree.css('meta[name="generator" i]'))
    return Match(test)


def link_rel(rel) -> Match:
    '''The page has a <link> whose rel includes `rel` (case-insensitive), e.g. link_rel('alternate').'''
    rel = rel.replace('\\', '\\\\').replace('"', '\\"')  # escape for the quoted CSS string
    return css(f'link[rel~="{rel}" i]')
