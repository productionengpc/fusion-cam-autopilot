# Fusion CAM Autopilot (`AutoToolpath`)

A CloudNC-style automated 3-axis CAM toolpath planner for **Autodesk Fusion** that analyzes your active Setup, selects matching cutting tools from any Fusion Tool Library (Active Document, Local, Cloud, or Samples), automatically computes physics-verified feeds and speeds using [cnc-parameters-calculator](https://github.com/productionengpc/cnc-parameters-calculator) (`cnc_parameters_calculator.exe`), and generates sequenced CAM operations directly in Fusion.

## Features

- **Direct Rust Milling Calculator Bridge** (`atp_core/rust_client.py`)
  - Auto-connects to a running instance of `cnc_parameters_calculator.exe` or auto-starts it silently (`--no-browser`) in the background.
  - Queries `/api/materials`, `/api/calculate/advisor`, `/api/calculate/milling`, `/api/calculate/drilling`, and `/api/calculate/helical`.
  - **Physics Auto-Tuning Loop**: Automatically scales down DOC/WOC when spindle HP load or tool deflection exceeds machine safety thresholds.
- **Fusion Tool Library Support** (`atp_core/tool_library.py` & `atp_core/tool_matcher.py`)
  - Browse Active Document, Local, Cloud, and Sample tool libraries right in the panel.
  - Normalizes Metric & Imperial tools, substrates (Carbide/HSS/Cobalt), and coatings (TiN, TiAlN, AlTiN, DLC, NaCo).
  - Intelligently matches Face Mills, Primary & Rest Roughers, Flat/Wall Finishers (respecting minimum internal corner radius), 3D Ball/Bull-Nose Finishers, Spot Drills, Twist Drills (with automatic **Helical Bore** fallback when an exact drill size isn't in your library!), and Chamfer Mills.
- **3-Axis B-Rep Geometry Analyzer** (`atp_core/geometry_analyzer.py`)
  - Reads Setup WCS orientation, stock top allowance, machining depth, horizontal pocket floors, concave internal fillet radii, vertical hole groups (native Fusion `RecognizedHoleGroup` + B-Rep fallback), sloped/3D surfaces, and chamfers.
  - Auto-detects Fusion document units (Metric mm / Imperial in).
- **Docked CloudNC-Style UI** (`atp_ui/palette/plan_preview.html`)
  - Preview every planned operation, tool assignment, RPM, Feed, DOC/WOC, Spindle Load %, Deflection, and Rust Calculator warnings before creating operations in Fusion.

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
3. Click **Auto Toolpath** in the Manufacture toolbar (`Actions` panel) to open the docked CAM Assistant.

## Configuration

Edit `config.json` to change the path to `cnc_parameters_calculator.exe`, default machine presets, or safety limits (`max_spindle_load_pct`, `max_rough_deflection_um`, `max_finish_deflection_um`).

## Running Tests

```powershell
python -m unittest discover -s tests -v
```
