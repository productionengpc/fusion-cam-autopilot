"""AutoToolpath — Fusion 360 Add-In Entry Point.

Adds an 'Auto Toolpath' button to the Fusion Manufacture workspace toolbar
that opens the Auto Toolpath docked panel connected to the
local Rust CNC Parameters Calculator.
"""

from __future__ import annotations

import os
import sys
import traceback

import adsk.core

ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
if ADDIN_DIR not in sys.path:
    sys.path.insert(0, ADDIN_DIR)

CMD_ID = "AutoToolpathOpenPanelCmd"
CMD_NAME = "Auto Toolpath"
CMD_DESC = (
    "Automated CAM toolpath planner using your Fusion tool libraries "
    "and the local Rust Milling Calculator for physics-based feeds and speeds."
)
PANEL_ID = "AutoToolpathCAMPanel"

_handlers = []
_controller = None
_created_panel_ids = []


def _purge_submodules() -> None:
    """Clear our add-in submodules from sys.modules so Stop -> Run reloads fresh code in Fusion."""
    for mod_name in list(sys.modules.keys()):
        if mod_name == "atp_core" or mod_name.startswith("atp_core.") or mod_name == "atp_ui" or mod_name.startswith("atp_ui."):
            sys.modules.pop(mod_name, None)


def _log_error(msg: str) -> None:
    try:
        log_path = os.path.join(ADDIN_DIR, "autotoolpath_error.log")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(msg + "\n" + ("-" * 60) + "\n")
    except Exception:
        pass
    try:
        app = adsk.core.Application.get()
        if app:
            app.log(f"[AutoToolpath] {msg}")
    except Exception:
        pass


class _CommandExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        global _controller
        try:
            from atp_ui.palette_controller import AutoToolpathController

            if _controller is None:
                _controller = AutoToolpathController(ADDIN_DIR)
            _controller.show_palette()
        except Exception:
            err = traceback.format_exc()
            _log_error(err)
            ui = adsk.core.Application.get().userInterface
            ui.messageBox(f"Auto Toolpath failed to open:\n\n{err}", CMD_NAME)


class _CommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args: adsk.core.CommandCreatedEventArgs) -> None:
        try:
            cmd = args.command
            on_exec = _CommandExecuteHandler()
            cmd.execute.add(on_exec)
            _handlers.append(on_exec)
        except Exception:
            _log_error(traceback.format_exc())


def run(context):
    global _controller
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface

        _purge_submodules()

        # Verify internal modules import cleanly under our collision-free namespace
        from atp_ui.palette_controller import AutoToolpathController  # noqa: F401

        res_dir = os.path.join(ADDIN_DIR, "resources", "auto_toolpath")
        if not os.path.isdir(res_dir):
            res_dir = ""

        cmd_defs = ui.commandDefinitions
        existing_def = cmd_defs.itemById(CMD_ID)
        if existing_def:
            existing_def.deleteMe()

        cmd_def = cmd_defs.addButtonDefinition(CMD_ID, CMD_NAME, CMD_DESC, res_dir)
        on_created = _CommandCreatedHandler()
        cmd_def.commandCreated.add(on_created)
        _handlers.append(on_created)

        # Attach to Manufacture workspace (CAMEnvironment) -> Milling tab
        cam_ws = ui.workspaces.itemById("CAMEnvironment")
        if cam_ws:
            target_panel = None
            milling_tab = cam_ws.toolbarTabs.itemById("MillingTab")
            if milling_tab:
                target_panel = milling_tab.toolbarPanels.itemById(PANEL_ID)
                if not target_panel:
                    target_panel = milling_tab.toolbarPanels.add(PANEL_ID, "Auto Toolpath")
                    _created_panel_ids.append(PANEL_ID)

            if not target_panel:
                target_panel = cam_ws.toolbarPanels.itemById("CAMActionPanel")
            if not target_panel and cam_ws.toolbarPanels.count > 0:
                target_panel = cam_ws.toolbarPanels.item(0)

            if target_panel:
                old_ctrl = target_panel.controls.itemById(CMD_ID)
                if old_ctrl:
                    old_ctrl.deleteMe()
                ctrl = target_panel.controls.addCommand(cmd_def)
                ctrl.isPromoted = True
                ctrl.isPromotedByDefault = True

        # If user manually clicked Run while already in Manufacture, open the panel automatically
        is_startup = False
        if isinstance(context, dict):
            is_startup = bool(context.get("IsApplicationStartup", False))

        if not is_startup and app.activeProduct and app.activeProduct.productType == "CAMProductType":
            _controller = AutoToolpathController(ADDIN_DIR)
            _controller.show_palette()

    except Exception:
        err = traceback.format_exc()
        _log_error(err)
        if ui:
            ui.messageBox(f"Auto Toolpath startup failed:\n\n{err}", CMD_NAME)


def stop(context):
    global _controller
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface

        if _controller is not None:
            _controller.dispose()
            _controller = None

        cam_ws = ui.workspaces.itemById("CAMEnvironment")
        if cam_ws:
            for p_idx in range(cam_ws.toolbarPanels.count):
                panel = cam_ws.toolbarPanels.item(p_idx)
                ctrl = panel.controls.itemById(CMD_ID)
                if ctrl:
                    ctrl.deleteMe()

            milling_tab = cam_ws.toolbarTabs.itemById("MillingTab")
            if milling_tab:
                for pid in list(_created_panel_ids):
                    p = milling_tab.toolbarPanels.itemById(pid)
                    if p:
                        p.deleteMe()
            _created_panel_ids.clear()

        cmd_def = ui.commandDefinitions.itemById(CMD_ID)
        if cmd_def:
            cmd_def.deleteMe()

        _handlers.clear()
        _purge_submodules()
    except Exception:
        err = traceback.format_exc()
        _log_error(err)
        if ui:
            ui.messageBox(f"Auto Toolpath stop failed:\n\n{err}", CMD_NAME)
