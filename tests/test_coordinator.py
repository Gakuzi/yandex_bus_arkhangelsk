"""Synthetic HTTP fixture tests: never access Yandex Maps or a live HA instance."""

import asyncio
import json
import os
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.yandex_bus_arkhangelsk import async_setup_entry
from custom_components.yandex_bus_arkhangelsk.const import (
    CONF_STOP_ID,
    CONF_STOP_NAME,
    CONF_STOP_URL,
    CONF_TRACKED_ROUTES,
    DOMAIN,
)
from custom_components.yandex_bus_arkhangelsk.coordinator import (
    YandexBusCoordinator,
    data_is_stale,
    is_challenge_html,
    parse_stop_reference,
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


def _entry_setup(coordinator):
    """Exercise the actual integration setup entry, not just the HTTP reader."""
    entry = SimpleNamespace(
        entry_id="synthetic-entry",
        data={
            CONF_STOP_ID: coordinator.stop_id,
            CONF_STOP_NAME: coordinator.stop_name,
            CONF_STOP_URL: coordinator.stop_url,
            CONF_TRACKED_ROUTES: ["7"],
        },
        options={},
        add_update_listener=lambda callback: callback,
        async_on_unload=lambda callback: None,
    )
    setup_platforms = AsyncMock()
    hass = SimpleNamespace(
        data={DOMAIN: {"card_registered": True}},
        config_entries=SimpleNamespace(async_forward_entry_setups=setup_platforms),
    )

    async def first_refresh():
        # Documented HA coordinator behaviour: initial UpdateFailed becomes
        # ConfigEntryNotReady, which HA would schedule for another setup.
        try:
            coordinator.data = await coordinator._async_update_data()
        except UpdateFailed as err:
            raise ConfigEntryNotReady(str(err)) from err

    coordinator.async_config_entry_first_refresh = first_refresh
    return hass, entry, setup_platforms


@pytest.mark.parametrize(("response", "reason"), [
    (Response(status=401), "http_401"),
    (Response(status=403), "http_403"),
    (Response(status=429), "http_429"),
    (Response(status=404), "http_404"),
    (Response(html="<title>CAPTCHA</title>"), "challenge"),
    (Response(html="<html>invalid feed</html>"), "unrecognized_payload"),
    (Response(status=302, location="https://example.invalid/stop"), "redirect_refused"),
])
def test_setup_source_block_is_terminal(response, reason):
    coordinator = _coordinator(response)
    hass, entry, setup_platforms = _entry_setup(coordinator)
    original_data = dict(entry.data)
    with patch(
        "custom_components.yandex_bus_arkhangelsk.YandexBusCoordinator",
        return_value=coordinator,
    ), pytest.raises(ConfigEntryError, match=reason) as exc:
        asyncio.run(async_setup_entry(hass, entry))
    assert isinstance(exc.value.__cause__, ConfigEntryNotReady)
    assert coordinator.blocked_reason == reason
    assert len(coordinator.session.calls) == 1
    assert entry.entry_id not in hass.data[DOMAIN]
    assert entry.data == original_data
    setup_platforms.assert_not_awaited()
    with pytest.raises(UpdateFailed):
        _refresh(coordinator)
    assert len(coordinator.session.calls) == 1


def test_setup_transient_failure_remains_retryable():
    coordinator = _coordinator(ConnectionError(), Response(status=503), ConnectionError())
    hass, entry, setup_platforms = _entry_setup(coordinator)
    with patch(
        "custom_components.yandex_bus_arkhangelsk.YandexBusCoordinator",
        return_value=coordinator,
    ), patch("asyncio.sleep", new=AsyncMock()), pytest.raises(ConfigEntryNotReady):
        asyncio.run(async_setup_entry(hass, entry))
    assert coordinator.blocked_reason is None
    assert len(coordinator.session.calls) == 3
    setup_platforms.assert_not_awaited()


def test_setup_success_preserves_entry_config_and_selected_route():
    coordinator = _coordinator(Response(html=_html()))
    hass, entry, setup_platforms = _entry_setup(coordinator)
    original_data = dict(entry.data)
    with patch(
        "custom_components.yandex_bus_arkhangelsk.YandexBusCoordinator",
        return_value=coordinator,
    ) as factory:
        assert asyncio.run(async_setup_entry(hass, entry)) is True
    assert hass.data[DOMAIN][entry.entry_id] is coordinator
    assert entry.data == original_data
    assert entry.data[CONF_TRACKED_ROUTES] == ["7"]
    assert factory.call_args.args[1] == coordinator.stop_id
    assert factory.call_args.args[4] == coordinator.stop_url
    setup_platforms.assert_awaited_once_with(entry, ["sensor"])


# All route/stop IDs in this matrix are invented fixtures. It checks the URL
# grammar and local-time text invariance, never availability of real stops.
@pytest.mark.parametrize(("region", "zone"), [
    ("10001/kaliningrad", "Europe/Kaliningrad"),
    ("20/arkhangelsk", "Europe/Moscow"),
    ("213/moscow", "Europe/Moscow"),
    ("2/saint-petersburg", "Europe/Moscow"),
    ("10002/samara", "Europe/Samara"),
    ("10003/yekaterinburg", "Asia/Yekaterinburg"),
    ("10004/omsk", "Asia/Omsk"),
    ("10005/novosibirsk", "Asia/Novosibirsk"),
    ("10006/irkutsk", "Asia/Irkutsk"),
    ("10007/yakutsk", "Asia/Yakutsk"),
    ("10008/vladivostok", "Asia/Vladivostok"),
    ("10009/magadan", "Asia/Magadan"),
    ("10010/petropavlovsk-kamchatskiy", "Asia/Kamchatka"),
])
def test_region_and_timezone_are_not_lost(region, zone):
    previous_zone = os.environ.get("TZ")
    try:
        os.environ["TZ"] = zone
        time.tzset()
        raw = f"https://yandex.ru/maps/{region}/?masstransit%5BstopId%5D=stop__123456"
        stop_id, url = parse_stop_reference(raw)
        assert stop_id == "123456"
        assert url == f"https://yandex.ru/maps/{region}/stops/stop__123456/?l=masstransit"
        coordinator = _coordinator(Response(html=_html().replace("08:15", "00:05")))
        coordinator.stop_id = stop_id
        coordinator.stop_url = url
        coordinator.map_region = region
        result = _refresh(coordinator)
        assert coordinator.session.calls == [url]
        assert result["routes_dict"]["7"]["next"] == "00:05"
        assert f"/maps/{region}/?" in result["routes_dict"]["7"]["map_url"]
        # last_success_at is an absolute UTC instant regardless of host zone.
        stamp = datetime.fromisoformat(result["last_success_at"])
        assert stamp.utcoffset() == UTC.utcoffset(None)
        assert abs((datetime.now(UTC) - stamp).total_seconds()) < 5
    finally:
        if previous_zone is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous_zone
        time.tzset()
