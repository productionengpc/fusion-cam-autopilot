# Fusion CAM Autopilot (`AutoToolpath`)

An automated 3-axis CAM toolpath planner for **Autodesk Fusion** that analyzes your active Setup, selects matching cutting tools from any Fusion Tool Library (Hub, Active Document, Cloud, Local, or Samples), automatically computes physics-verified feeds and speeds using [cnc-parameters-calculator](https://github.com/productionengpc/cnc-parameters-calculator) (`cnc_parameters_calculator.exe`), and generates sequenced CAM operations directly in Fusion.

## Features

- **Direct Rust Milling Calculator Bridge** (`atp_core/rust_client.py`)
  - Auto-connects to a running instance of `cnc_parameters_calculator.exe` or auto-starts it silently (`--no-browser`) in the background.
  - Queries `/api/materials`, `/api/calculate/advisor`, `/api/calculate/milling`, `/api/calculate/drilling`, and `/api/calculate/helical`.
  - **Tool #9 Reference Lock (ON by default)**: Enforces shop-proven Tool #9 (`Ø9.48 mm` 4FL Carbide) cutting speed (`Vc`) and chipload (`fz`) benchmarks across all 10 materials while preserving full Rust chip-thinning, spindle load, and deflection physics.
  - **Physics Auto-Tuning Loop**: Automatically scales down DOC/WOC when spindle HP load or tool deflection exceeds machine safety thresholds.
- **Hub, Cloud, Local & Document Tool Libraries** (`atp_core/tool_library.py`, `atp_core/tool_matcher.py`)
  - Discovers Fusion Hub Library folders (`NsHubLibrariesCache`), synced Cloud `CAMTools`, Active Document, Local, and Sample libraries.
  - Normalizes Metric & Imperial tools, substrates (Carbide/HSS/Cobalt), coatings (TiN, TiAlN, AlTiN, DLC, NaCo), and excludes broken tools and turning/boring bars from milling selection.
  - Matches Face Mills, Primary & Rest Roughers, Flat/Wall Finishers (respecting minimum internal corner fillet radius), 3D Ball/Bull-Nose Finishers, Spot Drills, Twist Drills (with automatic **Helical Bore** fallback when an exact drill size isn't in your library), and Chamfer Mills.
- **Shop-Floor Ready Controls** (`atp_core/cam_generator.py`, `atp_ui/palette/plan_preview.html`)
  - **Fixture / Vise Z Depth Limit**: Type a max cut depth from Stock/Model Top **or** click **`⌖ Pick Plane / Face`** in Fusion to select a Construction Plane or vise jaw face parametrically (`bottomHeight_mode = "selection"`).
  - **In-Place Updates (No Duplicates)**: Re-running **Create / Update** on the same Setup replaces previously generated Auto Toolpath operations while leaving manual operations untouched.
  - **Tormach 1100MX Flood-Only Coolant**: Enforces Flood-only coolant (never Mist/MQL) by default, with configurable coolant policies.
  - **Clean Barlow UI**: Clutter-free docked Fusion panel with collapsible Machine & Strategy drawers and per-operation generation status badges.

## Installation

Run the PowerShell installer from this folder:

```powershell
# Standard copy install
.\install_to_fusion.ps1

# Or live development junction (edits here immediately apply in Fusion)
.\install_to_fusion.ps1 -UseJunction
```

Then in **Autodesk Fusion**:
1. Switch to the **Manufacture** workspace and create a **Setup** (with your stock & WCS).
2. Press `Shift+S` → **Add-Ins** tab → select **AutoToolpath** → click **Run**.
3. Click **Auto Toolpath** in the Manufacture toolbar (`Milling → Auto Toolpath` panel) to open the docked planner.

## Configuration

Edit [config.json](config.json) to adjust the path to `cnc_parameters_calculator.exe`, default machine presets, coolant policy, Tool #9 reference default, or safety limits (`max_spindle_load_pct`, `max_rough_deflection_um`, `max_finish_deflection_um`).

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
