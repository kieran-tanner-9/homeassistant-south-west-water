<p align="center">
  <img src="https://raw.githubusercontent.com/kieran-tanner-9/homeassistant-south-west-water/main/custom_components/south_west_water/brand/icon.png" alt="South West Water" width="128">
</p>

<h1 align="center">South West Water for Home Assistant</h1>

<p align="center">
  Smart meter water usage and cost tracking in Home Assistant, ready for the Energy dashboard.
</p>

<p align="center">
  <a href="https://github.com/kieran-tanner-9/homeassistant-south-west-water/releases"><img alt="Release" src="https://img.shields.io/github/v/release/kieran-tanner-9/homeassistant-south-west-water?style=flat-square"></a>
  <a href="https://hacs.xyz"><img alt="HACS" src="https://img.shields.io/badge/HACS-Default-41BDF5?style=flat-square"></a>
  <a href="https://github.com/kieran-tanner-9/homeassistant-south-west-water/actions/workflows/validate.yml"><img alt="Validate" src="https://img.shields.io/github/actions/workflow/status/kieran-tanner-9/homeassistant-south-west-water/validate.yml?branch=main&label=validate&style=flat-square"></a>
  <a href="https://github.com/kieran-tanner-9/homeassistant-south-west-water/actions/workflows/lint.yml"><img alt="Lint" src="https://img.shields.io/github/actions/workflow/status/kieran-tanner-9/homeassistant-south-west-water/lint.yml?branch=main&label=lint&style=flat-square"></a>
  <a href="https://github.com/kieran-tanner-9/homeassistant-south-west-water/actions/workflows/tests.yml"><img alt="Tests" src="https://img.shields.io/github/actions/workflow/status/kieran-tanner-9/homeassistant-south-west-water/tests.yml?branch=main&label=tests&style=flat-square"></a>
  <a href="LICENSE"><img alt="Licence" src="https://img.shields.io/github/license/kieran-tanner-9/homeassistant-south-west-water?style=flat-square"></a>
  <a href="https://buymeacoffee.com/kierantanner9"><img alt="Buy Me A Coffee" src="https://img.shields.io/badge/Buy%20Me%20a%20Coffee-ffdd00?style=flat-square&logo=buy-me-a-coffee&logoColor=black"></a>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=kieran-tanner-9&repository=homeassistant-south-west-water&category=integration"><img alt="Open in HACS" src="https://my.home-assistant.io/badges/hacs_repository.svg"></a>
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=south_west_water"><img alt="Add integration" src="https://my.home-assistant.io/badges/config_flow_start.svg"></a>
</p>

> [!WARNING]
> **Unofficial.** Not affiliated with South West Water. It uses an undocumented
> web API that may change or stop working without notice.

## Features

- 💧 **Water usage sensor** in m³ (`water` device class, `total_increasing`), plus **backdated hourly statistics** (`south_west_water:<meter>_water_usage` & `water_cost`) so the Energy dashboard matches South West Water's own hourly/daily charts even when readings are delayed.
- 💷 **Cost tracking**:
  - **Water cost**: Cumulative volumetric usage cost (`monetary` device class), usable directly in the Energy dashboard.
  - **Volumetric rate**: Combined clean water & sewerage rate per m³.
  - **Standing charge**: Accumulated year-to-date fixed charges.
  - **Total cost**: Overall estimated water bill year-to-date (usage + standing charges).
- ⚙️ **Customizable tariffs**: Set your water supply, sewerage, and daily standing charges. Pre-filled with standard South West Water metered rates, easily adjustable if you have a septic tank (no sewerage charge) or special allowances/discounts.
- 🔄 **Options flow**: When annual rates change around April 1st, click **Configure** in Home Assistant to update your tariffs instantly.
- 🔌 **One device** per meter, set up entirely from the UI.
- 🔁 **Re-authentication prompt** if your username or password ever changes.
- 🕒 Polls every 6 hours, with a `last_reading` attribute showing when the utility last read the meter.
- 🔒 Credentials and meter reference are automatically redacted from diagnostics.

## Requirements

