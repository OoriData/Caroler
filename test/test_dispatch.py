import pytest

from caroler.dispatch import Plugin, Rule, dispatch, load_plugins
from caroler.match import host
from caroler.model import Request, Result


def handler(tag, *link_paths):
    async def handle(response):
        links = tuple(Request(f'http://a.test{p}', meta={'by': tag}) for p in link_paths)
        return Result(response.request, items=({'kind': tag},), links=links)
    return handle


async def test_priority_order_merge_and_dedup(resp):
    interpret = dispatch(
        Plugin('low', [Rule(lambda r: True, handler('low', '/x', '/y'))]),  # plain callable match is fine
        Plugin('high', [Rule(host('a.test'), handler('high', '/x'), priority=5),
                        Rule(host('other.test'), handler('never'))]),
    )
    result = await interpret(resp('http://a.test/'))
    assert [i['kind'] for i in result.items] == ['high', 'low']
    assert [(link.url, link.meta['by']) for link in result.links] == [('http://a.test/x', 'high'),
                                                                     ('http://a.test/y', 'low')]


async def test_final_rule_stops_lower_priorities(resp):
    special = Plugin('special', [Rule(host('a.test'), handler('special'), priority=10, final=True)])
    generic = Plugin('generic', [Rule(lambda r: True, handler('generic'))])
    interpret = dispatch(generic, special)
    assert [i['kind'] for i in (await interpret(resp('http://a.test/'))).items] == ['special']
    assert [i['kind'] for i in (await interpret(resp('http://b.test/'))).items] == ['generic']


async def test_nothing_matches(resp):
    result = await dispatch()(resp('http://a.test/'))
    assert result == Result(Request('http://a.test/'))


def test_validation():
    with pytest.raises(ValueError):
        Rule('not callable', handler('x'))
    with pytest.raises(ValueError):
        Plugin('p', ['not a rule'])


def test_load_plugins():
    assert [p.name for p in load_plugins('jsonld', 'links')] == ['jsonld', 'links']
    assert {'links', 'jsonld', 'feeds', 'wordpress'} <= {p.name for p in load_plugins()}
    with pytest.raises(ValueError, match='nope'):
        load_plugins('links', 'nope')
