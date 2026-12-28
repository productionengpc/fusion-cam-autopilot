"""AutoToolpath — Fusion 360 Add-In Entry Point.

Adds an 'Auto Toolpath' button to the Fusion Manufacture workspace toolbar
(Milling -> Actions panel) that opens the CloudNC-style Auto Toolpath docked panel
connected to the local Rust CNC Parameters Calculator.
"""

from __future__ import annotations

import os
import sys
import traceback

import adsk.core

ADDIN_DIR = os.path.dirname(os.path.abspath(__file__))
if ADDIN_DIR not in sys.path:
    sys.path.insert(0, ADDIN_DIR)

from ui.palette_controller import AutoToolpathController

CMD_ID = "AutoToolpathOpenPanelCmd"
CMD_NAME = "Auto Toolpath"
CMD_DESC = (
    "CloudNC-style automated CAM toolpath planner using your Fusion tool libraries "
    "and the local Rust Milling Calculator for physics-based feeds and speeds."
)

_handlers = []
_controller = None


class _CommandExecuteHandler(adsk.core.CommandEventHandler):
    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        global _controller
        try:
            if _controller is None:
                _controller = AutoToolpathController(ADDIN_DIR)
            _controller.show_palette()
        except Exception:
            ui = adsk.core.Application.get().userInterface
            ui.messageBox(f"Auto Toolpath failed to open:\n{traceback.format_exc()}")


class _CommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args: adsk.core.CommandCreatedEventArgs) -> None:
        cmd = args.command
        on_exec = _CommandExecuteHandler()
        cmd.execute.add(on_exec)
        _handlers.append(on_exec)


def run(context):
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface

        cmd_defs = ui.commandDefinitions
        cmd_def = cmd_defs.itemById(CMD_ID)
        if not cmd_def:
            cmd_def = cmd_defs.addButtonDefinition(CMD_ID, CMD_NAME, CMD_DESC)

        on_created = _CommandCreatedHandler()
        cmd_def.commandCreated.add(on_created)
        _handlers.append(on_created)

        # Attach to Manufacture workspace -> Actions panel (fallback to Milling tab)
        cam_ws = ui.workspaces.itemById("CAMEnvironment")
        if cam_ws:
            panel = cam_ws.toolbarPanels.itemById("CAMActionPanel")
            if not panel:
                milling_tab = cam_ws.toolbarTabs.itemById("MillingTab")
                if milling_tab:
                    panel = milling_tab.toolbarPanels.itemById("CAMActionPanel")
                    if not panel and milling_tab.toolbarPanels.count > 0:
                        panel = milling_tab.toolbarPanels.item(0)
            if panel and not panel.controls.itemById(CMD_ID):
                ctrl = panel.controls.addCommand(cmd_def)
                ctrl.isPromoted = True
                ctrl.isPromotedByDefault = True

        # Open palette right away when started manually so the user sees immediate feedback
        global _controller
        _controller = AutoToolpathController(ADDIN_DIR)
        if app.activeProduct and app.activeProduct.productType == "CAMProductType":
            _controller.show_palette()

    except Exception:
        if ui:
            ui.messageBox(f"Auto Toolpath startup failed:\n{traceback.format_exc()}")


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

        cmd_def = ui.commandDefinitions.itemById(CMD_ID)
        if cmd_def:
            cmd_def.deleteMe()

        _handlers.clear()
    except Exception:
        if ui:
            ui.messageBox(f"Auto Toolpath stop failed:\n{traceback.format_exc()}")
