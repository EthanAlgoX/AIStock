"""Offline checks for broken Vite builds that still serve a 200 SPA shell."""
import httpx
import pytest

from scripts import personal_device_fixture as fixture


ROUTES = ("/device", "/settings?tab=system", "/portfolio", "/alerts")
HTML = """
<script>/* inline theme setup */</script>
<link rel="icon" href="/logo.svg">
<script crossorigin type="module" src="/assets/main.js"></script>
<link href="/assets/vendor.js" rel="modulepreload">
<link rel="modulepreload" href="/assets/router.js">
<link href="/assets/app.css" rel="stylesheet">
"""


@pytest.fixture
def site():
    pages = {route: (200, "text/html; charset=utf-8", HTML) for route in ROUTES}
    pages.update({
        "/assets/main.js": (200, "text/javascript; charset=utf-8", "import './vendor.js'"),
        "/assets/vendor.js": (200, "application/javascript", "export {}"),
        "/assets/router.js": (200, "text/javascript", "export {}"),
        "/assets/app.css": (200, "text/css", "body{}"),
    })
    return pages


def verify(site):
    requests = []

    def respond(request):
        assert request.url.host == fixture.ADDRESS
        path = request.url.raw_path.decode()
        requests.append(path)
        status, mime, body = site[path]
        return httpx.Response(status, headers={"Content-Type": mime, "Location": "/device"}, text=body)

    with httpx.Client(base_url=f"https://{fixture.ADDRESS}", transport=httpx.MockTransport(respond),
                      follow_redirects=True) as client:
        fixture.check_web_assets(client)
    return requests


def test_checks_every_page_and_all_assets(site):
    site["/alerts"] = (200, "text/html", HTML.replace("/assets/main.js", "./assets/alert.js?v=2"))
    site["/assets/alert.js?v=2"] = (200, "text/javascript", "export {}")
    assert set(verify(site)) == set(site)


@pytest.mark.parametrize("route", ROUTES)
def test_successful_spa_response_is_insufficient(site, route):
    site[route] = (200, "text/html", "<html>Frontend Not Built</html>")
    with pytest.raises(RuntimeError, match="module"):
        verify(site)


@pytest.mark.parametrize("path, status, mime, body", [
    ("/device", 302, "text/html", HTML),
    ("/portfolio", 200, "text/plain", HTML),
    ("/assets/main.js", 404, "text/javascript", "asset not found"),
    ("/assets/vendor.js", 200, "text/plain", "export {}"),
    ("/assets/router.js", 200, "text/javascript", " \n "),
    ("/assets/main.js", 200, "text/html", HTML),
    ("/assets/app.css", 200, "text/css", "\ufeff   <!doctype html>" + HTML),
    ("/assets/app.css", 200, "text/javascript", "body{}"),
])
def test_invalid_response(site, path, status, mime, body):
    site[path] = (status, mime, body)
    with pytest.raises(RuntimeError, match=path):
        verify(site)


@pytest.mark.parametrize("ref", [
    "https://example.org/assets/main.js", "//example.org/assets/main.js",
    "http://127.0.0.1/assets/main.js", "https://127.0.0.1:8080/assets/main.js",
    "/main.js", "/assets/%2e%2e/main.js",
])
def test_rejects_out_of_scope_references_before_fetch(site, ref):
    site["/alerts"] = (200, "text/html", HTML.replace("/assets/main.js", ref))
    with pytest.raises(RuntimeError, match="/alerts"):
        verify(site)
