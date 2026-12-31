# Roof Heat Tape Controller Configuration

PG3x / eISY-UI node server for automating roof heat tape using Open-Meteo Snow Water Equivalent (SWE) data and optional local IoX sensor feedback (requires PG3x 3.4.5+ / IoX 6.0.6+ for Dynamic Profiles).

## Custom Configuration Parameters

### Location
- `zipcode` *(recommended)*: Postal/ZIP code for Open-Meteo weather & geocoding lookup (e.g., `96150`).
- `city` *(recommended)*: City and optional state/country to disambiguate postal codes (e.g., `South Lake Tahoe, CA`).
- `latitude` *(optional override)*: Decimal latitude (e.g., `38.9399`). If both `latitude` and `longitude` are set, they override `zipcode`/`city`.
- `longitude` *(optional override)*: Decimal longitude (e.g., `-119.9772`).

### Thermal & Snow-Balance Model
- `temp_unit` (default: `F`): Display unit for `Outdoor Temperature` (`GV1`) — `F` (°F) or `C` (°C). Threshold settings `temp_min_f`, `temp_max_f`, and `natural_melt_factor` remain in °F.
- `cable_watts_per_ft` (default: `6.0`): Heat tape power rating in watts per linear foot.
- `channel_width_ft` (default: `0.5`): Effective drainage channel width in feet.
- `thermal_efficiency` (default: `0.60`): Fraction of cable heat absorbed by snow (`0.50`–`0.70`).
- `swe_trigger_in` (default: `0.05`): Virtual channel SWE threshold (inches) that turns demand ON.
- `temp_min_f` (default: `15.0`): Minimum outdoor temperature (°F) for active melting.
- `temp_max_f` (default: `36.0`): Maximum outdoor temperature (°F) for active melting.
- `drain_buffer_hours` (default: `1.5`): Hours to hold tape ON after `channel_swe_in` reaches `0"` so meltwater drains before refreezing.
- `natural_melt_factor` (default: `0.005`): Passive melt rate (inches SWE per °F-hour above `33 °F`).

### Optional Local IoX Sensors
> **Note:** Using `temp_sensor_node` or `power_sensor_node` requires enabling **Allow Unrestricted ISY Access by Node Server** in the PG3x Configuration tab.

- `temp_sensor_node` *(optional)*: IoX node/driver supplying local outdoor temperature instead of Open-Meteo `temperature_2m` (e.g., `n005_outside.CLITEMP`, `ZW012_1:ST`, `1A 2B 3C 1.CLITEMP`, or bare node address). Falls back to Open-Meteo if unreachable.
- `power_sensor_node` *(optional)*: Power-metering IoX outlet/plug node (e.g., `ZW015_1.CPW` or `n006_outlet.ST`). When set, cable melt and drain-buffer countdown only advance when measured load confirms heating is active, and GFCI/breaker trips raise `Power Status = Fault (No Load)`.
- `cable_length_ft` *(optional)*: Total heat tape length in feet. When set alongside `power_sensor_node`, live `measured_watts / cable_length_ft` is used for melt calculations instead of `cable_watts_per_ft`.
- `power_on_threshold_w` (default: `10.0`): Minimum measured Watts considered active heating.
- `power_report_delay_sec` (default: `30`): Seconds to wait after a `Heat Tape Demand` (`ST`) On/Off transition before re-reading `power_sensor_node` and updating `Measured Power` (`GV6`) and `Power Status` (`GV7`) (set to `0` to disable).

### Parameter Monitoring Log
- `param_log_enabled` (default: `true`): Enables writing structured parameter snapshots on evaluations, configuration changes, and errors.
- `param_log_file` (default: `logs/parameters.jsonl`): Path to the JSON Lines (`.jsonl`) log file (relative to the node server directory unless an absolute path is given). Rotates automatically at 5 MB with up to 3 backup files (`.1`–`.3`) and records `evaluation`, `config`, and `error` events.

### Configuration Persistence Across Reinstalls
- `server.json` intentionally omits `customParams` so PG3x reinstalls in the same slot do not overwrite existing settings with defaults.
- Active configuration parameters are also automatically backed up per slot to `~/.udi-heattape/<slot>_params.json` (override with `HEATTAPE_PARAM_BACKUP_FILE`) and to PG3x `customdata`, and automatically restored if a reinstall in the same slot starts with empty or default-only parameters.

## Polling & IoX Programs
- `shortPoll` (default: `60`): Heartbeat interval (seconds).
- `longPoll` (default: `1800`): Open-Meteo & IoX sensor evaluation interval (seconds).
- **IoX Control:** React to `DON`/`DOF` commands or check `Power Enable` (`GV5`: `Enabled`/`Disabled`) to cut power when there is no snow to melt and re-enable it when snow arrives.
