"""Tests for hourly external statistics import and historical amendment."""

from __future__ import annotations

import datetime as dt
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.south_west_water.api import HourlyReading
from custom_components.south_west_water.const import (
    CONF_SEWERAGE_RATE,
    CONF_WATER_RATE,
    DOMAIN,
    STATISTICS_INITIAL_BACKFILL_DAYS,
    STATISTICS_LOOKBACK_DAYS,
)
from custom_components.south_west_water.statistics import (
    async_import_hourly_statistics,
    cost_statistic_id,
    usage_statistic_id,
)

from .conftest import FAKE_DATA

SERIAL = "12345678"
NOW = dt.datetime(2026, 12, 4, 12, 0, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations() -> None:
    """Disable autouse hass setup so recorder_mock initialises before hass."""


async def test_initial_import_writes_hourly_usage_and_cost(
    recorder_mock: None,
    hass: HomeAssistant,
    mock_client: AsyncMock,
) -> None:
    """First sync backfills 28 days and writes usage + cost external statistics."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=FAKE_DATA,
        options={CONF_WATER_RATE: 2.0, CONF_SEWERAGE_RATE: 3.0},  # £5/m³ combined
    )
    entry.add_to_hass(hass)

    t0 = dt.datetime(2026, 12, 3, 10, 0, tzinfo=dt.UTC)
    t1 = dt.datetime(2026, 12, 3, 11, 0, tzinfo=dt.UTC)
    mock_client.async_get_hourly_readings.return_value = [
        HourlyReading(t0, 0.100),
        HourlyReading(t1, 0.250),
    ]

    count = await async_import_hourly_statistics(hass, entry, mock_client, now=NOW)
    assert count == 2
    await async_wait_recording_done(hass)

    # First run should ask for the initial 30-day backfill window.
    call_start, call_end = mock_client.async_get_hourly_readings.call_args.args
    assert (call_end - call_start).days == STATISTICS_INITIAL_BACKFILL_DAYS

    usage_id = usage_statistic_id(SERIAL)
    cost_id = cost_statistic_id(SERIAL)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        t0,
        None,
        {usage_id, cost_id},
        "hour",
        None,
        {"state", "sum"},
    )

    usage_rows = stats[usage_id]
    assert len(usage_rows) == 2
    assert usage_rows[0]["state"] == pytest.approx(0.100)
    assert usage_rows[0]["sum"] == pytest.approx(0.100)
    assert usage_rows[1]["state"] == pytest.approx(0.250)
    assert usage_rows[1]["sum"] == pytest.approx(0.350)

    cost_rows = stats[cost_id]
    assert len(cost_rows) == 2
    assert cost_rows[0]["state"] == pytest.approx(0.50)
    assert cost_rows[0]["sum"] == pytest.approx(0.50)
    assert cost_rows[1]["state"] == pytest.approx(1.25)
    assert cost_rows[1]["sum"] == pytest.approx(1.75)


async def test_amend_historical_hour_and_backfill_delayed_hours(
    recorder_mock: None,
    hass: HomeAssistant,
    mock_client: AsyncMock,
) -> None:
    """Subsequent sync anchors to prior sum, amends revised hours, and adds delayed ones."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=FAKE_DATA,
        options={CONF_WATER_RATE: 2.0, CONF_SEWERAGE_RATE: 3.0},  # £5/m³
    )
    entry.add_to_hass(hass)

    base = dt.datetime(2026, 12, 3, 0, 0, tzinfo=dt.UTC)
    h = [base + dt.timedelta(hours=i) for i in range(5)]

    # Poll 1: hours 0..2 arrive (hour 2 initially reported as 0.0)
    mock_client.async_get_hourly_readings.return_value = [
        HourlyReading(h[0], 0.100),
        HourlyReading(h[1], 0.200),
        HourlyReading(h[2], 0.000),
    ]
    await async_import_hourly_statistics(hass, entry, mock_client, now=NOW)
    await async_wait_recording_done(hass)

    # Poll 2: lookback window starts at hour 1; hour 2 is retroactively amended
    # from 0.0 -> 0.5, and delayed hours 3 & 4 arrive.
    mock_client.async_get_hourly_readings.return_value = [
        HourlyReading(h[1], 0.200),
        HourlyReading(h[2], 0.500),
        HourlyReading(h[3], 0.150),
        HourlyReading(h[4], 0.050),
    ]
    await async_import_hourly_statistics(hass, entry, mock_client, now=NOW)
    await async_wait_recording_done(hass)

    # Second run should use the shorter 14-day lookback window.
    call_start, call_end = mock_client.async_get_hourly_readings.call_args.args
    assert (call_end - call_start).days == STATISTICS_LOOKBACK_DAYS

    usage_id = usage_statistic_id(SERIAL)
    cost_id = cost_statistic_id(SERIAL)
    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        h[0],
        None,
        {usage_id, cost_id},
        "hour",
        None,
        {"state", "sum"},
    )

    usage_rows = stats[usage_id]
    assert [r["state"] for r in usage_rows] == pytest.approx([0.10, 0.20, 0.50, 0.15, 0.05])
    assert [r["sum"] for r in usage_rows] == pytest.approx([0.10, 0.30, 0.80, 0.95, 1.00])

    cost_rows = stats[cost_id]
    assert [r["sum"] for r in cost_rows] == pytest.approx([0.50, 1.50, 4.00, 4.75, 5.00])


async def test_skips_when_recorder_not_loaded(
    hass: HomeAssistant,
    mock_client: AsyncMock,
) -> None:
    """Gracefully returns 0 when Home Assistant's recorder is not loaded."""
    entry = MockConfigEntry(domain=DOMAIN, data=FAKE_DATA)
    entry.add_to_hass(hass)

    count = await async_import_hourly_statistics(hass, entry, mock_client, now=NOW)
    assert count == 0
    mock_client.async_get_hourly_readings.assert_not_called()
