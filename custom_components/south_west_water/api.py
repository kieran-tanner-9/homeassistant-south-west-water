"""Async client for the (undocumented) South West Water My Account website.

My Account is a Salesforce Experience Cloud (LWR) site. Every action on it is an
Apex controller call made through the site's web runtime API:

1. ``LoginFormController.login`` (as a guest) returns a ``frontdoor.jsp`` URL;
   following it sets the session cookies.
2. The authenticated home page embeds a CSRF token, which must be sent as the
   ``CSRF-Token`` header on every subsequent call.
3. ``UserDashboardController.getBillingContract`` lists the customer's properties
   and ``SmartMeterController.checkSmartMeter`` returns each one's meter serial.
4. ``SmartMeterController.getMeterReades`` returns consumption per interval and
   ``SmartMeterController.getValidReadDates`` the latest read time.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import re
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, Final
from zoneinfo import ZoneInfo

import aiohttp

from .exceptions import (
    SouthWestWaterAuthError,
    SouthWestWaterConnectionError,
    SouthWestWaterResponseError,
    SWWApiError,
)

_LOGGER = logging.getLogger(__name__)

ORIGIN: Final = "https://myaccount.southwestwater.co.uk"
SITE_URL: Final = f"{ORIGIN}/swwmyaccount"
APEX_URL: Final = f"{SITE_URL}/webruntime/api/apex/execute"

# Apex classes are referenced by their Salesforce record ID, as the site does.
LOGIN_CLASS: Final = "@udd/01pNz0000033YlC"  # LoginFormController
DASHBOARD_CLASS: Final = "@udd/01pNz000002jOaV"  # UserDashboardController
SMART_METER_CLASS: Final = "@udd/01pNz000003HbRQ"  # SmartMeterController

REQUEST_TIMEOUT: Final = aiohttp.ClientTimeout(total=30)
DEFAULT_HEADERS: Final = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) HomeAssistant-SouthWestWater",
    "Accept": "application/json, text/plain, */*",
}
SITE_TZ: Final = ZoneInfo("Europe/London")
MIN_READING_DATETIME: Final = dt.datetime(2000, 1, 1, tzinfo=dt.UTC)
_CSRF_RE: Final = re.compile(r'"csrfToken"\s*:\s*"((?:[^"\\]|\\.)+)"')


@dataclass(frozen=True, slots=True)
class MeterUsage:
    """Cumulative usage reported by the smart meter endpoint."""

    total_usage_m3: float
    latest_reading: dt.datetime | None


@dataclass(frozen=True, slots=True)
class HourlyReading:
    """Water consumption for a single UTC clock hour."""

    start: dt.datetime
    consumption_m3: float


def _parse_timestamp(value: Any) -> dt.datetime | None:
    """Parse an ISO 8601 timestamp (UK local time if naive), or return None."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=SITE_TZ)


def _site_date(value: dt.date) -> str:
    """Format a date the way the website does (unpadded ``YYYY-M-D``)."""
    return f"{value.year}-{value.month}-{value.day}"


