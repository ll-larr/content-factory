"""Проверки локальной раздачи темы Astryx, шрифтов и иллюстраций."""

import re
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread
from xml.etree import ElementTree

import pytest

from serve import HOST, Handler


@pytest.fixture
def get():
    with ThreadingHTTPServer((HOST, 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        client = HTTPConnection(HOST, server.server_port, timeout=3)

        def request(path):
            client.request("GET", path)
            response = client.getresponse()
            return response.status, response.headers, response.read()

        try:
            yield request
        finally:
            client.close()
            server.shutdown()
            thread.join()


def _asset(get, path, expected_type):
    status, headers, body = get(path)
    assert status == 200, path
    assert headers.get_content_type() == expected_type, path
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Content-Security-Policy"] == (
        "default-src 'self'; media-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
    return body


def test_astryx_theme_fonts_and_icons(get):
    theme = _asset(get, "/astryx/theme.css", "text/css")
    assert b'[data-astryx-theme="neutral"]' in theme
    assert b"@astryxdesign/cli@0.7.29" in theme
    css = _asset(get, "/astryx/fonts.css", "text/css").decode()
    assert all(f"font-family: '{family}'" in css for family in ("Figtree", "Onest"))
    sources = re.findall(r"url\(['\"]?([^)'\"\s]+)", css)
    assert len(set(sources)) == 16
    for source in sources:
        assert source.startswith("./fonts/")
        assert _asset(get, "/astryx/" + source.removeprefix("./"), "font/woff2").startswith(b"wOF2")

    assert b"window.cfIcon" in _asset(get, "/icons.js", "text/javascript")
    assert b"FactoryWorkflow" in _asset(get, "/workflow.js", "text/javascript")


def test_update_assets_bypass_browser_cache(get):
    for path, mime in (("/", "text/html"), ("/updates.css", "text/css"),
                       ("/updates.js", "text/javascript")):
        assert _asset(get, path, mime)
        assert get(path)[1]["Cache-Control"] == "no-store"


@pytest.mark.parametrize(("name", "aspect"), [("wide", (16, 9)), ("short", (9, 16))])
def test_start_cover(get, name, aspect):
    svg = ElementTree.fromstring(_asset(get, f"/cover-{name}.svg", "image/svg+xml"))
    assert svg.tag == "{http://www.w3.org/2000/svg}svg"
    width, height = (int(svg.attrib[key]) for key in ("width", "height"))
    _, _, view_width, view_height = map(float, svg.attrib["viewBox"].split())
    assert width * aspect[1] == height * aspect[0]
    assert view_width * aspect[1] == view_height * aspect[0]


@pytest.mark.parametrize("path", [
    "/astryx/LICENSE",
    "/vendor/astryx/theme.css",
    "/astryx/fonts/figtree-latin-900-normal.woff2",
    "/astryx/fonts/%2e%2e/theme.css",
    "/astryx/fonts/%2e%2e%5ctheme.css",
])
def test_only_listed_assets_are_served(get, path):
    status, headers, _ = get(path)
    assert status == 404
    assert headers.get_content_type() == "application/json"
