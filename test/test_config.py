from pathlib import Path

import pytest

from caroler.config import Config, CrawlSettings, HttpSettings, load_config
from caroler.frontier import Politeness

EXAMPLE = Path(__file__).parent.parent / 'config.example.toml'


def test_example_file_matches_defaults():
    '''config.example.toml documents the defaults; keep the two in step.'''
    assert load_config(EXAMPLE) == Config()


def test_partial_file_keeps_defaults(tmp_path):
    path = tmp_path / 'config.toml'
    path.write_text('[crawl]\nmax_requests = 5\nstate = ""\n[politeness]\ndelay = 0\n')
    config = load_config(path)
    assert config.crawl == CrawlSettings(max_requests=5, state='')
    assert config.politeness == Politeness(delay=0)
    assert config.http == HttpSettings()


@pytest.mark.parametrize('text, complaint', [
    ('[crawl]\nmax_request = 5\n', 'max_request'),
    ('[crowl]\nconcurrency = 2\n', 'crowl'),
    ('[crawl]\nconcurrency = 0\n', 'crawl.concurrency'),
    ('[crawl]\nmax_depth = -1\n', 'crawl.max_depth'),
    ('[politeness]\ndelay = "1"\n', 'politeness.delay'),
    ('[http]\ntimeout = 0\n', 'http.timeout'),
    ('crawl = 3\n', 'must be a table'),
])
def test_bad_files(tmp_path, text, complaint):
    path = tmp_path / 'config.toml'
    path.write_text(text)
    with pytest.raises(ValueError, match=complaint):
        load_config(path)
