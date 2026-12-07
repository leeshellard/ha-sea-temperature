# Sea Temperature for Home Assistant

Sea temperature, swim comfort, sea state, waves and tides for any coastal location, with a
search-by-name and map picker. Built with the UK in mind, works worldwide. Uses the Open-Meteo
marine model, real readings from nearby NOAA buoys (mostly US waters, no key needed), and optionally
UK coastal buoys and official UK tide predictions.
Includes a ready-made dashboard card with a 7-day temperature graph, so there is nothing extra to install.

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=leeshellard&repository=ha-sea-temperature&category=integration)

## Screenshots

<p align="center">
  <img src="docs/images/card.png" alt="The Sea Temperature dashboard card: temperature, swim comfort, sea state, waves, tides and a 7-day graph" width="460">
  <br><em>The bundled dashboard card, with a 7-day history graph</em>
</p>

<p align="center">
  <img src="docs/images/device.png" alt="A beach device with its sensors: tides, sea state, sea temperature, swim comfort, waves" width="640">
  <br><em>Every beach is a device with its own sensors</em>
</p>

<table>
  <tr>
    <td align="center"><img src="docs/images/search.png" alt="Searching for a beach by name" width="320"><br>Search by name</td>
    <td align="center"><img src="docs/images/map-picker.png" alt="Dropping a pin on the map" width="320"><br>Or pick a point on the map</td>
  </tr>
</table>

## Install (HACS)

Sea Temperature is in the default HACS store:

1. Open **HACS** and search for **Sea Temperature**, or click the button above.
2. Open it, click **Download**, then restart Home Assistant.
3. **Settings → Devices & services → Add integration → Sea Temperature**.

[![Add the integration to your Home Assistant.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=sea_temperature)

<details>
<summary>Can't find it in HACS? Add it as a custom repository</summary>

If your HACS hasn't picked up the latest store listing yet:

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/leeshellard/ha-sea-temperature`, category **Integration**.
2. Search for **Sea Temperature**, click **Download**, then restart Home Assistant.

</details>

## Adding a location

- **Search by name**: type e.g. `Brighton beach`, then choose a result. Beaches are listed first.
- **Pick on the map**: name it, then drop a pin on the shore or in the sea.

Add the integration again for each extra beach. Each one becomes a device with:

| Entity | Enabled by default |
|---|---|
| Sea temperature | yes |
| Sea temperature tomorrow (forecast, with `low` and `high` attributes) | yes |
| Swim comfort (very cold → warm, with a `rough_water` flag) | yes |
| Sea state (Douglas scale, calm → phenomenal) | yes |
| Temperature change over 24 h | yes |
| Tide (rising / falling) | yes |
| Next high tide, next low tide | yes |
| Wave height | yes |
| Wave period | no |
| Wave direction | no |

## Dashboard card

The integration includes a card, so there is nothing extra to install. After updating, hard-refresh
your browser, then add **Sea Temperature** from the dashboard's card picker, or use YAML:

```yaml
type: custom:sea-temperature-card
entity: sensor.praa_sands_sea_temperature   # any sensor from the beach
```

Optional settings: `name` (title), `show_graph` (default `true`), `days` (history length, default `7`)
and `forecast_days` (how much forecast to draw after the history, default `3`, `0` to hide it).

The card shows the current temperature with its 24-hour change, swim comfort (and a rough-water
warning), sea state, waves, tide with the next high and low, where the reading came from, and a
7-day history graph. Touch or hover on the graph to read values, and click or tap any value (the temperature, swim comfort, sea state, waves, tides, or "Last 7 days") to open Home Assistant's history for that sensor. The graph uses Home Assistant's
own recorded history, so a brand-new beach fills in over its first week. The forecast is drawn as
a dashed line after the history.

## Forecast

The **Sea temperature tomorrow** sensor gives the average forecast temperature for tomorrow (your
Home Assistant time zone), with `low` and `high` attributes. For more, call the
`sea_temperature.get_forecast` action on any sensor from the beach. It returns 7 days of hourly
values and a daily low, high and mean:

```yaml
action: sea_temperature.get_forecast
target:
  entity_id: sensor.praa_sands_sea_temperature
response_variable: forecast
```

The forecast comes from the Open-Meteo model. When a nearby buoy is supplying the temperature, the
forecast is shifted by the difference between the buoy and the model (`forecast_offset`), so it
carries on from the measured value instead of jumping to the model's.

## Temperature change over 24 hours

When a buoy supplies the temperature, the 24-hour change is worked out from that buoy's own readings,
which the integration keeps for a day. Until it has a reading from about 24 hours earlier (for
example on the first day, or after switching buoy), it uses the model's change instead. The
`change_source` attribute says which (`buoy` or `model`).

## Tides

Tide sensors work for every location. By default they come from the Open-Meteo model, which is
**approximate**: in spot checks against official predictions the modelled times were roughly
25 to 50 minutes early, so treat them as a guide and use a proper tide table if it matters.

With a buoy API key (below), the integration uses **official predicted tides** from the
Regional Coastal Monitoring Programme when a prediction station is within 15 km. Many stations
publish nothing at the moment, so coverage is patchy. The `source` attribute on each tide sensor
says which you are looking at.

## Measured buoy data

Where a buoy is close to your beach, the integration uses its **measured** sea temperature instead of
the model, falling back to the model when no recent buoy is within range (default 25 km, adjustable
in the options). Wave values come from the buoy too when it reports them. Buoys with no reading in
the last 3 hours are ignored. The `source`, `buoy`, `buoy_distance_km` and `model_temperature`
attributes show what you are looking at.

The sources are tried in this order: UK coastal buoy, then NOAA NDBC buoy, then the model.

### NOAA NDBC buoys (no key needed)

The [National Data Buoy Center](https://www.ndbc.noaa.gov/) runs buoys and coastal stations around
the US coast, the Great Lakes, Hawaii, the Caribbean and some other regions. This is on by default
and needs no setup. Turn it off under **Settings → Devices & services → Sea Temperature → Configure**
if you prefer the model only. Many stations report temperature only; wave values then come from the
model.

### UK coastal buoys (optional, needs a free key)

1. Request a free API key on the [CCO API page](https://coastalmonitoring.org/ccoresources/api/)
   ("Obtaining an API key for your own service"). You give them a domain; keys only work with the
   domain they were issued for.
2. In Home Assistant open **Settings → Devices & services → Sea Temperature → Configure** on your
   beach, then enter the key and the same domain.

Leave the key blank to turn the UK buoys off.

Buoy data is real-time and not quality-controlled. NDBC data is from NOAA. UK buoy data is from the
[Regional Coastal Monitoring Programme](https://coastalmonitoring.org/), made freely available under
the Open Government Licence.

## How accurate is it?

By default data comes from the [Open-Meteo Marine API](https://open-meteo.com/en/docs/marine-weather-api),
which is a **modelled** value on a grid several kilometres wide, not a thermometer in the water.
Offshore it is usually close; right at a shallow beach, bay or estuary it can be off by a few degrees.

Every sensor exposes `distance_to_grid_point_km`, the distance from your chosen point to the grid
point actually used, and an `accuracy_note` if that is large. Points too far inland are rejected.

Open-Meteo's free tier is for non-commercial use. Please follow their terms.

Swim comfort is a guide based on temperature alone and is not safety advice. Always check
local conditions, tides and flags.

## Feedback and issues

Something not working, or a beach that won't add? Please
[open an issue](https://github.com/leeshellard/ha-sea-temperature/issues) and include your Home
Assistant version and any `sea_temperature` lines from **Settings → System → Logs**.

## Roadmap

- Higher-resolution UK coastal model.
