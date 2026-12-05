"""External statistics synchronisation for South West Water.

Regular ``sensor.*`` entities are timestamped by Home Assistant at the moment
they are polled. Because South West Water smart meter data trails behind by
several hours (and can occasionally be delayed or retroactively corrected),
this module writes exact hourly consumption and cost records directly into
Home Assistant's long-term statistics table via external statistics.

On every poll, the last ``STATISTICS_LOOKBACK_DAYS`` of hourly readings are
fetched from SWW, anchored to the cumulative ``sum`` stored immediately before
the window, and written back to the recorder — automatically backfilling
delayed hours and amending any past hours that SWW revised.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import TYPE_CHECKING

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_conversion import VolumeConverter

from .api import HourlyReading
from .const import (
    CONF_SEWERAGE_RATE,
    CONF_WATER_RATE,
    DEFAULT_SEWERAGE_RATE,
    DEFAULT_WATER_RATE,
    DOMAIN,
    NAME,
    STATISTICS_INITIAL_BACKFILL_DAYS,
    STATISTICS_LOOKBACK_DAYS,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .api import SouthWestWaterClient

_LOGGER = logging.getLogger(__name__)
_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_MIN_STAT_START = dt.datetime(2000, 1, 1, tzinfo=dt.UTC)


def _meter_slug(meter_serial: str | None) -> str:
    """Convert a meter serial into a valid external statistic object ID prefix."""
    cleaned = _SLUG_RE.sub("_", (meter_serial or "").lower()).strip("_")
    return cleaned or "meter"


def usage_statistic_id(meter_serial: str | None) -> str:
    """Return the external statistic ID for hourly water usage."""
    return f"{DOMAIN}:{_meter_slug(meter_serial)}_water_usage"


def cost_statistic_id(meter_serial: str | None) -> str:
    """Return the external statistic ID for hourly water cost."""
    return f"{DOMAIN}:{_meter_slug(meter_serial)}_water_cost"


async def _async_get_base_sums(
    hass: HomeAssistant,
    usage_id: str,
    cost_id: str,
    before: dt.datetime,
) -> tuple[float, float]:
    """Return the cumulative (usage_sum, cost_sum) strictly before ``before``."""
    recorder = get_instance(hass)
    before_ts = before.timestamp()
    stat_ids = {usage_id, cost_id}

    # Check the last 31 days at hourly resolution first (fast, <= 744 rows).
    recent_start = max(_MIN_STAT_START, before - dt.timedelta(days=31))
    rows = await recorder.async_add_executor_job(
        statistics_during_period,
        hass,
        recent_start,
        before,
        stat_ids,
        "hour",
        None,
        {"sum"},
    )

    def _latest_before(stat_id: str, data: dict) -> float | None:
        candidates = [
            r["sum"]
            for r in data.get(stat_id, [])
            if r.get("start", before_ts) < before_ts and r.get("sum") is not None
        ]
        return float(candidates[-1]) if candidates else None

    usage_sum = _latest_before(usage_id, rows)
    cost_sum = _latest_before(cost_id, rows)

    if usage_sum is not None and cost_sum is not None:
        return usage_sum, cost_sum

    # Fall back to monthly resolution for any older gap before recent_start.
    older_rows = await recorder.async_add_executor_job(
        statistics_during_period,
        hass,
        _MIN_STAT_START,
        before,
        stat_ids,
        "month",
        None,
        {"sum"},
    )
    if usage_sum is None:
        usage_sum = _latest_before(usage_id, older_rows) or 0.0
    if cost_sum is None:
        cost_sum = _latest_before(cost_id, older_rows) or 0.0
    return usage_sum, cost_sum


def build_statistic_rows(
    readings: list[HourlyReading],
    *,
    base_usage_sum: float,
    base_cost_sum: float,
    combined_rate: float,
) -> tuple[list[StatisticData], list[StatisticData]]:
    """Build aligned hourly usage and cost StatisticData lists from readings."""
    usage_stats: list[StatisticData] = []
    cost_stats: list[StatisticData] = []
    running_usage = base_usage_sum
    running_cost = base_cost_sum

    for reading in readings:
        cons = reading.consumption_m3
        cost = round(cons * combined_rate, 6)
        running_usage = round(running_usage + cons, 6)
        running_cost = round(running_cost + cost, 6)
        usage_stats.append(StatisticData(start=reading.start, state=cons, sum=running_usage))
        cost_stats.append(
            StatisticData(start=reading.start, state=round(cost, 4), sum=running_cost)
        )

    return usage_stats, cost_stats


async def async_import_hourly_statistics(
    hass: HomeAssistant,
    entry: ConfigEntry,
    client: SouthWestWaterClient,
    now: dt.datetime | None = None,
) -> int:
    """Fetch recent hourly readings from SWW and import/amend HA statistics.

    Returns the number of hourly points written (0 if recorder is unavailable
    or SWW returned no hourly rows).
    """
    if "recorder" not in hass.config.components:
        _LOGGER.debug("Recorder component not loaded; skipping external statistics import")
        return 0

    serial = await client.async_get_meter_serial()
    usage_id = usage_statistic_id(serial)
    cost_id = cost_statistic_id(serial)

    recorder = get_instance(hass)
    last_stats = await recorder.async_add_executor_job(
        get_last_statistics, hass, 1, usage_id, False, {"sum"}
    )
    lookback_days = (
        STATISTICS_LOOKBACK_DAYS if last_stats.get(usage_id) else STATISTICS_INITIAL_BACKFILL_DAYS
    )

    end = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    start = end - dt.timedelta(days=lookback_days)
    readings = await client.async_get_hourly_readings(start, end)
    if not readings:
        _LOGGER.debug("No hourly readings returned for %s..%s", start.date(), end.date())
        return 0

    base_usage_sum, base_cost_sum = await _async_get_base_sums(
        hass, usage_id, cost_id, before=readings[0].start
    )

    water_rate = float(entry.options.get(CONF_WATER_RATE, DEFAULT_WATER_RATE))
    sewerage_rate = float(entry.options.get(CONF_SEWERAGE_RATE, DEFAULT_SEWERAGE_RATE))
    combined_rate = water_rate + sewerage_rate
    currency = hass.config.currency or "GBP"

    usage_stats, cost_stats = build_statistic_rows(
        readings,
        base_usage_sum=base_usage_sum,
        base_cost_sum=base_cost_sum,
        combined_rate=combined_rate,
    )

    usage_meta = StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"{NAME} Water usage",
        source=DOMAIN,
        statistic_id=usage_id,
        unit_class=VolumeConverter.UNIT_CLASS,
        unit_of_measurement=UnitOfVolume.CUBIC_METERS,
    )
    cost_meta = StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=f"{NAME} Water cost",
        source=DOMAIN,
        statistic_id=cost_id,
        unit_class=None,
        unit_of_measurement=currency,
    )

    async_add_external_statistics(hass, usage_meta, usage_stats)
    async_add_external_statistics(hass, cost_meta, cost_stats)
    _LOGGER.debug(
        "Imported %d hourly statistics for %s (%s -> %s, sum=%.3f m3)",
        len(usage_stats),
        usage_id,
        readings[0].start.isoformat(),
        readings[-1].start.isoformat(),
        usage_stats[-1]["sum"],
    )
    return len(usage_stats)
