# Changelog

All notable changes to **Fusion CAM Autopilot (`AutoToolpath`)** are documented in this file.

## [1.1.0] - 2026-12-28

### Added
- **Fusion Hub & Cloud Tool Library Access**: Reads Fusion Team Hub libraries (`NsHubLibrariesCache`) and synced Cloud `CAMTools` libraries alongside Active Document, Local, and Sample libraries, instantiating live Fusion `Tool` objects via `Tool.createFromJson`.
- **Tool #9 Reference Enforcement (Default ON)**: Anchors milling speeds and feeds to the shop-proven Tool #9 (`Ø9.48 mm` 4FL Carbide) benchmark across all 10 materials from `cnc-parameters-calculator`, while still running full Rust chip-thinning, spindle load, and cantilever deflection physics.
- **Fixture / Vise Max Z Depth Limit + Viewport Plane Picker**: Supports both numeric depth limits (`From Stock Top` / `From Model Top`) and clicking any horizontal Fusion `ConstructionPlane` or `PlanarFace` directly in the viewport for parametric `bottomHeight_mode = "selection"` clamping.
- **In-Place Setup Updates**: Tags Auto Toolpath operations with Fusion `Operation.attributes` so re-running **Create / Update** replaces previously generated Auto Toolpath operations cleanly without duplicating them or touching manual operations.
- **Tormach 1100MX Flood-Only Coolant Policy**: Ensures `mist` coolant is never emitted on flood-only machines (`flood_only`, `flood_or_dry`, `dry_only` selector).
- **Barlow Typography & Clutter-Free UI**: Redesigned docked HTML panel using Barlow font with collapsible **Machine & Stock** and **Strategies** drawers and per-operation generation status badges.

### Fixed
- Resolved Fusion shared-interpreter `sys.modules` collision by isolating packages under `atp_core/` and `atp_ui/` and purging submodules on Stop/Run for instant hot-reload.
- Fixed `chamfer2d` contour selection using clean `FaceContourSelection` loops instead of disconnected edges.
- Fixed `ChoiceParameterValue` matching via live `getChoices()` inspection and safe expression-first parameter writing with post-commit feed/speed enforcement.
- Filtered out broken/damaged tools and lathe boring bars from milling selection and normalized Fusion `TA` half-taper angles to full included angles.
- Prevented stale Setup mismatches, above-stock Z plane selections, unescaped HTML characters in tool names, and in-place mutation of `PartFeatures`.

## [1.0.0] - 2026-12-28

### Added
- Initial release of the 3-axis automated CAM toolpath planner add-in for Autodesk Fusion connected to the local Rust CNC Parameters Calculator.
