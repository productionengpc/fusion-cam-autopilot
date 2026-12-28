"""Fusion 360 HTML Palette controller bridging the Auto Toolpath UI and CAM engine."""

from __future__ import annotations

import json
import os
import traceback
from typing import Any, Dict, List, Optional

import adsk.cam
import adsk.core

from atp_core.cam_generator import generate_fusion_operations
from atp_core.geometry_analyzer import (
    analyze_fusion_setup,
    detect_document_unit_system,
    measure_plane_or_face_in_setup,
)
from atp_core.models import MachineProfile, MachiningPlan, PlanningOptions
from atp_core.planner import build_machining_plan
from atp_core.rust_client import DEFAULT_RUST_EXE, RustCalculatorClient
from atp_core.tool_library import list_fusion_tool_libraries, load_tools_from_fusion_library


PALETTE_ID = "AutoToolpathPlannerPalette"
CUSTOM_EVENT_ID = "AutoToolpathActionEvent"


class AutoToolpathController:
    """Manages the docked HTML Palette, Rust Calculator lifecycle, and CAM execution."""

    def __init__(self, addin_dir: str) -> None:
        self.addin_dir = addin_dir
        self.app = adsk.core.Application.get()
        self.ui = self.app.userInterface
        self.config = self._load_config()
        rust_cfg = self.config.get("rust_calculator", {})
        self.rust_client = RustCalculatorClient(
            exe_path=rust_cfg.get("exe_path", DEFAULT_RUST_EXE),
            host=rust_cfg.get("host", "127.0.0.1"),
            preferred_ports=rust_cfg.get("preferred_ports", [18080, 8080, 18081]),
            auto_start=bool(rust_cfg.get("auto_start", True)),
            timeout_sec=float(rust_cfg.get("timeout_sec", 4.0)),
        )
        self.palette: Optional[adsk.core.Palette] = None
        self._handlers: List[Any] = []
        self._last_plan: Optional[MachiningPlan] = None
        self._fixture_plane_entity: Any = None
        self._fixture_plane_label: str = ""
        self._custom_event: Optional[adsk.core.CustomEvent] = None

        self._register_custom_event()

    def _load_config(self) -> Dict[str, Any]:
        cfg_path = os.path.join(self.addin_dir, "config.json")
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _register_custom_event(self) -> None:
        try:
            self.app.unregisterCustomEvent(CUSTOM_EVENT_ID)
        except Exception:
            pass
        self._custom_event = self.app.registerCustomEvent(CUSTOM_EVENT_ID)
        handler = _CustomActionHandler(self)
        self._custom_event.add(handler)
        self._handlers.append(handler)

    def show_palette(self) -> None:
        palettes = self.ui.palettes
        # Clean up any legacy palette ID from older versions
        try:
            legacy = palettes.itemById("AutoToolpathCloudNCPalette")
            if legacy is not None:
                legacy.deleteMe()
        except Exception:
            pass

        existing = palettes.itemById(PALETTE_ID)
        if existing is not None:
            if self.palette is not None and existing == self.palette:
                self.palette.isVisible = True
                self.push_init_state()
                return
            # Palette survived from a previous session without our active handler -> recreate cleanly
            try:
                existing.deleteMe()
            except Exception:
                pass

        html_path = os.path.join(self.addin_dir, "atp_ui", "palette", "plan_preview.html")
        html_url = "file:///" + html_path.replace("\\", "/")

        self.palette = palettes.add(
            PALETTE_ID,
            "Auto Toolpath",
            html_url,
            True,   # isVisible
            True,   # showCloseButton
            True,   # isResizable
            460,    # width
            760,    # height
            True,   # useNewWebBrowser
        )
        try:
            self.palette.dockingState = adsk.core.PaletteDockingStates.PaletteDockStateRight
        except Exception:
            pass

        html_handler = _PaletteHTMLHandler(self)
        self.palette.incomingFromHTML.add(html_handler)
        self._handlers.append(html_handler)

    def _get_cam(self) -> Optional[adsk.cam.CAM]:
        try:
            doc = self.app.activeDocument
            if not doc:
                return None
            return adsk.cam.CAM.cast(doc.products.itemByProductType("CAMProductType"))
        except Exception:
            return None

    def _find_setup_by_name(self, cam: adsk.cam.CAM, name: str) -> Optional[adsk.cam.Setup]:
        for i in range(cam.setups.count):
            s = cam.setups.item(i)
            if s.name == name:
                return s
        return cam.setups.item(0) if cam.setups.count > 0 else None

    def send_to_html(self, action: str, payload: Dict[str, Any]) -> None:
        if self.palette:
            try:
                self.palette.sendInfoToHTML(action, json.dumps(payload))
            except Exception:
                pass

    def push_init_state(self) -> None:
        rust_ok, rust_msg = self.rust_client.ensure_connected()
        materials = self.rust_client.get_materials()

        cam = self._get_cam()
        setups = []
        active_setup = ""
        if cam is not None:
            for i in range(cam.setups.count):
                s = cam.setups.item(i)
                setups.append({"name": s.name})
            if setups:
                active_setup = setups[0]["name"]

        libraries = list_fusion_tool_libraries(cam)
        defaults = self.config.get("defaults", {})
        default_lib = libraries[0]["url"] if libraries else ""

        self.send_to_html(
            "init",
            {
                "rust_ok": rust_ok,
                "rust_message": rust_msg,
                "materials": materials,
                "setups": setups,
                "active_setup": active_setup,
                "libraries": libraries,
                "default_library": default_lib,
                "default_material": defaults.get("material", "alu"),
                "default_preset": defaults.get("machine_preset", "tormach_3hp"),
                "defaults": defaults,
                "machine_presets": self.config.get("machine_presets", {}),
                "unit_system": detect_document_unit_system(self.app),
            },
        )

    def handle_action(self, action: str, payload: Dict[str, Any]) -> None:
        try:
            if action in ("ready", "refresh"):
                self.push_init_state()
                return

            if action == "analyze":
                self._do_analyze(payload)
                return

            if action == "generate":
                self._do_generate(payload)
                return

            if action == "pick_z_plane":
                self._do_pick_z_plane(payload)
                return

            if action == "clear_z_plane":
                self._fixture_plane_entity = None
                self._fixture_plane_label = ""
                return
        except Exception as exc:
            tb = traceback.format_exc()
            self.app.log(f"[AutoToolpath Error] {tb}")
            self.send_to_html("error", {"message": f"{exc}"})

    def _do_analyze(self, payload: Dict[str, Any]) -> None:
        cam = self._get_cam()
        if cam is None or cam.setups.count == 0:
            self.send_to_html("error", {"message": "No CAM Setup found. Switch to Manufacture and create a Setup first."})
            return

        setup = self._find_setup_by_name(cam, str(payload.get("setup_name", "")))
        if setup is None:
            self.send_to_html("error", {"message": "Selected CAM Setup could not be found."})
            return

        lib_url = str(payload.get("library_url", ""))
        tools, lib_msg = load_tools_from_fusion_library(lib_url, cam)
        if not tools:
            self.send_to_html("error", {"message": lib_msg or "No tools loaded from the selected library."})
            return

        features = analyze_fusion_setup(self.app, setup)
        defaults = self.config.get("defaults", {})
        machine = MachineProfile(
            max_rpm=float(payload.get("max_rpm", 10000.0)),
            spindle_hp=float(payload.get("spindle_hp", 3.0)),
            max_feed_xy_mmpm=float(payload.get("max_feed_xy_mmpm", 7620.0)),
            max_spindle_load_pct=float(defaults.get("max_spindle_load_pct", 85.0)),
            max_rough_deflection_um=float(defaults.get("max_rough_deflection_um", 18.0)),
            max_finish_deflection_um=float(defaults.get("max_finish_deflection_um", 8.0)),
            coolant_mode=str(payload.get("coolant_mode", defaults.get("coolant_mode", "flood_only"))),
        )
        raw_depth_limit = payload.get("max_cut_depth_mm")
        max_cut_depth_mm = None
        if raw_depth_limit not in (None, "", 0, "0"):
            try:
                val = float(raw_depth_limit)
                if val > 0.05:
                    max_cut_depth_mm = val
            except (TypeError, ValueError):
                max_cut_depth_mm = None

        use_plane_entity = bool(payload.get("use_picked_plane", False)) and (self._fixture_plane_entity is not None)
        if not use_plane_entity:
            plane_ent = None
            plane_lbl = ""
        else:
            plane_ent = self._fixture_plane_entity
            plane_lbl = self._fixture_plane_label

        options = PlanningOptions(
            material=str(payload.get("material", "alu")),
            enforce_tool9_ref=bool(payload.get("enforce_tool9_ref", defaults.get("enforce_tool9_ref", True))),
            aggressiveness_pct=float(payload.get("aggressiveness_pct", 55.0)),
            radial_stock_to_leave_mm=float(payload.get("radial_stock_to_leave_mm", 0.25)),
            axial_stock_to_leave_mm=float(payload.get("axial_stock_to_leave_mm", 0.15)),
            max_cut_depth_mm=max_cut_depth_mm,
            depth_limit_ref=str(payload.get("depth_limit_ref", "stock_top")),
            fixture_bottom_entity=plane_ent,
            fixture_bottom_label=plane_lbl,
            enable_face=bool(payload.get("enable_face", True)),
            enable_rough=bool(payload.get("enable_rough", True)),
            enable_rest_rough=bool(payload.get("enable_rest_rough", True)),
            enable_flat_finish=bool(payload.get("enable_flat_finish", True)),
            enable_wall_finish=bool(payload.get("enable_wall_finish", True)),
            enable_3d_finish=bool(payload.get("enable_3d_finish", True)),
            enable_holes=bool(payload.get("enable_holes", True)),
            enable_spot_drill=bool(payload.get("enable_spot_drill", True)),
            enable_chamfer=bool(payload.get("enable_chamfer", True)),
            create_in_folder=bool(defaults.get("create_in_folder", True)),
            auto_generate_toolpaths=bool(payload.get("auto_generate_toolpaths", True)),
            machine=machine,
        )

        plan = build_machining_plan(features, tools, options, self.rust_client)
        self._last_plan = plan
        self.send_to_html(
            "plan_result",
            {
                "tool_count": len(tools),
                "library_message": lib_msg,
                "plan": plan.to_public_dict(),
            },
        )

    def _do_pick_z_plane(self, payload: Dict[str, Any]) -> None:
        cam = self._get_cam()
        if cam is None or cam.setups.count == 0:
            self.send_to_html("error", {"message": "Create or select a CAM Setup before picking a Z-limit plane."})
            return

        setup = self._find_setup_by_name(cam, str(payload.get("setup_name", "")))
        if setup is None:
            self.send_to_html("error", {"message": "Selected CAM Setup could not be found."})
            return

        try:
            sel = self.ui.selectEntity(
                "Select a Construction Plane or horizontal Planar Face as the Fixture Z Floor (Esc to cancel)",
                "ConstructionPlanes,PlanarFaces",
            )
        except Exception:
            self.send_to_html("z_plane_cancelled", {})
            return

        if sel is None or sel.entity is None:
            self.send_to_html("z_plane_cancelled", {})
            return

        ok, msg, info = measure_plane_or_face_in_setup(self.app, setup, sel.entity)
        if not ok:
            self.send_to_html("error", {"message": msg})
            return

        self._fixture_plane_entity = sel.entity
        self._fixture_plane_label = info.get("label", msg)
        self.send_to_html("z_plane_picked", info)

    def _do_generate(self, payload: Dict[str, Any]) -> None:
        if self._last_plan is None:
            self.send_to_html("error", {"message": "Run Analyze Part first before generating operations."})
            return

        cam = self._get_cam()
        if cam is None:
            self.send_to_html("error", {"message": "Active document is not in Manufacture/CAM mode."})
            return

        requested_setup = str(payload.get("setup_name", self._last_plan.setup_name))
        if requested_setup and requested_setup != self._last_plan.setup_name:
            self.send_to_html(
                "error",
                {
                    "message": (
                        f"Selected setup changed to '{requested_setup}' (plan was for '{self._last_plan.setup_name}'). "
                        "Click Analyze & Plan first."
                    )
                },
            )
            return

        setup = self._find_setup_by_name(cam, requested_setup)
        if setup is None:
            self.send_to_html("error", {"message": "Target CAM Setup no longer exists."})
            return

        defaults = self.config.get("defaults", {})
        report = generate_fusion_operations(
            cam=cam,
            setup=setup,
            plan=self._last_plan,
            selected_op_ids=payload.get("selected_op_ids"),
            create_in_folder=bool(defaults.get("create_in_folder", True)),
            auto_generate_toolpaths=bool(payload.get("auto_generate_toolpaths", True)),
        )
        self.send_to_html("generate_result", report)

    def dispose(self) -> None:
        self.rust_client.shutdown()
        try:
            for pid in (PALETTE_ID, "AutoToolpathCloudNCPalette"):
                pal = self.ui.palettes.itemById(pid)
                if pal:
                    pal.deleteMe()
        except Exception:
            pass
        try:
            self.app.unregisterCustomEvent(CUSTOM_EVENT_ID)
        except Exception:
            pass
        self._handlers.clear()


