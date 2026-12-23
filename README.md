# Roof Snow Accumulation & Heat Tape Automation (PG3x)

Universal Devices PG3x / eISY-UI node server for automating roof heat tape using Open-Meteo Snow Water Equivalent (SWE) data and a virtual channel thermal-balance model.

## 1. Snow Accumulation APIs & Melt Physics

To calculate how long heat tape needs to run, **Snow Water Equivalent (SWE)** matters far more than raw snow depth because wet, dense snow requires 3–5× more energy to melt than dry powder.

| API | Cost / Auth | Key Parameters | Best Use Case |
| :--- | :--- | :--- | :--- |
| **Open-Meteo** *(used here)* | Free, no API key | `snowfall`, `snow_depth`, `snowfall_water_equivalent`, `temperature_2m` | Hourly forecast + `past_days` history with 90m elevation downscaling |
| **OpenSNOTEL** | Free, no API key | Ground-truth `snow_depth` and `SWE` from nearest station | Mountain regions where physical SNOTEL pillow sensors beat weather models |
| **NOAA NOHRSC** | Free, no API key | Gridded `Snow Depth` and `Snow Water Equivalent` (ArcGIS REST) | Daily assimilated 1 km snowpack analysis across the US |
| **Meteomatics** | Paid (free trial) | `snow_depth`, `fresh_snow`, `snow_water_equivalent`, `snow_density:kgm3`, `snow_melt:mm` | Built-in snow density and natural melt rate modeling |

### Heat Tape Melt Rate Formula

Heat tape melts a **4- to 8-inch wide drainage channel** ($W_{\text{eff}} \approx 0.5\text{ ft}$) along eaves and gutters. Melting ice requires $334\text{ kJ/kg}$ ($219\text{ Wh}$ per square foot per inch of SWE):

$$\text{Melt Time (hours)} = \frac{\text{SWE}_{\text{inches}} \times W_{\text{eff (ft)}} \times 219}{P_{\text{cable (W/ft)}} \times \eta}$$

- **$P_{\text{cable}}$**: Cable power rating in watts per linear foot (typically **5–8 W/ft** at 32 °F).
- **$W_{\text{eff}}$**: Effective melt channel width in feet (**0.5 ft** baseline).
- **$\eta$ (Thermal Efficiency)**: Fraction of heat absorbed by snow vs. lost to air/wind (**0.50 to 0.70** when covered).