- Home Assistant 2026.10 or later
- A South West Water **My Account** login (at [myaccount.southwestwater.co.uk](https://myaccount.southwestwater.co.uk/swwmyaccount/)) with a smart meter

> [!IMPORTANT]
> South West Water moved My Account to a new website in late 2026. Versions before 2.0.0 can no
> longer sign in. After updating, existing setups should work without changes as long as your
> username and password still work on the new site. If they don't, Home Assistant will ask you to
> sign in again.

## Installation (Marketplace / HACS)

South West Water is in the default catalog — no custom repository needed.

### Home Assistant 2026.11 or newer (Marketplace)

Starting with Home Assistant 2026.11, HACS is built into Home Assistant as **Marketplace** ([more info](https://www.hacs.xyz/docs/marketplace/)).

1. Go to **Settings → Marketplace** and search for **South West Water** (or click **Open in HACS** above — `/hacs` redirects to Marketplace).
2. Click **Download** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration** (or click **Add integration** above) and choose **South West Water**.

### Home Assistant 2026.10 (HACS)

1. Click **Open in HACS** above, or open **HACS** in Home Assistant and search for **South West Water**.
2. Click **Download** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration** (or click **Add integration** above) and choose **South West Water**.

## Energy Dashboard Setup

### Recommended: Exact Hourly Alignment (External Statistics)

Because South West Water's smart meter readings often arrive several hours behind, regular Home Assistant sensors log usage at the time of the poll rather than when you actually used the water.

To keep your Energy dashboard lined up with the South West Water website, this integration also imports **hourly external statistics** directly into Home Assistant's history:
- On first setup, it backfills the **last 28 days** of hourly usage and cost.
- On every 6-hour poll, it re-checks the **last 14 days**, filling in any delayed hours and automatically correcting past hours if SWW revises them.

To use this in the Energy dashboard:
1. Navigate to **Settings → Dashboards → Energy**.
2. Under **Water consumption**, click **Add water source** (or edit your existing meter).
3. Select **South West Water Water usage** (`south_west_water:<meter>_water_usage`).
4. Under **Water cost**, choose **"Use an entity tracking the total costs"** and select **South West Water Water cost** (`south_west_water:<meter>_water_cost`).
5. Click **Save**.

> [!TIP]
> The standard `sensor.south_west_water_*` entities are still available for dashboard cards, automations, or if you prefer the simpler year-to-date sensor in the Energy dashboard.

## Configuration & Tariffs

| Setting | Default | Description |
| --- | --- | --- |
| **Email address or username** | — | What you type into the Username box on My Account (normally your email) |
| **Password** | — | Your My Account password |
| **Meter serial number** | *auto* | Optional. Your smart meter is found automatically; only needed if your account has more than one |
| **Water supply rate** | £2.7129 / m³ | Clean water rate per m³ |
| **Sewerage rate** | £3.8440 / m³ | Wastewater rate per m³ (set to 0 if on a septic tank) |
| **Water standing charge** | £0.1630 / day | Daily service charge for clean water |
| **Sewerage standing charge** | £0.2073 / day | Daily service charge for wastewater (set to 0 if on a septic tank) |

> [!NOTE]
> The usage total is **year-to-date** and restarts each 1 January. Home Assistant
> treats that drop as a meter reset, so long-term statistics keep adding up smoothly.

## Troubleshooting

### Why did my water usage drop to 0 or become unavailable?

South West Water's website occasionally returns no data, or an empty reading, if the session expires between polls or the smart meter backend can't fetch fresh readings for a while.

The integration automatically detects this, rejects empty or dropped payloads, and preserves your last valid reading across transient poll failures to ensure your Home Assistant Energy dashboard statistics are never corrupted by zero readings. If multiple consecutive polls fail, the sensor transitions to `unavailable` until valid readings resume.

### Debug Logging

If the integration fails to set up or update, enable debug logging and check the log:

```yaml
logger:
  logs:
    custom_components.south_west_water: debug
```

The log records HTTP status codes, poll date windows, response keys, and parsed totals—never your credentials, tokens, or meter references.

## Support

If this integration helps you track your water usage and bills, consider buying a coffee!

<a href="https://buymeacoffee.com/kierantanner9"><img src="https://img.buymeacoffee.com/button-api/?text=Buy%20me%20a%20coffee&emoji=&slug=kierantanner9&button_colour=FFDD00&font_colour=000000&font_family=Cookie&outline_colour=000000&coffee_colour=ffffff" alt="Buy me a coffee"></a>

## Disclaimer

This project is not endorsed by or connected to South West Water. Use at your own risk.
