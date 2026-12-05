"""Tests for the South West Water API client (fake data only)."""

from __future__ import annotations

import datetime as dt
import json as jsonlib
from typing import Any

import aiohttp
import pytest

from custom_components.south_west_water.api import (
    APEX_URL,
    DASHBOARD_CLASS,
    LOGIN_CLASS,
    ORIGIN,
    SITE_TZ,
    SITE_URL,
    SMART_METER_CLASS,
    SouthWestWaterClient,
)
from custom_components.south_west_water.exceptions import (
    SouthWestWaterAuthError,
    SouthWestWaterConnectionError,
    SouthWestWaterResponseError,
    SWWApiError,
)

NOW = dt.datetime(2026, 6, 15, 10, 30, tzinfo=dt.UTC)
FRONTDOOR = f"{ORIGIN}/swwmyaccountvforcesite/secur/frontdoor.jsp?otp=fake"
HOME_HTML = (
    "<script>LWR.define('@app/user', [], function() { return "
    '{"isGuest":false,"id":"005000000000000","csrfToken":"fake.token\\u003d"}; });</script>'
)
SERIAL = "12345678"


def ok(value: Any) -> tuple[int, Any]:
    """Wrap a value the way the Apex endpoint does."""
    return 200, {"returnValue": value, "cacheable": False}


LOGIN_OK = ok(FRONTDOOR)
CONTRACTS_OK = ok({"accountNumber": "000", "addressesMap": [{"id": "a0B000000000001"}]})
SMART_OK = ok({"IsSmartMeter": True, "SerialNumber": SERIAL, "ActiveLocation": True})
DATES_OK = ok(
    {
        "IsDataPresent": True,
        "Body": {
            "EarliestReadDateTime": "2024-10-04T12:00:00",
            "LatestReadDateTime": "2026-06-15T09:00:00",
        },
    }
)


def reads(*cons: Any) -> tuple[int, Any]:
    """Build a getMeterReades response with one row per consumption value."""
    rows = [
        {"ReadDateTime": f"2026-{i + 1:02d}-28T00:00:00", "Cons": c} for i, c in enumerate(cons)
    ]
    return ok({"IsDataPresent": True, "Body": rows})


class FakeResponse:
    """Minimal stand-in for aiohttp.ClientResponse."""

    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._body = body

    async def __aenter__(self) -> FakeResponse:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def text(self) -> str:
        if self._body is None:
            return ""
        if isinstance(self._body, str):
            return self._body
        return jsonlib.dumps(self._body)


class FakeCookieJar:
    """Mock aiohttp cookie jar."""

    def __init__(self) -> None:
        self.clear_count = 0

    def clear(self) -> None:
        self.clear_count += 1


Reply = tuple[int, Any] | Exception


class FakeSession:
    """Routes requests to queued replies, keyed by Apex method or page.

    Keys are Apex method names (``login``, ``getMeterReades``...) or ``frontdoor``
    and ``home`` for GETs. The last reply in each queue is reused.
    """

    def __init__(self, routes: dict[str, list[Reply]]) -> None:
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls: list[dict[str, Any]] = []
        self.cookie_jar = FakeCookieJar()

    def _reply(self, key: str) -> FakeResponse:
        queue = self.routes[key]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return FakeResponse(*item)

    def post(
        self, url: str, *, json: dict[str, Any], params: dict[str, str], headers: dict, **_: Any
    ) -> FakeResponse:
        self.calls.append({"url": url, "json": json, "params": params, "headers": headers})
        return self._reply(json["method"])

    def get(self, url: str, **_: Any) -> FakeResponse:
        self.calls.append({"url": url})
        return self._reply("frontdoor" if url == FRONTDOOR else "home")

    def apex_calls(self, method: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c.get("json", {}).get("method") == method]