class _PaletteHTMLHandler(adsk.core.HTMLEventHandler):
    def __init__(self, controller: AutoToolpathController) -> None:
        super().__init__()
        self.controller = controller

    def notify(self, args: adsk.core.HTMLEventArgs) -> None:
        try:
            event_payload = json.dumps({"action": args.action, "data": args.data})
            self.controller.app.fireCustomEvent(CUSTOM_EVENT_ID, event_payload)
        except Exception:
            try:
                data = json.loads(args.data) if args.data else {}
                self.controller.handle_action(args.action, data)
            except Exception:
                pass


class _CustomActionHandler(adsk.core.CustomEventHandler):
    def __init__(self, controller: AutoToolpathController) -> None:
        super().__init__()
        self.controller = controller

    def notify(self, args: adsk.core.CustomEventArgs) -> None:
        try:
            envelope = json.loads(args.additionalInfo or "{}")
            action = envelope.get("action", "")
            raw_data = envelope.get("data", "{}")
            payload = json.loads(raw_data) if isinstance(raw_data, str) and raw_data else (raw_data or {})
            self.controller.handle_action(action, payload)
        except Exception as exc:
            tb = traceback.format_exc()
            try:
                log_path = os.path.join(self.controller.addin_dir, "autotoolpath_error.log")
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(tb + "\n")
            except Exception:
                pass
            self.controller.send_to_html("error", {"message": f"Action error: {exc}"})
