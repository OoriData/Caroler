# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
Fetchers: any `async def fetch(request) -> Response`. This module has the aiohttp one.

Tests and other callers can pass any such coroutine function to the crawl in its place.
'''

import aiohttp

from caroler.__about__ import __version__
from caroler.model import Request, Response

USER_AGENT = f'Caroler/{__version__} (+https://github.com/OoriData/Caroler)'
MAX_BODY = 10 * 1024 * 1024  # bytes; a page larger than this fails rather than exhausting memory


class BodyTooLarge(Exception):
    pass


def new_session(timeout: float = 30.0) -> aiohttp.ClientSession:
    '''A session with Caroler's defaults: an honest User-Agent and a total per-request timeout.'''
    return aiohttp.ClientSession(headers={'User-Agent': USER_AGENT}, timeout=aiohttp.ClientTimeout(total=timeout))


def aiohttp_fetcher(session: aiohttp.ClientSession, max_body: int = MAX_BODY):
    '''A fetch function over a caller-owned session (which the caller closes).'''

    async def fetch(request: Request) -> Response:
        async with session.request(request.method, request.url, headers=request.headers) as resp:
            chunks, size = [], 0
            async for chunk in resp.content.iter_chunked(64 * 1024):
                size += len(chunk)
                if size > max_body:
                    raise BodyTooLarge(f'Body exceeds {max_body} bytes: {request.url}')
                chunks.append(chunk)
            headers = {}
            for name, value in resp.headers.items():
                name = name.lower()
                headers[name] = f'{headers[name]}, {value}' if name in headers else value
            return Response(request=request, status=resp.status, headers=headers, body=b''.join(chunks),
                            final_url=str(resp.url), fetcher='http')

    return fetch
