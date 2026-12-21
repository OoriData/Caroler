from caroler.match import Match, content_type, css, generator, header, host, is_html, link_rel, path, status, url_re
from caroler.model import Request


def test_url_matchers_take_requests_or_responses(resp):
    wiki = host('*.wikipedia.org') & path('/wiki/*')
    assert wiki(Request('https://en.wikipedia.org/wiki/Python'))
    assert wiki(resp('https://de.wikipedia.org/wiki/X'))
    assert not wiki(Request('https://wikipedia.org/wiki/X'))  # glob needs a subdomain
    assert not wiki(Request('https://en.wikipedia.org/w/index.php'))
    assert host('EXAMPLE.com')(Request('http://example.com/'))
    assert url_re(r'\?page=\d+$')(Request('http://a.test/x?page=2'))


def test_combinators():
    yes, no = Match(lambda s: True), Match(lambda s: False)
    assert (yes & ~no)(None) and (no | yes)(None)
    assert not (yes & no)(None) and not (~yes)(None)


def test_response_matchers(resp):
    r = resp('http://a.test/', media_type='Application/RSS+xml; charset=utf-8', status=203, headers={'x-a': 'abc'})
    assert content_type('application/*+xml')(r) and not is_html(r)
    assert status(200, 203)(r) and not status(404)(r)
    assert header('X-A')(r) and header('x-a', 'a*')(r) and not header('x-a', 'z*')(r) and not header('x-b')(r)


def test_content_matchers(resp):
    page = resp('http://a.test/', '<head><meta name="Generator" content="wordpress 6.9">'
                                  '<link rel="Alternate Home" href="/h"></head><body class="post">x</body>')
    assert generator('WordPress')(page) and not generator('Drupal')(page)
    assert link_rel('alternate')(page) and link_rel('home')(page) and not link_rel('next')(page)
    assert css('body.post')(page) and not css('body.error')(page)
    assert page.tree is page.tree  # parsed once


def test_content_matchers_false_for_non_html(resp):
    data = resp('http://a.test/x.json', '{"a": "<meta name=generator content=WordPress>"}', 'application/json')
    assert data.tree is None
    assert not generator('WordPress')(data) and not css('meta')(data) and not link_rel('x')(data)