def make_client(
    meter_ref: str | None = SERIAL, **overrides: list[Reply]
) -> tuple[SouthWestWaterClient, FakeSession]:
    routes: dict[str, list[Reply]] = {
        "login": [LOGIN_OK],
        "frontdoor": [(200, "<html></html>")],
        "home": [(200, HOME_HTML)],
        "getBillingContract": [CONTRACTS_OK],
        "checkSmartMeter": [SMART_OK],
        "getValidReadDates": [DATES_OK],
        "getMeterReades": [reads("1.5", "2.25")],
        **overrides,
    }
    session = FakeSession(routes)
    client = SouthWestWaterClient(session, "user@example.invalid", "fake-pass", meter_ref)  # type: ignore[arg-type]
    return client, session


# --- Login -----------------------------------------------------------------


async def test_login_success_sets_csrf() -> None:
    client, session = make_client()
    await client.async_login()
    login = session.apex_calls("login")[0]
    assert login["url"] == APEX_URL
    assert login["params"]["asGuest"] == "true"
    assert login["json"]["classname"] == LOGIN_CLASS
    assert login["json"]["params"] == {
        "myaccountUsername": "user@example.invalid",
        "password": "fake-pass",
        "basePathValue": f"{SITE_URL}/",
    }
    assert "CSRF-Token" not in login["headers"]
    assert [c["url"] for c in session.calls if "json" not in c] == [FRONTDOOR, f"{SITE_URL}/"]


async def test_login_bad_credentials() -> None:
    client, _ = make_client(login=[(200, {"cacheable": True})])
    with pytest.raises(SouthWestWaterAuthError):
        await client.async_login()


async def test_login_http_401() -> None:
    client, _ = make_client(login=[(401, None)])
    with pytest.raises(SouthWestWaterAuthError):
        await client.async_login()


async def test_login_server_error() -> None:
    client, _ = make_client(login=[(500, None)])
    with pytest.raises(SouthWestWaterResponseError):
        await client.async_login()


async def test_login_rejects_foreign_redirect() -> None:
    client, _ = make_client(login=[ok("https://evil.example/frontdoor.jsp")])
    with pytest.raises(SouthWestWaterResponseError):
        await client.async_login()


async def test_login_session_not_established() -> None:
    guest_html = '{"isGuest":true,"csrfToken":"x"}'
    client, _ = make_client(home=[(200, guest_html)])
    with pytest.raises(SouthWestWaterAuthError):
        await client.async_login()


async def test_login_clears_cookie_jar() -> None:
    client, session = make_client()
    await client.async_login()
    assert session.cookie_jar.clear_count == 1


# --- Meter discovery -------------------------------------------------------


async def test_authenticated_calls_send_decoded_csrf() -> None:
    client, session = make_client()
    await client.async_login()
    await client.async_get_meter_serial()
    call = session.apex_calls("getBillingContract")[0]
    assert call["params"]["asGuest"] == "false"
    assert call["json"]["classname"] == DASHBOARD_CLASS
    assert call["headers"]["CSRF-Token"] == "fake.token="


async def test_meter_serial_discovered_without_ref() -> None:
    client, session = make_client(meter_ref=None)
    assert await client.async_get_meter_serial() == SERIAL
    assert client.meter_serial == SERIAL
    check = session.apex_calls("checkSmartMeter")[0]
    assert check["json"]["classname"] == SMART_METER_CLASS
    assert check["json"]["params"] == {"billingContractId": "a0B000000000001"}


async def test_meter_serial_prefers_configured_ref() -> None:
    client, _ = make_client(
        meter_ref="87654321",
        getBillingContract=[ok({"addressesMap": [{"id": "a1"}, {"id": "a2"}, {"id": "a3"}]})],
        checkSmartMeter=[
            ok({"IsSmartMeter": False, "SerialNumber": "11111111"}),
            ok({"IsSmartMeter": True, "SerialNumber": SERIAL}),
            ok({"IsSmartMeter": True, "SerialNumber": "87654321"}),
        ],
    )
    assert await client.async_get_meter_serial() == "87654321"


async def test_meter_serial_falls_back_when_ref_unknown() -> None:
    client, _ = make_client(meter_ref="99999999")
    assert await client.async_get_meter_serial() == SERIAL


