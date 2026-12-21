# SPDX-FileCopyrightText: 2026-present Oori Data <info@oori.dev>
# SPDX-License-Identifier: Apache-2.0
'''
SQLite persistence for the frontier, so an interrupted crawl resumes where it stopped.

Every request ever queued is a row; `outcome` stays NULL until it finishes. On reopen, all ids
count as seen, and rows without an outcome (including ones in flight at the crash) are pending again.
stdlib sqlite3 runs on one dedicated thread, which keeps blocking I/O off the event loop.
'''

import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from caroler.model import Request

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS request (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    method TEXT NOT NULL,
    headers TEXT NOT NULL,
    priority INTEGER NOT NULL,
    depth INTEGER NOT NULL,
    parent TEXT,
    meta TEXT NOT NULL,
    outcome TEXT
)
'''


class SqliteStore:
    '''Use as `async with SqliteStore(path) as store:`. Creates the file and its directory if needed.'''

    def __init__(self, path):
        self.path = Path(path)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='caroler-store')
        self._db = None

    async def __aenter__(self):
        await self._run(self._open)
        return self

    async def __aexit__(self, *exc):
        await self._run(self._db.close)
        self._pool.shutdown()

    async def load(self) -> tuple[set[str], list[Request]]:
        '''All known request ids, and the requests still pending, oldest first.'''
        return await self._run(self._load)

    async def add(self, requests) -> None:
        rows = [(r.id, r.url, r.method, json.dumps(r.headers), r.priority, r.depth, r.parent, json.dumps(r.meta))
                for r in requests]
        await self._run(self._write, 'INSERT OR IGNORE INTO request '
                        '(id, url, method, headers, priority, depth, parent, meta) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                        rows)

    async def complete(self, request_id: str, outcome: str) -> None:
        await self._run(self._write, 'UPDATE request SET outcome = ? WHERE id = ?', [(outcome, request_id)])

    async def _run(self, fn, *args):
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        self._db.execute('PRAGMA journal_mode=WAL')
        self._db.execute(_SCHEMA)
        self._db.commit()

    def _write(self, sql, rows):
        with self._db:  # commits, or rolls back on error
            self._db.executemany(sql, rows)

    def _load(self):
        seen = {row[0] for row in self._db.execute('SELECT id FROM request')}
        pending = [
            Request(url=url, method=method, headers=json.loads(headers), priority=priority, depth=depth,
                    parent=parent, meta=json.loads(meta))
            for url, method, headers, priority, depth, parent, meta in self._db.execute(
                'SELECT url, method, headers, priority, depth, parent, meta FROM request '
                'WHERE outcome IS NULL ORDER BY seq')
        ]
        return seen, pending
