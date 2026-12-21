# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
Fetchers: any `async def fetch(request) -> Response`. This module has the aiohttp one.

Tests and other callers can pass any such coroutine function to the crawl in its place.
'''

import aiohttp

from caroler.config import HttpSettings
from caroler.model import Request, Response


class BodyTooLarge(Exception):
    pass


# Fetch errors worth retrying: connection trouble and timeouts (BodyTooLarge, say, is not)
TRANSIENT_ERRORS = (OSError, TimeoutError, aiohttp.ClientError)


def new_session(http: HttpSettings = HttpSettings()) -> aiohttp.ClientSession:
    '''A session with Caroler's User-Agent and per-request timeout.'''
    return aiohttp.ClientSession(headers={'User-Agent': http.user_agent},
                                 timeout=aiohttp.ClientTimeout(total=http.timeout))


def aiohttp_fetcher(session: aiohttp.ClientSession, max_body: int = HttpSettings.max_body):
    '''
    A fetch function over a caller-owned session (which the caller closes).

    Redirects are not followed: a 3xx comes back as is, so the crawl can schedule the target like
    any other request (deduplicated, in scope, under politeness).
    '''

    async def fetch(request: Request) -> Response:
        async with session.request(request.method, request.url, headers=request.headers,
                                   allow_redirects=False) as resp:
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