async def test_no_smart_meter_raises() -> None:
    client, _ = make_client(checkSmartMeter=[ok({"IsSmartMeter": False})])
    with pytest.raises(SWWApiError):
        await client.async_get_meter_serial()


async def test_missing_contracts_raises() -> None:
    client, _ = make_client(getBillingContract=[ok(None)])
    with pytest.raises(SWWApiError):
        await client.async_get_meter_serial()


# --- Usage -----------------------------------------------------------------


async def test_usage_year_to_date() -> None:
    client, _ = make_client()
    usage = await client.async_get_year_to_date(NOW)
    assert usage.total_usage_m3 == pytest.approx(3.75)
    assert usage.latest_reading == dt.datetime(2026, 6, 15, 9, tzinfo=SITE_TZ)


async def test_usage_request_payload() -> None:
    client, session = make_client()
    await client.async_get_year_to_date(NOW)
    call = session.apex_calls("getMeterReades")[-1]
    assert call["json"]["params"] == {
        "serialNumber": SERIAL,
        "startDate": "2026-1-1",  # unpadded, as the website sends it
        "endDate": "2026-6-15",
        "interval": "month",
    }


async def test_usage_uses_uk_date_for_window() -> None:
    """23:30 UTC on 31 May is already 1 June in the UK (BST)."""
    client, session = make_client()
    await client.async_get_year_to_date(dt.datetime(2026, 5, 31, 23, 30, tzinfo=dt.UTC))
    assert session.apex_calls("getMeterReades")[-1]["json"]["params"]["endDate"] == "2026-6-1"


async def test_usage_no_data_present_fails() -> None:
    client, _ = make_client(getMeterReades=[ok({"IsDataPresent": False})])
    with pytest.raises(SWWApiError):
        await client.async_get_year_to_date(NOW)


async def test_usage_empty_rows_fails() -> None:
    client, _ = make_client(getMeterReades=[ok({"IsDataPresent": True, "Body": []})])
    with pytest.raises(SWWApiError):
        await client.async_get_year_to_date(NOW)


@pytest.mark.parametrize("bad", [None, True, "NaN", "inf", "not-a-number"])
async def test_usage_invalid_consumption_fails(bad: Any) -> None:
    client, _ = make_client(getMeterReades=[reads("1.0", bad)])
    with pytest.raises(SWWApiError):
        await client.async_get_year_to_date(NOW)


async def test_usage_without_latest_reading_fails() -> None:
    client, _ = make_client(getValidReadDates=[ok({"IsDataPresent": False})])
    with pytest.raises(SWWApiError):
        await client.async_get_year_to_date(NOW)


async def test_usage_reading_date_before_2000_fails() -> None:
    client, _ = make_client(
        getValidReadDates=[
            ok({"IsDataPresent": True, "Body": {"LatestReadDateTime": "0001-01-01T00:00:00"}})
        ]
    )
    with pytest.raises(SWWApiError):
        await client.async_get_year_to_date(NOW)


async def test_usage_html_body_fails() -> None:
    client, _ = make_client(getMeterReades=[(200, "<!DOCTYPE html><html>Error</html>")])
    with pytest.raises(SWWApiError):
        await client.async_get_year_to_date(NOW)


async def test_usage_server_error_fails() -> None:
    client, _ = make_client(getMeterReades=[(500, {"message": "boom"})])
    with pytest.raises(SWWApiError):
        await client.async_get_year_to_date(NOW)


async def test_usage_reauthenticates_on_401() -> None:
    client, session = make_client(getMeterReades=[(401, None), reads("9")])
    usage = await client.async_get_year_to_date(NOW)
    assert usage.total_usage_m3 == 9
    assert len(session.apex_calls("login")) == 2


async def test_usage_auth_failure_after_retry() -> None:
    client, _ = make_client(getMeterReades=[(401, None)])
    with pytest.raises(SouthWestWaterAuthError):
        await client.async_get_year_to_date(NOW)


async def test_usage_drop_without_rollover_fails() -> None:
    client, _ = make_client(getMeterReades=[reads("53.431"), reads("40.0")])
    await client.async_get_year_to_date(NOW)
    with pytest.raises(SWWApiError):
        await client.async_get_year_to_date(NOW)


