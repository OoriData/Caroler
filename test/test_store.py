from caroler.model import Request
from caroler.store import SqliteStore


async def test_roundtrip(tmp_path):
    path = tmp_path / 'sub' / 'f.sqlite3'
    a = Request('http://a.test/', meta={'k': [1]}, headers={'X-A': 'b'}, priority=3)
    b = Request('http://a.test/b', depth=1, parent=a.id)
    async with SqliteStore(path) as store:
        await store.add([a, b])
        await store.add([a])  # duplicates ignored
        await store.complete(a.id, 'done')
    async with SqliteStore(path) as store:
        seen, pending = await store.load()
    assert seen == {a.id, b.id}
    assert pending == [b]
    async with SqliteStore(path) as store:
        await store.add([Request('http://a.test/c')])
        _, pending = await store.load()
    assert [r.url for r in pending] == ['http://a.test/b', 'http://a.test/c']
    assert a == Request('http://a.test/', meta={'k': [1]}, headers={'X-A': 'b'}, priority=3)
