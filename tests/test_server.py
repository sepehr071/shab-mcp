import httpx
import pytest
from curl_cffi.requests.exceptions import Timeout

from shab_mcp import http

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "status, delay, attempts",
    [(403, "120", 1), (429, "120", 1), (503, "Tue, 01 Jan 2097 12:00:00 GMT", 1), (429, "0", 3), (503, "0", 3)],
)
async def test_failed_responses_are_bounded_and_not_cached(site, monkeypatch, status, delay, attempts):
    monkeypatch.setattr(http, "MAX_RETRY_WAIT", 0)
    site["/error"] = lambda _: httpx.Response(status, headers={"Retry-After": delay}, text="private diagnostic")
    url = "https://" + sorted(http.HOSTS)[0] + "/error"
    with pytest.raises(http.ApiError) as failure:
        await http.fetch(url)
    assert failure.value.status == status
    assert "private diagnostic" not in str(failure.value)
    assert len(site.calls) == attempts
    site["/error"] = "recovered"
    assert await http.fetch(url) == "recovered"
    assert len(site.calls) == attempts + 1


async def test_interrupted_stream_is_retried_without_caching_partial_data(site):
    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            raise Timeout("read interrupted")

    def handler(request):
        if len(site.calls) == 1:
            return httpx.Response(200, stream=Interrupted())
        return httpx.Response(200, text="complete")

    site["/stream"] = handler
    url = "https://" + sorted(http.HOSTS)[0] + "/stream"
    assert await http.fetch(url) == "complete"
    assert await http.fetch(url) == "complete"
    assert len(site.calls) == 2


@pytest.mark.parametrize("proxy", ["", "http://127.0.0.1:8080"])
async def test_proxy_selection(monkeypatch, proxy):
    settings = {}

    def transport(**kwargs):
        settings.update(kwargs)
        return httpx.MockTransport(lambda _: httpx.Response(200, text="ok"))

    monkeypatch.setenv("HTTPS_PROXY", "http://system.invalid:1234")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("SHAB_MCP_PROXY", proxy)
    monkeypatch.setattr(http, "AsyncCurlTransport", transport)
    assert await http.fetch(http.SITE + "/example") == "ok"
    assert settings["proxy"] == (proxy or None)
    assert settings["curl_options"][http.CurlOpt.NOPROXY] == ("" if proxy else "*")


async def test_contract(client):
    tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"shb_places", "shb_search", "shb_house", "shb_calendar", "shb_reviews"}
    for t in tools:
        assert t.title and t.description and t.annotations.read_only_hint
        assert t.annotations.destructive_hint is False and t.annotations.open_world_hint


async def test_cache_retry_and_origin(site):
    url = "https://www.shab.ir/example"
    site["/example"] = lambda _: httpx.Response(503) if len(site.calls) == 1 else httpx.Response(200, text="ok")
    assert await http.fetch(url) == "ok"
    assert await http.fetch(url) == "ok"
    with pytest.raises(http.ApiError):
        await http.fetch("https://www.shab.ir.invalid/example")
    assert len(site.calls) == 2


async def test_redirect_is_never_followed_offsite(site):
    site["/redirect"] = lambda _: httpx.Response(302, headers={"Location": "https://other.invalid/private"})
    with pytest.raises(http.ApiError):
        await http.fetch("https://www.shab.ir/redirect")
    assert len(site.calls) == 1


async def test_body_limit(site, monkeypatch):
    monkeypatch.setattr(http, "MAX_BODY", 8)
    site["/large"] = "X" * 9
    with pytest.raises(http.ApiError, match="refused"):
        await http.fetch("https://www.shab.ir/large")