**Rule-of-Thumb (6 W/ft tape, 6" channel, 60% efficiency):**
- Effective melting power: 3.6 W/ft
- Clearance speed: **~30 hours per 1 inch of SWE** (~3 hrs/in of light 10:1 powder; ~6–9 hrs/in of heavy 3:1–4:1 wet snow).

### Virtual Snow-Balance Automation Logic

1. **Accumulate:** Add incoming hourly `snowfall_water_equivalent` (in inches) to `channel_swe_in`.
2. **Turn ON:** When `channel_swe_in >= 0.05"` **AND** outdoor temperature is in the active icing window (**15 °F to 36 °F**).
3. **Subtract Melt:** While ON, subtract hourly cable melt plus natural melt above 33 °F (≈ 0.005" SWE per degree-hour).
4. **Drain Buffer:** Keep tape ON for **1.5 hours** after `channel_swe_in` hits `0"` so meltwater clears gutters and downspouts before refreezing.

## 2. Repository Layout

```text
udi-heattape/
├── .github/workflows/ci.yml        # Validates Python tests, server.json, and dynamic profile on push
├── .vscode/                        # Test Explorer, debug config, and validation tasks
├── tests/                          # Offline snow-balance, IoX sensor, and dynamic profile tests
├── .gitignore
├── LICENSE                         # MIT License
├── dynamic_profile.py              # PG3x Dynamic JSON Profile builder and validator
├── heat-tape.py                    # PG3x Polyglot v3x node server entry point
├── install.sh                      # PG3x dependency installer
├── iox_sensor.py                   # Pure-Python IoX node spec & status XML temperature parser
├── param_logger.py                 # Pure-Python JSON Lines parameter monitor & rotating logger
├── param_store.py                  # Pure-Python per-slot customParams backup & restore helper
├── requirements.txt                # udi_interface>=3.4.5
├── server.json                     # PG3x plugin manifest
└── snow_balance.py                 # Pure-Python Open-Meteo & thermal balance engine
```

## 3. Local Testing

Run the offline unit tests and validate `server.json` and the dynamic JSON profile:

```bash
python3 -m unittest discover -v -s tests
python3 -c "import json; from dynamic_profile import build_dynamic_profile, validate_dynamic_profile; json.load(open('server.json')); p = build_dynamic_profile(); validate_dynamic_profile(p); json.dumps(p); print('Valid dynamic profile!')"
```

## 4. Deployment & IoX Automation Setup

1. **Push to GitHub with executable permissions:**
   ```bash
   git add .
   git update-index --chmod=+x install.sh heat-tape.py
   git commit -m "Initial PG3x Roof Heat Tape node server"
   git push -u origin main
   ```
2. **Install in eISY-UI / PG3x (requires PG3x 3.4.5+ / IoX 6.0.6+ for Dynamic Profiles):**
   - Go to **eISY-UI → Plugins (PG3x) → Plugins Store → Add Custom Plugin** and paste `https://github.com/Panda88CO/udi-heattape`.
   - In **Configuration**, enter your `zipcode` and `city` (for example `96150` and `South Lake Tahoe, CA`) along with `cable_watts_per_ft` and optional `temp_unit` (`F` or `C`, default `F` for `Outdoor Temperature` display; internal thresholds `temp_min_f`/`temp_max_f` remain in °F), then restart the node server.
     - Coordinates are resolved automatically via Open-Meteo's free Geocoding API (`https://geocoding-api.open-meteo.com/v1/search`) and cached in plugin state so lookups only run when `zipcode` or `city` changes.
     - You can also set `latitude` and `longitude` explicitly as an override if you need exact rooftop coordinates (if both are provided, they take precedence over `zipcode`/`city`).
   - *(Optional)* To use an outdoor temperature sensor node already in IoX instead of Open-Meteo's `temperature_2m`, set `temp_sensor_node` in **Configuration** and check **Allow Unrestricted ISY Access by Node Server**:
     - Supported formats: `n005_outside.CLITEMP`, `ZW012_1:ST`, `1A 2B 3C 1.CLITEMP`, `${sys.node.n005_outside.CLITEMP}`, or just the node address (auto-selects `CLITEMP`, then numeric `ST`).
     - Temperature units (`°F`, `°C`, `K`, and Insteon UOM `101`) are converted to `°F` automatically. If the IoX node is unreachable or unauthorized, the controller logs a warning and falls back to Open-Meteo `temperature_2m`.
   - *(Optional)* To feed live heat tape power consumption (Watts / kW) from a power-metering IoX outlet/plug node, set `power_sensor_node` (e.g., `ZW015_1.CPW` or `n006_outlet.ST`) and enable **Allow Unrestricted ISY Access by Node Server**:
     - `power_on_threshold_w` (default `10.0` W) determines whether the tape is actively drawing power. When monitored, cable melt is only subtracted when measured power confirms heating is active, preventing phantom melting if a GFCI trips (`Power Status` = `Fault (No Load)`).
     - `cable_length_ft` *(optional)*: when set alongside `power_sensor_node`, live `measured_watts / cable_length_ft` is used for the melt rate instead of the static `cable_watts_per_ft`.
     - Exposed power drivers: `Power Enable` (`GV5`: `Disabled`/`Enabled`), `Measured Power` (`GV6`: W), and `Power Status` (`GV7`: `Not Monitored`, `Off`, `Heating`, `Fault (No Load)`, `Active (No Demand)`).
    - *(Optional)* **Parameter Monitoring Log:** Enabled by default (`param_log_enabled=true`), writing structured JSON Lines snapshots to `logs/parameters.jsonl` (configurable via `param_log_file`) with automatic size rotation (5 MB × 3 backups) for tracking temperatures, SWE, melt rates, power status, driver outputs, config changes, and fetch errors.
    - **Configuration Persistence Across Reinstalls:** Active configuration parameters are automatically backed up per PG3x slot (to `~/.udi-heattape/<slot>_params.json` and PG3x `customdata`) and restored if a reinstall in the same slot resets `customParams` to empty/default values. `server.json` omits `customParams` so updates/reinstalls do not overwrite saved user settings.
3. **Create IoX Programs:**
   - **Using `DON` / `DOF` triggers:**
     - **Program 1 (ON):** If `'Roof Heat Tape Controller' is switched On` → `Set 'Roof Heat Tape Outlet' On`
     - **Program 2 (OFF):** If `'Roof Heat Tape Controller' is switched Off` → `Set 'Roof Heat Tape Outlet' Off`
   - **Or using `Power Enable` (`GV5`) directly:**
     - **Enable Power:** If `'Roof Heat Tape Controller' Power Enable is Enabled` → `Set 'Roof Heat Tape Outlet' On`
     - **Cut Power (no snow to melt):** If `'Roof Heat Tape Controller' Power Enable is Disabled` → `Set 'Roof Heat Tape Outlet' Off`