async def test_usage_drop_with_year_rollover_succeeds() -> None:
    dec31 = dt.datetime(2026, 12, 31, 10, 0, tzinfo=dt.UTC)
    jan02 = dt.datetime(2027, 1, 2, 10, 0, tzinfo=dt.UTC)
    client, _ = make_client(
        getMeterReades=[reads("99.123"), reads("0.456")],
        getValidReadDates=[
            ok({"IsDataPresent": True, "Body": {"LatestReadDateTime": "2026-12-31T09:00:00"}}),
            ok({"IsDataPresent": True, "Body": {"LatestReadDateTime": "2027-01-02T09:00:00"}}),
        ],
    )
    first = await client.async_get_year_to_date(dec31)
    assert first.total_usage_m3 == pytest.approx(99.123)

    second = await client.async_get_year_to_date(jan02)
    assert second.total_usage_m3 == pytest.approx(0.456)
    assert second.latest_reading == dt.datetime(2027, 1, 2, 9, tzinfo=SITE_TZ)


async def test_meter_serial_cached_between_polls() -> None:
    client, session = make_client()
    await client.async_get_year_to_date(NOW)
    await client.async_get_year_to_date(NOW)
    assert len(session.apex_calls("getBillingContract")) == 1


# --- Transport errors ------------------------------------------------------


async def test_connection_error() -> None:
    client, _ = make_client(login=[aiohttp.ClientConnectionError()])
    with pytest.raises(SouthWestWaterConnectionError):
        await client.async_login()


async def test_timeout_on_page_fetch() -> None:
    client, _ = make_client(frontdoor=[TimeoutError()])
    with pytest.raises(SouthWestWaterConnectionError):
        await client.async_login()


# --- Hourly readings -------------------------------------------------------


async def test_hourly_readings_parsed_and_converted_to_utc() -> None:
    """UK BST timestamps (UTC+1 in June) are converted to UTC and sorted."""
    client, session = make_client(
        getMeterReades=[
            ok(
                {
                    "IsDataPresent": True,
                    "Body": [
                        {"ReadDateTime": "2026-06-15T02:00:00", "Cons": "0.125"},
                        {"ReadDateTime": "2026-06-15T01:00:00", "Cons": "0.05"},
                    ],
                }
            )
        ]
    )
    start = dt.datetime(2026, 6, 14, 0, tzinfo=dt.UTC)
    end = dt.datetime(2026, 6, 15, 10, tzinfo=dt.UTC)
    rows = await client.async_get_hourly_readings(start, end)

    assert len(rows) == 2
    # 01:00 BST -> 00:00 UTC, 02:00 BST -> 01:00 UTC
    assert rows[0].start == dt.datetime(2026, 6, 15, 0, 0, tzinfo=dt.UTC)
    assert rows[0].consumption_m3 == pytest.approx(0.05)
    assert rows[1].start == dt.datetime(2026, 6, 15, 1, 0, tzinfo=dt.UTC)
    assert rows[1].consumption_m3 == pytest.approx(0.125)

    call = session.apex_calls("getMeterReades")[-1]
    assert call["json"]["params"]["interval"] == "hour"
    assert call["json"]["params"]["startDate"] == "2026-6-14"
    assert call["json"]["params"]["endDate"] == "2026-6-15"


async def test_hourly_readings_empty_returns_empty_list() -> None:
    client, _ = make_client(getMeterReades=[ok({"IsDataPresent": False})])
    rows = await client.async_get_hourly_readings(NOW - dt.timedelta(days=1), NOW)
    assert rows == []


async def test_hourly_readings_negative_consumption_raises() -> None:
    client, _ = make_client(
        getMeterReades=[
            ok(
                {
                    "IsDataPresent": True,
                    "Body": [{"ReadDateTime": "2026-06-15T01:00:00", "Cons": "-0.5"}],
                }
            )
        ]
    )
    with pytest.raises(SWWApiError):
        await client.async_get_hourly_readings(NOW - dt.timedelta(days=1), NOW)