class SouthWestWaterClient:
    """Client for the South West Water My Account website.

    Authentication is cookie based, so pass a session dedicated to this client
    (e.g. ``async_create_clientsession``) rather than HA's shared session.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        meter_ref: str | None = None,
        last_good_usage: MeterUsage | None = None,
    ) -> None:
        """Initialise the client.

        ``meter_ref`` is the smart meter serial number. If omitted (or not found
        on the account) the first smart meter on the account is used.
        """
        self._session = session
        self._username = username
        self._password = password
        self._meter_ref = (meter_ref or "").strip() or None
        self._serial: str | None = None
        self._csrf_token: str | None = None
        self._last_good_usage = last_good_usage

    @property
    def last_good_usage(self) -> MeterUsage | None:
        """Return the last validated usage reading."""
        return self._last_good_usage

    @last_good_usage.setter
    def last_good_usage(self, value: MeterUsage | None) -> None:
        """Set the last validated usage reading."""
        self._last_good_usage = value

    @property
    def meter_serial(self) -> str | None:
        """Return the smart meter serial in use, once discovered."""
        return self._serial

    def _clear_cookies(self) -> None:
        """Clear the session cookie jar to prevent stale session cookies."""
        cookie_jar = getattr(self._session, "cookie_jar", None)
        if cookie_jar is not None and hasattr(cookie_jar, "clear"):
            cookie_jar.clear()

    async def async_login(self) -> None:
        """Authenticate, raising SouthWestWaterAuthError if rejected."""
        self._clear_cookies()
        self._csrf_token = None
        _LOGGER.debug("Logging in to South West Water My Account (fresh session)")

        status, data = await self._post_apex(
            LOGIN_CLASS,
            "login",
            {
                "myaccountUsername": self._username,
                "password": self._password,
                "basePathValue": f"{SITE_URL}/",
            },
            guest=True,
        )
        if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise SouthWestWaterAuthError("Login rejected")
        if status != HTTPStatus.OK or not isinstance(data, dict):
            raise SouthWestWaterResponseError(f"Unexpected login response ({status})")
        redirect = data.get("returnValue")
        if not redirect:
            # The site returns no URL when the username or password is wrong.
            raise SouthWestWaterAuthError("Invalid username or password")
        if not isinstance(redirect, str) or not redirect.startswith(f"{ORIGIN}/"):
            raise SouthWestWaterResponseError("Unexpected login redirect")

        # Following the frontdoor URL sets the session cookies.
        status, _ = await self._get(redirect)
        if status != HTTPStatus.OK:
            raise SouthWestWaterResponseError(f"Unexpected session response ({status})")

        status, html = await self._get(f"{SITE_URL}/")
        if status != HTTPStatus.OK:
            raise SouthWestWaterResponseError(f"Unexpected home page response ({status})")
        match = _CSRF_RE.search(html)
        if match is None or '"isGuest":false' not in html:
            raise SouthWestWaterAuthError("Session not established after login")
        try:
            self._csrf_token = json.loads(f'"{match.group(1)}"')
        except ValueError as err:
            raise SouthWestWaterResponseError("Malformed CSRF token") from err

    async def async_get_meter_serial(self) -> str:
        """Return the smart meter serial to poll, discovering it if needed."""
        if self._serial is not None:
            return self._serial

        contracts = await self._call(DASHBOARD_CLASS, "getBillingContract", {})
        addresses = contracts.get("addressesMap") if isinstance(contracts, dict) else None
        if not isinstance(addresses, list):
            raise SWWApiError("Billing contract response missing addressesMap")

        serials: list[str] = []
        for address in addresses:
            contract_id = address.get("id") if isinstance(address, dict) else None
            if not contract_id:
                continue
            meter = await self._call(
                SMART_METER_CLASS, "checkSmartMeter", {"billingContractId": contract_id}
            )
            if isinstance(meter, dict) and meter.get("IsSmartMeter") and meter.get("SerialNumber"):
                serials.append(str(meter["SerialNumber"]).strip())

        if not serials:
            raise SWWApiError("No smart meter found on this account")
        if self._meter_ref and self._meter_ref in serials:
            self._serial = self._meter_ref
        else:
            if self._meter_ref:
                _LOGGER.warning(
                    "Configured meter reference not found among the %d smart meter(s) "
                    "on this account; using the first one",
                    len(serials),
                )
            self._serial = serials[0]
        return self._serial

    async def async_get_usage(
        self,
        start: dt.datetime,
        end: dt.datetime,
        interval: str = "month",
    ) -> MeterUsage:
        """Return cumulative usage between two datetimes."""
        # Always log in freshly with a cleared cookie jar for each usage refresh.
        await self.async_login()
        serial = await self.async_get_meter_serial()

        start_date = start.astimezone(SITE_TZ).date()
        end_date = end.astimezone(SITE_TZ).date()
        _LOGGER.debug(
            "South West Water poll date window: start=%s, end=%s, interval=%s",
            start_date,
            end_date,
            interval,
        )
        reads = await self._call(
            SMART_METER_CLASS,
            "getMeterReades",
            {
                "serialNumber": serial,
                "startDate": _site_date(start_date),
                "endDate": _site_date(end_date),
                "interval": interval,
            },
        )
        if not isinstance(reads, dict) or not reads.get("IsDataPresent"):
            raise SWWApiError("Usage response reports no data present")
        rows = reads.get("Body")
        if not isinstance(rows, list) or not rows:
            raise SWWApiError("Usage response has no readings")
        _LOGGER.debug("South West Water usage response: %d rows", len(rows))

        # 1. Validate and sum consumption
        total = 0.0
        for row in rows:
            raw = row.get("Cons") if isinstance(row, dict) else None
            if raw is None or isinstance(raw, bool):
                raise SWWApiError("Usage row missing consumption")
            try:
                value = float(raw)
            except (ValueError, TypeError) as err:
                raise SWWApiError(f"Usage row consumption is not a number: {raw!r}") from err
            if math.isnan(value) or math.isinf(value):
                raise SWWApiError(f"Usage row consumption is not finite: {value}")
            total += value
        total = round(total, 3)

        # 2. Validate latest reading time
        latest_reading = await self._async_get_latest_reading(serial)
        if latest_reading is None or latest_reading < MIN_READING_DATETIME:
            raise SWWApiError("Latest reading time invalid or before 2000")

        # 3. Check against last good value
        if self._last_good_usage is not None:
            last_total = self._last_good_usage.total_usage_m3
            last_reading = self._last_good_usage.latest_reading
            last_year = last_reading.year if last_reading else None

            is_rollover = False
            if last_year is not None:
                if latest_reading.year > last_year or start_date.year > last_year:
                    is_rollover = True

            if total < last_total and not is_rollover:
                raise SWWApiError(
                    f"Total usage decreased from {last_total} to {total} without a year rollover"
                )

        _LOGGER.debug(
            "South West Water poll parsed: total_usage_m3=%.3f, latest_reading=%s",
            total,
            latest_reading.isoformat(),
        )

        usage = MeterUsage(total, latest_reading)
        self._last_good_usage = usage
        return usage

    async def async_get_year_to_date(self, now: dt.datetime | None = None) -> MeterUsage:
        """Return usage from 1 January (UK time) of the current year until now."""
        now = (now or dt.datetime.now(dt.UTC)).astimezone(SITE_TZ)
        start = dt.datetime(now.year, 1, 1, tzinfo=SITE_TZ)
        return await self.async_get_usage(start, now)

    async def async_get_hourly_readings(
        self,
        start: dt.datetime,
        end: dt.datetime,
    ) -> list[HourlyReading]:
        """Return hourly consumption rows between two datetimes, sorted ascending.

        Reuses the current authenticated session if one is already established
        (e.g. immediately after ``async_get_year_to_date``); otherwise logs in.
        """
        if self._csrf_token is None:
            await self.async_login()
        serial = await self.async_get_meter_serial()

        start_date = start.astimezone(SITE_TZ).date()
        end_date = end.astimezone(SITE_TZ).date()
        _LOGGER.debug(
            "South West Water hourly poll window: start=%s, end=%s",
            start_date,
            end_date,
        )
        reads = await self._call(
            SMART_METER_CLASS,
            "getMeterReades",
            {
                "serialNumber": serial,
                "startDate": _site_date(start_date),
                "endDate": _site_date(end_date),
                "interval": "hour",
            },
        )
        if not isinstance(reads, dict) or not reads.get("IsDataPresent"):
            return []
        rows = reads.get("Body")
        if not isinstance(rows, list) or not rows:
            return []

        by_hour: dict[dt.datetime, float] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            parsed = _parse_timestamp(row.get("ReadDateTime"))
            if parsed is None or parsed < MIN_READING_DATETIME:
                continue
            raw = row.get("Cons")
            if raw is None or isinstance(raw, bool):
                raise SWWApiError("Hourly usage row missing consumption")
            try:
                value = float(raw)
            except (ValueError, TypeError) as err:
                raise SWWApiError(f"Hourly usage consumption is not a number: {raw!r}") from err
            if math.isnan(value) or math.isinf(value) or value < 0:
                raise SWWApiError(f"Hourly usage consumption invalid: {value}")

            hour_utc = parsed.astimezone(dt.UTC).replace(minute=0, second=0, microsecond=0)
            by_hour[hour_utc] = round(by_hour.get(hour_utc, 0.0) + value, 6)

        return [HourlyReading(hour, cons) for hour, cons in sorted(by_hour.items())]

    async def _async_get_latest_reading(self, serial: str) -> dt.datetime | None:
        """Return the time of the most recent meter read."""
        dates = await self._call(SMART_METER_CLASS, "getValidReadDates", {"serialNumber": serial})
        if not isinstance(dates, dict) or not dates.get("IsDataPresent"):
            return None
        body = dates.get("Body")
        return _parse_timestamp(body.get("LatestReadDateTime")) if isinstance(body, dict) else None

    async def _call(self, classname: str, method: str, params: dict[str, Any]) -> Any:
        """Call an authenticated Apex method, re-logging in once if rejected."""
        if self._csrf_token is None:
            await self.async_login()
        status, data = await self._post_apex(classname, method, params)
        if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            _LOGGER.debug("%s rejected (%s); re-authenticating and retrying", method, status)
            await self.async_login()
            status, data = await self._post_apex(classname, method, params)
        if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise SouthWestWaterAuthError("Session rejected after re-login")
        if status != HTTPStatus.OK:
            raise SWWApiError(f"Unexpected {method} response status ({status})")
        if not isinstance(data, dict) or "returnValue" not in data:
            raise SWWApiError(f"Unexpected {method} response body")
        return data["returnValue"]

    async def _post_apex(
        self, classname: str, method: str, params: dict[str, Any], *, guest: bool = False
    ) -> tuple[int, Any]:
        """POST an Apex action and return (status, parsed body or None)."""
        headers = {**DEFAULT_HEADERS, "Origin": ORIGIN, "Referer": f"{SITE_URL}/"}
        if not guest and self._csrf_token:
            headers["CSRF-Token"] = self._csrf_token
        payload = {
            "namespace": "",
            "classname": classname,
            "method": method,
            "isContinuation": False,
            "params": params,
            "cacheable": False,
        }
        query = {"language": "en-GB", "asGuest": str(guest).lower(), "htmlEncode": "false"}
        try:
            async with self._session.post(
                APEX_URL, params=query, json=payload, headers=headers, timeout=REQUEST_TIMEOUT
            ) as resp:
                text = await resp.text()
                if resp.status >= HTTPStatus.BAD_REQUEST:
                    # Never includes the request payload, so no credentials.
                    _LOGGER.debug("Apex %s returned HTTP %s: %.300s", method, resp.status, text)
                try:
                    body = json.loads(text)
                except ValueError:
                    body = None
                return resp.status, body
        except (TimeoutError, aiohttp.ClientError) as err:
            raise SouthWestWaterConnectionError("Cannot reach South West Water") from err

    async def _get(self, url: str) -> tuple[int, str]:
        """GET a page (following redirects) and return (status, text)."""
        try:
            async with self._session.get(
                url, headers=DEFAULT_HEADERS, timeout=REQUEST_TIMEOUT
            ) as resp:
                return resp.status, await resp.text()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise SouthWestWaterConnectionError("Cannot reach South West Water") from err
