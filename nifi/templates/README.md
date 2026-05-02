# OpenWeather coordinate source

`openweather-coordinates.json` is a local NiFi coordinate source for OpenWeather ingestion. The local Docker Compose NiFi service mounts this directory to `/opt/nifi/nifi-current/templates`.

The JSON file is an array so NiFi can split records with `SplitJson` using `$[*]`.

## Region IDs

`region_id` values use the stable pre-merger Vietnamese province GSO codes from the existing GeoJSON `ma_tinh` mapping and the weather-service OpenWeather-to-GSO convention. Names are kept exactly as the user-provided coordinate keys.

## NiFi usage

Use `GetFile` or `FetchFile` to read `/opt/nifi/nifi-current/templates/openweather-coordinates.json`. For a simple local test flow, `GenerateFlowFile` can also paste the file content directly.

Recommended extraction after `SplitJson` with `$[*]`:

- `lat`: `$.lat`
- `lon`: `$.lon`
- `region_id`: `$.region_id`
- `provider`: `$.provider`
- `name`: `$.name`
