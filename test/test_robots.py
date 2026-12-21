import pytest

from caroler.model import Request, Response
from caroler.robots import Robots, RobotsUnreachable, parse_robots, robots_url, site_delay

UA = 'Caroler/0.0.1 (+https://github.com/OoriData/Caroler)'
RULES = b'''User-agent: *
Disallow: /private
Allow: /private/ok
Disallow: /*.pdf$
Request-rate: 1/5

User-agent: caroler
Disallow: /no-caroler
Crawl-delay: 2
'''


def test_robots_url():
    assert robots_url('https://a.test:8443/x/y?z') == 'https://a.test:8443/robots.txt'


def test_parse_rules_wildcards_and_agent_groups():
    rules = parse_robots(200, RULES)
    assert not rules.can_fetch(UA, 'http://a.test/no-caroler')  # our own group applies…
    assert rules.can_fetch(UA, 'http://a.test/private')  # …instead of the * group
    assert not rules.can_fetch('OtherBot/1.0', 'http://a.test/private/x')
    assert rules.can_fetch('OtherBot/1.0', 'http://a.test/private/ok/x')  # longest match wins
    assert not rules.can_fetch('OtherBot/1.0', 'http://a.test/doc.pdf')
    assert rules.can_fetch('OtherBot/1.0', 'http://a.test/doc.pdf?x=1')  # $ anchors
    assert site_delay(rules, UA) == 2.0
    assert site_delay(rules, 'OtherBot/1.0') == 5.0  # Request-rate 1 per 5s


@pytest.mark.parametrize('status', [401, 403, 404, 410])
def test_unavailable_allows_all(status):
    assert parse_robots(status, b'User-agent: *\nDisallow: /').can_fetch(UA, 'http://a.test/x')


@pytest.mark.parametrize('status', [429, 500, 503])
def test_unreachable_raises(status):
    with pytest.raises(RobotsUnreachable):
        parse_robots(status, b'')


def robots_site(routes, log):
    '''Fetch over {url: (status, body, location)}.'''
    async def fetch(request):
        log.append(request.url)
        status, body, location = routes[request.url]
        if isinstance(status, Exception):
            raise status
        headers = {'location': location} if location else {}
        return Response(request, status, headers, body, request.url, 'test')
    return fetch


async def test_fetched_once_per_origin_and_reported():
    log, loaded = [], []
    routes = {'http://a.test/robots.txt': (301, b'', 'https://a.test/robots.txt'),
              'https://a.test/robots.txt': (200, RULES, None)}

    async def on_load(url, rules, response):
        loaded.append((url, response.status))

    robots = Robots(robots_site(routes, log), UA, on_load=on_load)
    assert not await robots.allowed(Request('http://a.test/no-caroler'))
    assert await robots.allowed(Request('http://a.test/ok'))
    assert log == ['http://a.test/robots.txt', 'https://a.test/robots.txt']  # redirect followed, then cached
    assert loaded == [('http://a.test/robots.txt', 200)]


async def test_redirect_loop_allows_all():
    routes = {'http://a.test/robots.txt': (302, b'', '/robots.txt')}
    log = []
    robots = Robots(robots_site(routes, log), UA)
    assert await robots.allowed(Request('http://a.test/x'))
    assert len(log) == 6  # the first fetch plus 5 redirects


async def test_unreachable_is_not_cached():
    routes = {'http://a.test/robots.txt': (ConnectionError('reset'), b'', None)}
    log = []
    robots = Robots(robots_site(routes, log), UA)
    for _ in range(2):
        with pytest.raises(RobotsUnreachable):
            await robots.allowed(Request('http://a.test/x'))
    assert len(log) == 2  # tried again, rather than remembering the failure
