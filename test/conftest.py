import pytest

from caroler.model import Request, Response


def make_response(url, body=b'', media_type='text/html', status=200, headers=None, request=None):
    '''A Response as a fetcher would return it; str bodies are UTF-8 encoded.'''
    request = request or Request(url)
    headers = {'content-type': media_type, **(headers or {})} if media_type else dict(headers or {})
    body = body.encode() if isinstance(body, str) else body
    return Response(request, status, headers, body, request.url, 'test')


@pytest.fixture
def resp():
    return make_response
