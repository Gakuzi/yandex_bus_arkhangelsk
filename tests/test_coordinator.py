"""Synthetic HTTP fixture tests: never access Yandex Maps or a live HA instance."""

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.yandex_bus_arkhangelsk.coordinator import (
    YandexBusCoordinator,
    data_is_stale,
    is_challenge_html,
    parse_yandex_stop_html,
    resolve_stop_url,
)


class Response:
    def __init__(self, status=200, html="", location=""):
        self.status = status
        self.html = html
        self.headers = {"Location": location} if location else {}
        self.reads = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def text(self):
        self.reads += 1
        return self.html


class Session:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        self.calls.append(url)
        assert self.responses, "unexpected retry"
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _coordinator(*responses):
    coordinator = object.__new__(YandexBusCoordinator)
    coordinator.stop_id = "123456"
    coordinator.stop_url = resolve_stop_url("123456")
    coordinator.map_region = "20/arkhangelsk"
    coordinator.stop_name = "Демо"
    coordinator.session = Session(*responses)
    coordinator._last_good = None
    coordinator._consecutive_failures = 0
    coordinator._blocked_reason = None
    return coordinator


def _refresh(coordinator):
    return asyncio.run(coordinator._async_update_data())


def _html(routes=True):
    transports = []
    if routes:
        transports = [{
            "name": "7", "lineId": "demo_7", "threads": [{
                "threadId": "t7", "EssentialStops": [],
                "BriefSchedule": {"Events": [{"Estimated": {"text": "08:15"}}]},
            }],
        }]
    payload = json.dumps({"BriefSchedule": {"transports": transports}})
    return f"<html><script>{payload}</script></html>"


@pytest.mark.parametrize("status", [401, 403, 429, 404])
def test_denied_http_blocks_future_queries(status):
    response = Response(status)
    coordinator = _coordinator(response)
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert coordinator.blocked_reason == f"http_{status}"
    assert response.reads == 0
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert len(coordinator.session.calls) == 1


@pytest.mark.parametrize("html", [
    "<html><title>Подтвердите, что вы не робот</title></html>",
    "<html><form action='/showcaptcha'></form></html>",
    "<html><div id='smartcaptcha-container'></div></html>",
    "<title>Ой!</title>",
])
def test_captcha_blocks_without_retry(html):
    assert is_challenge_html(html)
    coordinator = _coordinator(Response(html=html))
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert coordinator.blocked_reason == "challenge"
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert len(coordinator.session.calls) == 1


@pytest.mark.parametrize("location", [
    "https://evil.example/maps/20/arkhangelsk/stops/stop__123456/",
    "https://yandex.ru/showcaptcha",
    "https://yandex.ru/maps/213/moscow/stops/stop__123456/",
    "/maps/20/arkhangelsk/stops/stop__654321/",
    "/maps/20/arkhangelsk/stops/123456/?l=masstransit",
])
def test_unsafe_or_looping_redirect_is_not_followed(location):
    coordinator = _coordinator(Response(status=302, location=location))
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert coordinator.blocked_reason == "redirect_refused"
    assert len(coordinator.session.calls) == 1


def test_single_safe_redirect_preserves_old_url():
    coordinator = _coordinator(
        Response(status=302, location="/maps/20/arkhangelsk/stops/stop__123456/"),
        Response(html=_html()),
    )
    result = _refresh(coordinator)
    assert not result["data_stale"]
    assert coordinator.session.calls == [
        resolve_stop_url("123456"),
        "https://yandex.ru/maps/20/arkhangelsk/stops/stop__123456/?l=masstransit",
    ]


def test_unrecognized_html_is_not_zero_routes_and_blocks():
    bad = "<html><script>not a schedule</script></html>"
    assert not parse_yandex_stop_html(bad, "Демо")["source_detected"]
    assert parse_yandex_stop_html(_html(False), "Демо")["source_detected"]
    coordinator = _coordinator(Response(html=bad))
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert coordinator.blocked_reason == "unrecognized_payload"
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert len(coordinator.session.calls) == 1


def test_valid_empty_feed_is_fresh_and_not_a_failure():
    coordinator = _coordinator(Response(html=_html(False)))
    result = _refresh(coordinator)
    assert not result["data_stale"]
    assert result["nearest"] == "Нет рейсов"
    assert result["routes"] == []
    assert result["last_success_at"].endswith("+00:00")


def test_transient_failures_mark_cache_stale_then_recover():
    coordinator = _coordinator(
        Response(html=_html()),
        ConnectionError(), Response(status=503), ConnectionError(),
        Response(html=_html(False)),
    )
    fresh = _refresh(coordinator)
    with patch("asyncio.sleep", new=AsyncMock()):
        stale = _refresh(coordinator)
    assert stale["data_stale"] and stale["stale_reason"] == "network_error"
    assert stale["last_success_at"] == fresh["last_success_at"]
    assert not fresh["data_stale"], "cache must not be mutated"
    assert len(coordinator.session.calls) == 4
    recovered = _refresh(coordinator)
    assert not recovered["data_stale"] and recovered["routes"] == []
    assert not data_is_stale(recovered)
    assert data_is_stale(recovered, False)
    assert data_is_stale(stale)
    assert data_is_stale(None)

def test_blocked_source_keeps_previous_cache_but_never_refetches():
    coordinator = _coordinator(Response(html=_html()), Response(status=429))
    fresh = _refresh(coordinator)
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert coordinator._last_good == fresh
    assert data_is_stale(fresh, False)
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert len(coordinator.session.calls) == 2
