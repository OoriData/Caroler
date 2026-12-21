# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
RFC 9111 HTTP caching around any fetch function, driven by hishel's sans-I/O state machine.

hishel 2.x has no aiohttp integration, but its caching rules don't depend on an HTTP library: a
state machine says what to do (serve from cache, revalidate with If-None-Match / If-Modified-Since,
store, invalidate) and the integration does the I/O. `cached()` is that integration for Caroler's
own Request/Response, so it works over aiohttp or any other fetcher.

The state loop in `cached()` follows hishel's private `hishel/_async_rfc.py` (hishel is BSD-3-Clause,
Copyright (c) 2023 Kar Petrosyan), rewritten against hishel's public exports.
'''

import hashlib
from dataclasses import replace

import hishel

from caroler.model import Response


def open_storage(path) -> hishel.AsyncSqliteStorage:
    '''A SQLite cache store at `path` (created on first use). Close it with `await storage.close()`.'''
    return hishel.AsyncSqliteStorage(database_path=str(path))


def _to_hishel_headers(headers: dict) -> hishel.Headers:
    return hishel.Headers({name.lower(): value for name, value in headers.items()})


def _from_hishel_headers(headers: hishel.Headers) -> dict:
    # Repeated fields come back joined with ', ', the same as Caroler's fetchers give them
    return {name: headers[name] for name in headers}


async def _one_chunk(body: bytes):
    yield body


async def _read(stream) -> bytes:
    if hasattr(stream, '__aiter__'):
        return b''.join([chunk async for chunk in stream])
    return b''.join(stream)


def cached(fetch, storage: hishel.AsyncBaseStorage, options: hishel.CacheOptions | None = None):
    '''
    A fetch function that answers from `storage` when RFC 9111 allows, revalidates when it must,
    and otherwise calls `fetch` and stores what it may. The Response says which happened
    (`from_cache`, `revalidated`).

    The cache acts as a shared cache (hishel's default), the right model for a crawler: responses
    marked private aren't stored.
    '''
    options = options or hishel.CacheOptions()

    async def fetch_cached(request):
        key = hashlib.sha256(f'RFC {request.url}'.encode()).hexdigest()  # all methods share it, for invalidation
        network = None  # the last response from `fetch`, if it was called

        async def send(wanted: hishel.Request) -> hishel.Response:
            nonlocal network
            # The state machine only adds validators (If-None-Match, If-Modified-Since) to the request
            headers = {**request.headers, **_from_hishel_headers(wanted.headers)}
            network = await fetch(replace(request, headers=headers))
            return hishel.Response(status_code=network.status, headers=_to_hishel_headers(network.headers),
                                   stream=_one_chunk(network.body))

        state = hishel.IdleClient(options=options)
        revalidated = False
        hishel_request = hishel.Request(method=request.method, url=request.url,
                                        headers=_to_hishel_headers(request.headers))
        while True:
            match state:
                case hishel.IdleClient():
                    state = state.next(hishel_request, await storage.get_entries(key))
                case hishel.CacheMiss() | hishel.NeedRevalidation():
                    revalidated = isinstance(state, hishel.NeedRevalidation)
                    state = state.next(await send(state.request))
                case hishel.StoreAndUse():
                    entry = await storage.create_entry(hishel_request, state.response, key)
                    answer, from_cache = entry.response, False  # reading its stream completes the stored entry
                    break
                case hishel.CouldNotBeStored():
                    answer, from_cache = state.response, False
                    break
                case hishel.FromCache():
                    answer, from_cache = state.entry.response, True
                    break
                case hishel.NeedToBeUpdated():
                    for updating in state.updating_entries:
                        await storage.update_headers(updating.id, updating.response.headers)
                    state = state.next()
                case hishel.InvalidateEntries():
                    for entry_id in state.entry_ids:
                        await storage.remove_entry(entry_id)
                    state = state.next()
                case _:
                    raise RuntimeError(f'Unexpected cache state {state!r}')

        return Response(request=request, status=answer.status_code, headers=_from_hishel_headers(answer.headers),
                        body=await _read(answer.stream), final_url=network.final_url if network else request.url,
                        fetcher=network.fetcher if network else 'cache', from_cache=from_cache,
                        revalidated=revalidated)

    return fetch_cached
