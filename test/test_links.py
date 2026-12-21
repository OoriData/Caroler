from caroler.links import extract_links, interpret_links
from caroler.model import Request, Response

PAGE = b'''<html><head><meta charset="latin-1"></head><body>
<a href="/a">A</a> <a href="b#frag">B</a> <a href="/a">again</a>
<a href="mailto:x@y.z">mail</a> <a href="javascript:void(0)">js</a> <a href="http://[bad">bad</a>
<map><area href="https://other.test/c"></map> <a href="/caf\xe9">cafe</a> <a>no href</a>
</body></html>'''


def test_extract_links():
    assert extract_links(PAGE, 'http://site.test/dir/page') == [
        'http://site.test/a', 'http://site.test/dir/b', 'https://other.test/c', 'http://site.test/caf%C3%A9']


def test_base_href():
    html = '<head><base href="http://cdn.test/root/"></head><a href="x">x</a>'
    assert extract_links(html, 'http://site.test/') == ['http://cdn.test/root/x']


async def test_interpret_links():
    req = Request('http://site.test/dir/page', depth=2)
    resp = Response(req, 200, {'content-type': 'text/html; charset=latin-1'}, PAGE, req.url, 'test')
    result = await interpret_links(resp)
    assert result.request is req
    assert {link.depth for link in result.links} == {3}
    assert {link.parent for link in result.links} == {req.id}
    not_html = Response(req, 200, {'content-type': 'application/pdf'}, b'%PDF', req.url, 'test')
    assert (await interpret_links(not_html)).links == ()
