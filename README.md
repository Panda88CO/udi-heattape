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
├── .github/workflows/ci.yml        # Validates Python tests, JSON, and profile XML on push
├── .vscode/                        # Test Explorer, debug config, and validation tasks
├── profile/
│   ├── editor/editors.xml
│   ├── nls/en_us.txt
│   └── nodedef/nodedefs.xml
├── tests/test_snow_balance.py      # Offline storm, deep-freeze, drain-buffer, and midnight-UTC tests
├── .gitignore
├── heat-tape.py                    # PG3x Polyglot v3x node server entry point
├── install.sh                      # PG3x dependency installer
├── requirements.txt                # udi_interface>=3.2.0
├── server.json                     # PG3x plugin manifest
└── snow_balance.py                 # Pure-Python Open-Meteo & thermal balance engine
```

## 3. Local Testing

Run the offline unit tests and validate `server.json` and IoX profile XMLs:

```bash
python3 -m unittest discover -v -s tests
python3 -c "import json, glob, xml.etree.ElementTree as ET; json.load(open('server.json')); [ET.parse(f) for f in glob.glob('profile/**/*.xml', recursive=True)]; print('All JSON and XML files valid!')"
```

## 4. Deployment & IoX Automation Setup

1. **Push to GitHub with executable permissions:**
   ```bash
   git add .
   git update-index --chmod=+x install.sh heat-tape.py
   git commit -m "Initial PG3x Roof Heat Tape node server"
   git push -u origin main
   ```
2. **Install in eISY-UI / PG3x:**
   - Go to **eISY-UI → Plugins (PG3x) → Plugins Store → Add Custom Plugin** and paste `https://github.com/Panda88CO/udi-heattape`.
   - Enter your `latitude`, `longitude`, and `cable_watts_per_ft` in **Configuration**, then restart the node server.
3. **Create IoX Programs:**
   - **Program 1 (ON):** If `'Roof Heat Tape Controller' is switched On` → `Set 'Roof Heat Tape Outlet' On`
   - **Program 2 (OFF):** If `'Roof Heat Tape Controller' is switched Off` → `Set 'Roof Heat Tape Outlet' Off`
