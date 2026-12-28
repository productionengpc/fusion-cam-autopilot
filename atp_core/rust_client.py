"""Client & lifecycle manager for the local Rust CNC Parameters Calculator HTTP API.

Connects to `cnc_parameters_calculator.exe` (defaulting to
`D:\\Ajay Oli\\mILLING cALCULATOR\\speeds_and_feeds_rust\\cnc_parameters_calculator.exe`),
auto-starts it headless (`--no-browser --port <port>`) if needed, and wraps
`/api/materials`, `/api/calculate/advisor`, `/api/calculate/milling`,
`/api/calculate/drilling`, `/api/calculate/tapping`, and `/api/calculate/helical`.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .models import CuttingParams, MachineProfile, ToolSpec


DEFAULT_RUST_EXE = (
    r"D:\Ajay Oli\mILLING cALCULATOR\speeds_and_feeds_rust\cnc_parameters_calculator.exe"
)

# Shop-proven Tool #9 Reference Table (Solid Carbide 4-Flute End Mill, D = 9.48 mm)
# Mirrored directly from speeds_and_feeds_rust/static/app.js MATERIAL_OPERATIONS
TOOL9_REF_DIAMETER_MM = 9.48

TOOL9_MATERIAL_OPS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "alu": {
        "facing":     {"vc_m_min": 388.0,  "fz": 0.0400, "woc_pct": 0.70, "doc_ratio": 0.25, "ref_tag": "Facing Ref"},
        "cutting":    {"vc_m_min": 89.35,  "fz": 0.0700, "woc_pct": 0.50, "doc_ratio": 0.75, "ref_tag": "Tool #9 Ref"},
        "contouring": {"vc_m_min": 65.52,  "fz": 0.0600, "woc_pct": 0.25, "doc_ratio": 1.00, "ref_tag": "Tool #9 Ref"},
        "slotting":   {"vc_m_min": 58.08,  "fz": 0.0385, "woc_pct": 1.00, "doc_ratio": 0.50, "ref_tag": "Tool #9 Ref"},
        "boring":     {"vc_m_min": 119.13, "fz": 0.0250, "woc_pct": 0.10, "doc_ratio": 1.00, "ref_tag": "Tool #9 Ref"},
    },
    "mildSteel": {
        "facing":     {"vc_m_min": 388.0,  "fz": 0.0267, "woc_pct": 0.70, "doc_ratio": 0.20, "ref_tag": "Facing Ref"},
        "cutting":    {"vc_m_min": 55.00,  "fz": 0.0350, "woc_pct": 0.50, "doc_ratio": 0.75, "ref_tag": "Tool #9 Ref"},
        "contouring": {"vc_m_min": 38.72,  "fz": 0.0692, "woc_pct": 0.25, "doc_ratio": 1.00, "ref_tag": "Tool #9 Ref"},
        "slotting":   {"vc_m_min": 68.50,  "fz": 0.0217, "woc_pct": 1.00, "doc_ratio": 0.50, "ref_tag": "Tool #9 Ref"},
        "boring":     {"vc_m_min": 119.13, "fz": 0.0200, "woc_pct": 0.10, "doc_ratio": 1.00, "ref_tag": "Tool #9 Ref"},
    },
    "toolSteel": {
        "facing":     {"vc_m_min": 150.0,  "fz": 0.0250, "woc_pct": 0.65, "doc_ratio": 0.20, "ref_tag": "Tool #9 Scaled"},
        "cutting":    {"vc_m_min": 38.50,  "fz": 0.0250, "woc_pct": 0.50, "doc_ratio": 0.60, "ref_tag": "Tool #9 Scaled"},
        "contouring": {"vc_m_min": 27.10,  "fz": 0.0480, "woc_pct": 0.25, "doc_ratio": 0.80, "ref_tag": "Tool #9 Scaled"},
        "slotting":   {"vc_m_min": 47.95,  "fz": 0.0160, "woc_pct": 1.00, "doc_ratio": 0.40, "ref_tag": "Tool #9 Scaled"},
        "boring":     {"vc_m_min": 83.39,  "fz": 0.0150, "woc_pct": 0.10, "doc_ratio": 0.80, "ref_tag": "Tool #9 Scaled"},
    },
    "stainless": {
        "facing":     {"vc_m_min": 110.0,  "fz": 0.0220, "woc_pct": 0.65, "doc_ratio": 0.20, "ref_tag": "Tool #9 Scaled"},
        "cutting":    {"vc_m_min": 30.25,  "fz": 0.0220, "woc_pct": 0.50, "doc_ratio": 0.50, "ref_tag": "Tool #9 Scaled"},
        "contouring": {"vc_m_min": 21.30,  "fz": 0.0380, "woc_pct": 0.25, "doc_ratio": 0.75, "ref_tag": "Tool #9 Scaled"},
        "slotting":   {"vc_m_min": 37.68,  "fz": 0.0140, "woc_pct": 1.00, "doc_ratio": 0.35, "ref_tag": "Tool #9 Scaled"},
        "boring":     {"vc_m_min": 65.52,  "fz": 0.0120, "woc_pct": 0.10, "doc_ratio": 0.75, "ref_tag": "Tool #9 Scaled"},
    },
    "brass": {
        "facing":     {"vc_m_min": 260.0,  "fz": 0.0600, "woc_pct": 0.70, "doc_ratio": 0.30, "ref_tag": "Tool #9 Scaled"},
        "cutting":    {"vc_m_min": 111.69, "fz": 0.0750, "woc_pct": 0.50, "doc_ratio": 0.75, "ref_tag": "Tool #9 Scaled"},
        "contouring": {"vc_m_min": 77.44,  "fz": 0.0700, "woc_pct": 0.25, "doc_ratio": 1.00, "ref_tag": "Tool #9 Scaled"},
        "slotting":   {"vc_m_min": 116.45, "fz": 0.0450, "woc_pct": 1.00, "doc_ratio": 0.50, "ref_tag": "Tool #9 Scaled"},
        "boring":     {"vc_m_min": 166.78, "fz": 0.0350, "woc_pct": 0.10, "doc_ratio": 1.00, "ref_tag": "Tool #9 Scaled"},
    },
    "delrin": {
        "facing":     {"vc_m_min": 350.0,  "fz": 0.1000, "woc_pct": 0.70, "doc_ratio": 0.50, "ref_tag": "Tool #9 Scaled"},
        "cutting":    {"vc_m_min": 196.57, "fz": 0.1200, "woc_pct": 0.50, "doc_ratio": 1.00, "ref_tag": "Tool #9 Scaled"},
        "contouring": {"vc_m_min": 163.80, "fz": 0.1000, "woc_pct": 0.25, "doc_ratio": 1.25, "ref_tag": "Tool #9 Scaled"},
        "slotting":   {"vc_m_min": 145.20, "fz": 0.0800, "woc_pct": 1.00, "doc_ratio": 0.75, "ref_tag": "Tool #9 Scaled"},
        "boring":     {"vc_m_min": 238.26, "fz": 0.0600, "woc_pct": 0.10, "doc_ratio": 1.25, "ref_tag": "Tool #9 Scaled"},
    },
    "titanium": {
        "facing":     {"vc_m_min": 65.0,   "fz": 0.0200, "woc_pct": 0.65, "doc_ratio": 0.20, "ref_tag": "Tool #9 Scaled"},
        "cutting":    {"vc_m_min": 22.00,  "fz": 0.0180, "woc_pct": 0.50, "doc_ratio": 0.50, "ref_tag": "Tool #9 Scaled"},
        "contouring": {"vc_m_min": 15.49,  "fz": 0.0300, "woc_pct": 0.25, "doc_ratio": 0.75, "ref_tag": "Tool #9 Scaled"},
        "slotting":   {"vc_m_min": 27.40,  "fz": 0.0120, "woc_pct": 1.00, "doc_ratio": 0.30, "ref_tag": "Tool #9 Scaled"},
        "boring":     {"vc_m_min": 47.65,  "fz": 0.0100, "woc_pct": 0.10, "doc_ratio": 0.75, "ref_tag": "Tool #9 Scaled"},
    },
    "hardenedSteel": {
        "facing":     {"vc_m_min": 50.0,   "fz": 0.0120, "woc_pct": 0.60, "doc_ratio": 0.15, "ref_tag": "Tool #9 Scaled"},
        "cutting":    {"vc_m_min": 19.25,  "fz": 0.0140, "woc_pct": 0.50, "doc_ratio": 0.35, "ref_tag": "Tool #9 Scaled"},
        "contouring": {"vc_m_min": 13.55,  "fz": 0.0180, "woc_pct": 0.20, "doc_ratio": 0.50, "ref_tag": "Tool #9 Scaled"},
        "slotting":   {"vc_m_min": 23.98,  "fz": 0.0090, "woc_pct": 1.00, "doc_ratio": 0.25, "ref_tag": "Tool #9 Scaled"},
        "boring":     {"vc_m_min": 41.70,  "fz": 0.0080, "woc_pct": 0.10, "doc_ratio": 0.50, "ref_tag": "Tool #9 Scaled"},
    },
    "wood": {
        "facing":     {"vc_m_min": 450.0,  "fz": 0.1500, "woc_pct": 0.70, "doc_ratio": 0.50, "ref_tag": "Tool #9 Scaled"},
        "cutting":    {"vc_m_min": 280.00, "fz": 0.1800, "woc_pct": 0.50, "doc_ratio": 1.00, "ref_tag": "Tool #9 Scaled"},
        "contouring": {"vc_m_min": 229.32, "fz": 0.1400, "woc_pct": 0.25, "doc_ratio": 1.00, "ref_tag": "Tool #9 Scaled"},
        "slotting":   {"vc_m_min": 203.28, "fz": 0.1200, "woc_pct": 1.00, "doc_ratio": 0.75, "ref_tag": "Tool #9 Scaled"},
        "boring":     {"vc_m_min": 320.00, "fz": 0.1000, "woc_pct": 0.10, "doc_ratio": 1.00, "ref_tag": "Tool #9 Scaled"},
    },
    "inconel": {
        "facing":     {"vc_m_min": 35.0,   "fz": 0.0120, "woc_pct": 0.60, "doc_ratio": 0.15, "ref_tag": "Tool #9 Scaled"},
        "cutting":    {"vc_m_min": 13.75,  "fz": 0.0120, "woc_pct": 0.50, "doc_ratio": 0.30, "ref_tag": "Tool #9 Scaled"},
        "contouring": {"vc_m_min": 9.68,   "fz": 0.0180, "woc_pct": 0.20, "doc_ratio": 0.40, "ref_tag": "Tool #9 Scaled"},
        "slotting":   {"vc_m_min": 17.13,  "fz": 0.0080, "woc_pct": 1.00, "doc_ratio": 0.20, "ref_tag": "Tool #9 Scaled"},
        "boring":     {"vc_m_min": 29.78,  "fz": 0.0080, "woc_pct": 0.10, "doc_ratio": 0.40, "ref_tag": "Tool #9 Scaled"},
    },
}

ROLE_TO_TOOL9_OP = {
    "facing": "facing",
    "roughing": "cutting",
    "rest_roughing": "cutting",
    "flat_finishing": "cutting",
    "wall_finishing": "contouring",
    "surface_finishing": "contouring",
    "chamfering": "contouring",
    "slotting": "slotting",
    "helical_boring": "boring",
}


def get_tool9_reference_values(
    material: str,
    role: str,
    tool: ToolSpec,
    aggressiveness_pct: float = 55.0,
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float], str]:
    """Return (vc_m_min, fz_mm, woc_pct, doc_ratio, ref_tag) matching app.js MATERIAL_OPERATIONS.

    - Exact 1:1 Vc (m/min) and fz (mm/tooth) from your Rust calculator's Tool #9 Reference table.
    - Never inflates fz above Tool #9 for larger diameters; scales down gently only for small tools (< 6 mm).
    - Applies conservative substrate derating if an HSS or Cobalt cutter is selected.
    """
    mat_ops = TOOL9_MATERIAL_OPS.get(material) or TOOL9_MATERIAL_OPS["alu"]
    op_key = ROLE_TO_TOOL9_OP.get(role, "cutting")
    preset = mat_ops.get(op_key) or mat_ops["cutting"]

    vc = float(preset["vc_m_min"])
    fz = float(preset["fz"])
    woc_pct = float(preset["woc_pct"])
    doc_ratio = float(preset["doc_ratio"])
    ref_tag = str(preset["ref_tag"])

    # If using an endmill (not face mill) for facing, use Tool #9 cutting speed
    if role == "facing" and tool.tool_type != "face_mill":
        cut_preset = mat_ops.get("cutting", preset)
        vc = float(cut_preset["vc_m_min"])
        fz = float(cut_preset["fz"])
        ref_tag = str(cut_preset["ref_tag"])

    # Substrate derating relative to Tool #9 (Carbide)
    if tool.tool_material == "hss":
        vc *= 0.42
        fz *= 0.55
    elif tool.tool_material == "cobalt":
        vc *= 0.52
        fz *= 0.70

    # Only scale fz DOWN for small fragile cutters (< 6 mm); never inflate above Tool #9
    if tool.diameter_mm < 6.0 and role != "facing":
        dia_scale = max(0.40, tool.diameter_mm / TOOL9_REF_DIAMETER_MM)
        fz *= dia_scale

    # Mild aggressiveness modulation centered at 55% (55% = exact 1.00x Tool #9 Ref!)
    if abs(aggressiveness_pct - 55.0) > 1.0:
        agg_scale = max(0.70, min(1.20, 1.0 + ((aggressiveness_pct - 55.0) / 160.0)))
        fz *= agg_scale

    return vc, fz, woc_pct, doc_ratio, ref_tag

FALLBACK_MATERIALS = [
    {"id": "alu", "key": "alu", "name": "Aluminum (6061-T6 / 7075)"},
    {"id": "mildSteel", "key": "mildSteel", "name": "Mild Steel (1018 / A36)"},
    {"id": "toolSteel", "key": "toolSteel", "name": "Alloy / Tool Steel (4140 / D2)"},
    {"id": "stainless", "key": "stainless", "name": "Stainless Steel (304 / 316)"},
    {"id": "brass", "key": "brass", "name": "Brass / Bronze"},
    {"id": "delrin", "key": "delrin", "name": "Delrin / Acetal / Plastics"},
    {"id": "titanium", "key": "titanium", "name": "Titanium (6Al-4V)"},
    {"id": "hardenedSteel", "key": "hardenedSteel", "name": "Hardened Tool Steel (45–60 HRC)"},
    {"id": "wood", "key": "wood", "name": "Hardwood / Plywood / MDF"},
    {"id": "inconel", "key": "inconel", "name": "Inconel 718 / Superalloys"},
]


def map_coolant_to_fusion(coolant_text: str, coolant_mode: str = "flood_only") -> str:
    """Map Rust coolant recommendation to a Fusion coolant token respecting machine capabilities.

    For machines like Tormach 1100MX (`flood_only`), mist/MQL is NEVER emitted — always `flood`.
    """
    mode = (coolant_mode or "flood_only").lower()
    if mode == "dry_only":
        return "disabled"
    if mode == "flood_only":
        return "flood"

    # flood_or_dry (no mist): allow dry/disabled for wood/plastics, otherwise flood
    text = (coolant_text or "").lower()
    if "dry" in text or "vacuum" in text:
        return "disabled"
    return "flood"


class RustCalculatorClient:
    """HTTP client + headless process manager for the Rust CNC Parameters Calculator."""

    def __init__(
        self,
        exe_path: str = DEFAULT_RUST_EXE,
        host: str = "127.0.0.1",
        preferred_ports: Optional[List[int]] = None,
        auto_start: bool = True,
        timeout_sec: float = 4.0,
    ) -> None:
        self.exe_path = exe_path
        self.host = host
        self.preferred_ports = preferred_ports or [18080, 8080, 18081]
        self.auto_start = auto_start
        self.timeout_sec = timeout_sec
        self.base_url: Optional[str] = None
        self._process: Optional[subprocess.Popen] = None
        self._materials_cache: Optional[List[Dict[str, Any]]] = None

    # ------------------------------------------------------------------
    # Connection & lifecycle
    # ------------------------------------------------------------------
    def _request_json(
        self,
        method: str,
        url: str,
        payload: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> Any:
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout or self.timeout_sec) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw)

    def _probe_port(self, port: int) -> Optional[List[Dict[str, Any]]]:
        url = f"http://{self.host}:{port}/api/materials"
        try:
            data = self._request_json("GET", url, timeout=0.6)
            if isinstance(data, list) and data and isinstance(data[0], dict) and "key" in data[0]:
                return data
        except Exception:
            return None
        return None

    def ensure_connected(self) -> Tuple[bool, str]:
        """Ensure the Rust calculator API is reachable; auto-start headless if needed."""
        if self.base_url:
            try:
                mats = self._request_json("GET", f"{self.base_url}/api/materials", timeout=0.6)
                if isinstance(mats, list) and mats:
                    self._materials_cache = mats
                    return True, f"Connected to Rust Calculator at {self.base_url}"
            except Exception:
                self.base_url = None

        # 1. Probe already-running instances
        for port in self.preferred_ports:
            mats = self._probe_port(port)
            if mats is not None:
                self.base_url = f"http://{self.host}:{port}"
                self._materials_cache = mats
                return True, f"Connected to running Rust Calculator at {self.base_url}"

        # 2. Auto-start headless binary
        if not self.auto_start:
            return False, "Rust Calculator server is not running and auto_start is disabled."

        if not os.path.isfile(self.exe_path):
            return False, f"Rust Calculator executable not found at: {self.exe_path}"

        launch_port = self.preferred_ports[0] if self.preferred_ports else 18080
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        try:
            work_dir = os.path.dirname(self.exe_path) or None
            self._process = subprocess.Popen(
                [self.exe_path, "--no-browser", "--port", str(launch_port)],
                cwd=work_dir,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except Exception as exc:
            return False, f"Failed to launch Rust Calculator: {exc}"

        deadline = time.time() + 4.5
        probe_ports = [launch_port, launch_port + 1, launch_port + 2]
        while time.time() < deadline:
            if self._process.poll() is not None:
                return False, f"Rust Calculator exited unexpectedly (code {self._process.returncode})."
            for port in probe_ports:
                mats = self._probe_port(port)
                if mats is not None:
                    self.base_url = f"http://{self.host}:{port}"
                    self._materials_cache = mats
                    return True, f"Started Rust Calculator at {self.base_url}"
            time.sleep(0.15)

        return False, "Timed out waiting for Rust Calculator HTTP API to respond."

    def shutdown(self) -> None:
        """Stop only the Rust server subprocess spawned by this client."""
        if self._process is not None:
            try:
                if self._process.poll() is None:
                    self._process.terminate()
                    try:
                        self._process.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        self._process.kill()
            except Exception:
                pass
            self._process = None

    def _post(self, endpoint: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        ok, msg = self.ensure_connected()
        if not ok or not self.base_url:
            raise RuntimeError(msg)
        url = f"{self.base_url}{endpoint}"
        return self._request_json("POST", url, payload=payload)

    # ------------------------------------------------------------------
    # Raw Rust API wrappers
    # ------------------------------------------------------------------
    def get_materials(self) -> List[Dict[str, Any]]:
        if self._materials_cache:
            return self._materials_cache
        ok, _ = self.ensure_connected()
        if ok and self._materials_cache:
            return self._materials_cache
        return list(FALLBACK_MATERIALS)

    def calculate_advisor(
        self,
        material: str,
        operation: str,
        tool: ToolSpec,
        max_rpm: float,
    ) -> Dict[str, Any]:
        payload = {
            "material": material,
            "operation": operation,
            "tool_material": tool.tool_material,
            "coating": tool.coating,
            "diameter_mm": round(tool.diameter_mm, 4),
            "flutes": max(1, int(tool.flutes)),
            "stickout_mm": round(tool.stickout_mm, 3),
            "max_rpm": float(max_rpm),
        }
        return self._post("/api/calculate/advisor", payload)

    def calculate_milling(
        self,
        material: str,
        tool: ToolSpec,
        doc_mm: float,
        woc_pct: float,
        agg_pct: float,
        machine: MachineProfile,
        unit_system: str = "metric",
        cut_distance_mm: float = 500.0,
        passes: int = 1,
        user_vc_m_min: Optional[float] = None,
        user_chipload_mm: Optional[float] = None,
    ) -> Dict[str, Any]:
        payload = {
            "material": material,
            "tool_material": tool.tool_material,
            "coating": tool.coating,
            "diameter_mm": round(tool.diameter_mm, 4),
            "flutes": max(1, int(tool.flutes)),
            "stickout_mm": round(tool.stickout_mm, 3),
            "doc_mm": round(max(0.05, doc_mm), 4),
            "woc_pct": round(max(0.02, min(1.0, woc_pct)), 4),
            "agg_pct": round(max(0.05, min(1.0, agg_pct)), 4),
            "calc_mode": "vc_to_rpm",
            "user_feed_mmpm": None,
            "user_vc_m_min": round(user_vc_m_min, 3) if user_vc_m_min is not None else None,
            "user_chipload_mm": round(user_chipload_mm, 5) if user_chipload_mm is not None else None,
            "max_rpm": float(machine.max_rpm),
            "cut_distance_mm": float(cut_distance_mm),
            "passes": int(max(1, passes)),
            "unit_system": "imperial" if unit_system == "imperial" else "metric",
            "spindle_hp": float(machine.spindle_hp),
            "max_feed_xy_mmpm": float(machine.max_feed_xy_mmpm),
        }
        return self._post("/api/calculate/milling", payload)

    def calculate_drilling(
        self,
        material: str,
        tool: ToolSpec,
        hole_depth_mm: float,
        is_through: bool,
        feed_scale: str,
        max_rpm: float,
    ) -> Dict[str, Any]:
        substrate = tool.tool_material if tool.tool_material in ("hss", "cobalt", "carbide") else "carbide"
        payload = {
            "material": material,
            "substrate": substrate,
            "coating": tool.coating,
            "point_angle_deg": float(tool.tip_angle_deg or 118.0),
            "hole_type": "through" if is_through else "blind",
            "feed_scale": feed_scale,
            "diameter_mm": round(tool.diameter_mm, 4),
            "depth_mm": round(max(0.5, hole_depth_mm), 3),
            "max_rpm": float(max_rpm),
        }
        return self._post("/api/calculate/drilling", payload)

    def calculate_helical(
        self,
        hole_diameter_mm: float,
        tool_diameter_mm: float,
        hole_depth_mm: float,
        pitch_per_rev_mm: float,
        cutting_feed_mmpm: float,
        rpm: float,
        climb_milling: bool = True,
    ) -> Dict[str, Any]:
        payload = {
            "hole_diameter_mm": round(hole_diameter_mm, 4),
            "tool_diameter_mm": round(tool_diameter_mm, 4),
            "hole_depth_mm": round(max(0.5, hole_depth_mm), 3),
            "pitch_per_rev_mm": round(max(0.1, pitch_per_rev_mm), 3),
            "cutting_feed_mmpm": round(max(10.0, cutting_feed_mmpm), 2),
            "rpm": round(max(100.0, rpm), 1),
            "climb_milling": bool(climb_milling),
        }
        return self._post("/api/calculate/helical", payload)

    def calculate_tapping(self, tap_name: str, rpm: float) -> Dict[str, Any]:
        return self._post("/api/calculate/tapping", {"tap_name": tap_name, "rpm": float(rpm)})

    # ------------------------------------------------------------------
    # High-level physics-tuned CAM parameter builders
    # ------------------------------------------------------------------
    def compute_safe_milling_params(
        self,
        material: str,
        role: str,
        tool: ToolSpec,
        machine: MachineProfile,
        aggressiveness_pct: float = 55.0,
        max_doc_limit_mm: Optional[float] = None,
        override_woc_pct: Optional[float] = None,
        unit_system: str = "metric",
        enforce_tool9_ref: bool = True,
    ) -> CuttingParams:
        """Query Rust Advisor + Milling endpoints (anchored to Tool #9 Ref when enabled) and auto-tune if overloaded."""
        advisor_op_map = {
            "facing": "facing",
            "roughing": "dynamic",
            "rest_roughing": "dynamic",
            "flat_finishing": "finishing",
            "wall_finishing": "finishing",
            "surface_finishing": "finishing",
            "chamfering": "finishing",
            "slotting": "slotting",
            "helical_boring": "roughing",
        }
        advisor_op = advisor_op_map.get(role, "roughing")
        advice = self.calculate_advisor(material, advisor_op, tool, machine.max_rpm)

        user_vc: Optional[float] = None
        user_fz: Optional[float] = None
        ref_tag = ""

        if enforce_tool9_ref:
            user_vc, user_fz, ref_woc, ref_doc_ratio, ref_tag = get_tool9_reference_values(
                material=material,
                role=role,
                tool=tool,
                aggressiveness_pct=aggressiveness_pct,
            )
            doc_mm = tool.diameter_mm * (ref_doc_ratio if ref_doc_ratio else 0.5)
            woc_pct = ref_woc if ref_woc is not None else 0.25
        else:
            doc_mm = float(advice.get("rec_doc_mm", tool.diameter_mm * 0.5))
            woc_pct = float(advice.get("rec_woc_pct", 25.0)) / 100.0

        # Role-specific practical clamps
        if role == "facing":
            woc_pct = override_woc_pct if override_woc_pct is not None else 0.70
            doc_mm = min(doc_mm, 2.0)
        elif role in ("roughing", "rest_roughing"):
            # Adaptive clearing runs light radial engagement (15-20% WOC) with deeper axial stepdown
            default_adaptive_woc = 0.20 if enforce_tool9_ref else max(0.08, min(0.20, woc_pct))
            woc_pct = override_woc_pct if override_woc_pct is not None else default_adaptive_woc
            flute_cap = tool.flute_length_mm * 0.85 if tool.flute_length_mm > 0 else tool.diameter_mm * 1.5
            doc_mm = min(doc_mm, flute_cap)
        elif role == "flat_finishing":
            woc_pct = override_woc_pct if override_woc_pct is not None else 0.50
            doc_mm = min(doc_mm, 0.5)
        elif role == "wall_finishing":
            woc_pct = override_woc_pct if override_woc_pct is not None else (0.25 if enforce_tool9_ref else 0.05)
            flute_cap = tool.flute_length_mm * 0.80 if tool.flute_length_mm > 0 else tool.diameter_mm * 1.2
            doc_mm = min(doc_mm, flute_cap)
        elif role == "surface_finishing":
            woc_pct = override_woc_pct if override_woc_pct is not None else 0.08
            doc_mm = min(doc_mm, tool.diameter_mm * 0.15)
        elif role == "chamfering":
            woc_pct = 0.25
            doc_mm = min(doc_mm, 1.0)

        if max_doc_limit_mm is not None and max_doc_limit_mm > 0.05:
            doc_mm = min(doc_mm, max_doc_limit_mm)

        doc_mm = max(0.1, doc_mm)
        agg = max(0.10, min(0.95, aggressiveness_pct / 100.0))
        if role in ("wall_finishing", "surface_finishing", "flat_finishing"):
            agg = min(agg, 0.65)
            deflection_limit = machine.max_finish_deflection_um
        else:
            deflection_limit = machine.max_rough_deflection_um

        auto_tuned = False
        tune_notes: List[str] = []
        result = self.calculate_milling(
            material=material,
            tool=tool,
            doc_mm=doc_mm,
            woc_pct=woc_pct,
            agg_pct=agg,
            machine=machine,
            unit_system=unit_system,
            user_vc_m_min=user_vc,
            user_chipload_mm=user_fz,
        )

        # Iterative physics protection loop (spindle HP, tool deflection, max XY feed)
        for _ in range(6):
            load_pct = float(result.get("load_pct", 0))
            deflection_um = float(result.get("deflection_um", 0.0))
            feed_mmpm = float(result.get("feed_mmpm", 0.0))

            needs_reduce = False
            if load_pct > machine.max_spindle_load_pct:
                scale = max(0.55, (machine.max_spindle_load_pct * 0.92) / max(load_pct, 1.0))
                doc_mm = max(0.15, doc_mm * scale)
                needs_reduce = True
                auto_tuned = True
            if deflection_um > deflection_limit:
                scale = max(0.55, (deflection_limit * 0.90) / max(deflection_um, 0.1))
                doc_mm = max(0.15, doc_mm * scale)
                if woc_pct > 0.08 and role in ("roughing", "rest_roughing"):
                    woc_pct = max(0.06, woc_pct * 0.85)
                needs_reduce = True
                auto_tuned = True
            if feed_mmpm > machine.max_feed_xy_mmpm:
                agg = max(0.10, agg * 0.78)
                if user_fz is not None:
                    user_fz *= 0.80
                needs_reduce = True
                auto_tuned = True

            if not needs_reduce:
                break

            result = self.calculate_milling(
                material=material,
                tool=tool,
                doc_mm=doc_mm,
                woc_pct=woc_pct,
                agg_pct=agg,
                machine=machine,
                unit_system=unit_system,
                user_vc_m_min=user_vc,
                user_chipload_mm=user_fz,
            )

        if auto_tuned:
            tune_notes.append(
                f"Auto-tuned DOC to {doc_mm:.2f} mm / WOC {woc_pct * 100:.0f}% to stay within "
                f"{machine.max_spindle_load_pct:.0f}% spindle load & {deflection_limit:.0f} μm deflection."
            )

        feed_cut = min(float(result.get("feed_mmpm", 300.0)), machine.max_feed_xy_mmpm)
        feed_plunge = float(result.get("plunge_feed_mmpm", feed_cut * 0.3))
        feed_ramp = max(feed_plunge, feed_cut * 0.5)

        warnings = list(result.get("warnings", []))
        if tune_notes:
            warnings = tune_notes + warnings

        return CuttingParams(
            rpm=float(result.get("rpm", 3000.0)),
            feed_cutting_mmpm=feed_cut,
            feed_plunge_mmpm=feed_plunge,
            feed_ramp_mmpm=feed_ramp,
            feed_lead_in_mmpm=feed_cut * 0.85,
            feed_lead_out_mmpm=feed_cut * 0.95,
            doc_mm=doc_mm,
            woc_mm=tool.diameter_mm * woc_pct,
            woc_pct=woc_pct * 100.0,
            vc_m_min=float(result.get("vc_m_min", 0.0)),
            sfm=float(result.get("sfm", 0.0)),
            chipload_mm=float(result.get("chipload_mm", 0.0)),
            mrr_cm3_min=float(result.get("mrr_cm3_min", 0.0)),
            power_hp=float(result.get("power_hp", 0.0)),
            load_pct=int(result.get("load_pct", 0)),
            deflection_um=float(result.get("deflection_um", 0.0)),
            max_ramp_angle_deg=float(result.get("max_ramp_angle", 2.0)),
            coolant=map_coolant_to_fusion(str(result.get("coolant", "flood")), machine.coolant_mode),
            auto_tuned=auto_tuned,
            ref_tag=ref_tag,
            warnings=warnings,
            calculator_source=f"rust_api:{self.base_url}",
        )

    def compute_drilling_params(
        self,
        material: str,
        tool: ToolSpec,
        hole_depth_mm: float,
        is_through: bool,
        machine: MachineProfile,
        aggressiveness_pct: float = 55.0,
    ) -> CuttingParams:
        if aggressiveness_pct < 35:
            scale = "conservative"
        elif aggressiveness_pct > 75:
            scale = "aggressive"
        else:
            scale = "normal"

        res = self.calculate_drilling(
            material=material,
            tool=tool,
            hole_depth_mm=hole_depth_mm,
            is_through=is_through,
            feed_scale=scale,
            max_rpm=machine.max_rpm,
        )
        cycle_raw = str(res.get("cycle_code", "G81"))
        if "G83" in cycle_raw:
            cycle_code = "G83"
        elif "G73" in cycle_raw:
            cycle_code = "G73"
        else:
            cycle_code = "G81"

        feed = min(float(res.get("feed_mmpm", 150.0)), machine.max_feed_xy_mmpm)
        return CuttingParams(
            rpm=float(res.get("rpm", 1500.0)),
            feed_cutting_mmpm=feed,
            feed_plunge_mmpm=feed,
            feed_ramp_mmpm=feed,
            feed_lead_in_mmpm=feed,
            feed_lead_out_mmpm=feed,
            doc_mm=float(res.get("q1_peck_mm", hole_depth_mm)),
            woc_mm=tool.diameter_mm,
            woc_pct=100.0,
            vc_m_min=float(res.get("vc_m_min", 0.0)),
            sfm=float(res.get("sfm", 0.0)),
            chipload_mm=float(res.get("feed_per_rev_mm", 0.0)),
            coolant=map_coolant_to_fusion("flood", machine.coolant_mode),
            cycle_type=cycle_code,
            peck_depth_mm=float(res.get("qsub_peck_mm", tool.diameter_mm)),
            peck_min_mm=float(res.get("qmin_peck_mm", max(0.5, tool.diameter_mm * 0.3))),
            tip_breakout_mm=float(res.get("tip_length_mm", 0.0)) if is_through else 0.0,
            warnings=list(res.get("warnings", [])),
            calculator_source=f"rust_api:{self.base_url}",
        )

    def compute_helical_bore_params(
        self,
        material: str,
        tool: ToolSpec,
        hole_diameter_mm: float,
        hole_depth_mm: float,
        machine: MachineProfile,
        aggressiveness_pct: float = 55.0,
        unit_system: str = "metric",
        enforce_tool9_ref: bool = True,
    ) -> CuttingParams:
        """Compute milling parameters + helical circular-interpolation feed compensation."""
        base = self.compute_safe_milling_params(
            material=material,
            role="helical_boring",
            tool=tool,
            machine=machine,
            aggressiveness_pct=aggressiveness_pct,
            max_doc_limit_mm=min(tool.diameter_mm * 0.25, 1.5),
            override_woc_pct=0.20,
            unit_system=unit_system,
            enforce_tool9_ref=enforce_tool9_ref,
        )
        helix_dia = max(0.2, hole_diameter_mm - tool.diameter_mm)
        circumference = 3.141592653589793 * helix_dia
        # Keep helical ramp angle <= material max_ramp_angle (default ~2 deg)
        import math
        max_pitch_for_angle = circumference * math.tan(math.radians(min(base.max_ramp_angle_deg, 2.5)))
        pitch_mm = max(0.15, min(tool.diameter_mm * 0.15, max_pitch_for_angle, 1.2))

        helical = self.calculate_helical(
            hole_diameter_mm=hole_diameter_mm,
            tool_diameter_mm=tool.diameter_mm,
            hole_depth_mm=hole_depth_mm,
            pitch_per_rev_mm=pitch_mm,
            cutting_feed_mmpm=base.feed_cutting_mmpm,
            rpm=base.rpm,
            climb_milling=True,
        )
        prog_feed = float(helical.get("programmed_feed_mmpm", base.feed_cutting_mmpm))
        if prog_feed > 1.0:
            base.feed_cutting_mmpm = prog_feed
            base.feed_ramp_mmpm = prog_feed
            base.feed_lead_in_mmpm = prog_feed * 0.85
            base.feed_lead_out_mmpm = prog_feed * 0.9
        base.doc_mm = pitch_mm
        base.max_ramp_angle_deg = float(helical.get("ramp_angle_deg", base.max_ramp_angle_deg))
        base.warnings = list(helical.get("warnings", [])) + base.warnings
        return base
