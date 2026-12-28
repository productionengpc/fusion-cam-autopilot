"""Fusion 360 Tool Library discovery, loading, and JSON normalization."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .models import IN_TO_MM, ToolSpec

try:
    import adsk.cam
    import adsk.core
    HAS_FUSION = True
except ImportError:
    adsk = None  # type: ignore
    HAS_FUSION = False


def normalize_tool_type(raw_type: str) -> str:
    t = (raw_type or "").strip().lower()
    if "face" in t and "mill" in t:
        return "face_mill"
    if "ball" in t:
        return "ball_end_mill"
    if "bull" in t or "radius" in t or "torus" in t:
        return "bull_nose"
    if "flat" in t and ("end" in t or "mill" in t):
        return "flat_end_mill"
    if "slot" in t and "mill" in t:
        return "flat_end_mill"
    if "spot" in t or "center" in t or "centre" in t:
        return "spot_drill"
    if "chamfer" in t or "countersink" in t or "engrav" in t:
        return "chamfer_mill"
    if "tap" in t and "taper" not in t:
        return "tap"
    if "drill" in t:
        return "drill"
    if "ream" in t:
        return "reamer"
    if "end mill" in t or "endmill" in t:
        return "flat_end_mill"
    return "other"


def normalize_tool_material(bmc: str, description: str = "") -> str:
    text = f"{bmc} {description}".lower()
    if "cobalt" in text or "hss-co" in text or "m42" in text or "m35" in text:
        return "cobalt"
    if "hss" in text or "high speed" in text:
        return "hss"
    if "carbide" in text or "ceramic" in text or "pcd" in text or "cbn" in text:
        return "carbide"
    return "carbide"


def infer_coating(data: Dict[str, Any], description: str = "") -> str:
    parts = [
        str(data.get("coating", "")),
        str(data.get("grade", "")),
        str(data.get("description", "")),
        str(data.get("product-id", "")),
        description,
    ]
    text = " ".join(parts).lower()
    if "dlc" in text or "zrn" in text or "diamond" in text:
        return "dlc"
    if "naco" in text:
        return "naco"
    if "altin" in text or "alcrn" in text:
        return "altin"
    if "tialn" in text:
        return "tialn"
    if re.search(r"\btin\b", text) or "titanium nitride" in text:
        return "tin"
    return "uncoated"


def _to_mm(val: Any, unit: str, default: float = 0.0) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if unit.lower().startswith("in"):
        return num * IN_TO_MM
    return num


def parse_fusion_tool_dict(
    data: Dict[str, Any],
    library_name: str = "",
    library_url: str = "",
    fusion_tool: Any = None,
    raw_json: Optional[str] = None,
) -> Optional[ToolSpec]:
    """Parse a single Fusion 360 tool JSON dictionary into a normalized ToolSpec."""
    if not isinstance(data, dict):
        return None

    unit = str(data.get("unit", "millimeters"))
    geom = data.get("geometry") or {}
    post = data.get("post-process") or {}

    raw_type = str(data.get("type", ""))
    tool_type = normalize_tool_type(raw_type)

    diameter_mm = _to_mm(geom.get("DC", data.get("diameter")), unit, 0.0)
    if diameter_mm <= 0.0:
        return None

    flutes = int(geom.get("NOF", data.get("flutes", 0)) or 0)
    if flutes <= 0:
        flutes = 2 if tool_type in ("drill", "spot_drill", "ball_end_mill") else 3

    flute_length_mm = _to_mm(geom.get("LCF"), unit, diameter_mm * 2.5)
    body_length_mm = _to_mm(geom.get("LB"), unit, max(flute_length_mm * 1.25, diameter_mm * 3.0))
    overall_length_mm = _to_mm(geom.get("OAL"), unit, max(body_length_mm * 1.5, diameter_mm * 5.0))
    corner_radius_mm = _to_mm(geom.get("RE"), unit, 0.0)

    # Upgrade flat -> bull_nose or ball_end_mill if corner radius indicates it
    if tool_type == "flat_end_mill" and corner_radius_mm > 0.01:
        if abs(corner_radius_mm - diameter_mm / 2.0) < 0.05:
            tool_type = "ball_end_mill"
        else:
            tool_type = "bull_nose"

    tip_angle_raw = geom.get("SIG", geom.get("PA", geom.get("TA")))
    try:
        tip_angle_deg = float(tip_angle_raw) if tip_angle_raw is not None else (
            90.0 if tool_type in ("chamfer_mill", "spot_drill") else 118.0
        )
    except (TypeError, ValueError):
        tip_angle_deg = 118.0

    # Some Fusion schemas store SIG in radians or degrees; normalize if tiny
    if 0.1 < tip_angle_deg < 3.2:
        import math
        tip_angle_deg = math.degrees(tip_angle_deg)

    number = int(post.get("number", data.get("number", 0)) or 0)
    description = str(data.get("description") or data.get("name") or "").strip()
    if not description:
        description = f"Ø{diameter_mm:.2f}mm {raw_type or tool_type}"

    bmc = str(data.get("BMC") or data.get("body-material") or geom.get("BMC") or "")
    tool_material = normalize_tool_material(bmc, description)
    coating = infer_coating(data, description)
    guid = str(data.get("guid") or f"{library_name}:T{number}:{diameter_mm:.3f}:{tool_type}")

    return ToolSpec(
        tool_id=guid,
        number=number,
        description=description,
        tool_type=tool_type,
        raw_type=raw_type,
        diameter_mm=diameter_mm,
        flutes=flutes,
        flute_length_mm=flute_length_mm,
        body_length_mm=body_length_mm,
        overall_length_mm=overall_length_mm,
        corner_radius_mm=corner_radius_mm,
        tip_angle_deg=tip_angle_deg,
        tool_material=tool_material,
        coating=coating,
        library_name=library_name,
        library_url=library_url,
        raw_json=raw_json,
        fusion_tool=fusion_tool,
    )


def parse_fusion_library_json(
    json_text: str,
    library_name: str = "Imported Library",
    library_url: str = "",
) -> List[ToolSpec]:
    """Parse a Fusion tool library JSON export (`{\"data\": [...]}` or `[...]`)."""
    payload = json.loads(json_text)
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        items = payload["data"]
    elif isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict) and "geometry" in payload:
        items = [payload]
    else:
        items = []

    tools: List[ToolSpec] = []
    for item in items:
        spec = parse_fusion_tool_dict(
            item,
            library_name=library_name,
            library_url=library_url,
            raw_json=json.dumps(item),
        )
        if spec is not None:
            tools.append(spec)
    return tools


# ----------------------------------------------------------------------
# Live Autodesk Fusion 360 Tool Library Discovery & Loading
# ----------------------------------------------------------------------
def _walk_library_urls(
    tool_libs: Any,
    root_url: Any,
    category: str,
    results: List[Dict[str, str]],
    max_depth: int = 3,
) -> None:
    if not root_url or max_depth < 0:
        return
    try:
        for asset_url in tool_libs.childAssetURLs(root_url):
            leaf = getattr(asset_url, "leafName", "") or str(asset_url.toString())
            display_name = leaf.replace(".json", "").replace(".tools", "")
            results.append(
                {
                    "id": asset_url.toString(),
                    "name": f"[{category}] {display_name}",
                    "category": category,
                    "url": asset_url.toString(),
                }
            )
    except Exception:
        pass

    if max_depth > 0:
        try:
            for folder_url in tool_libs.childFolderURLs(root_url):
                _walk_library_urls(tool_libs, folder_url, category, results, max_depth - 1)
        except Exception:
            pass


def list_fusion_tool_libraries(cam: Any = None) -> List[Dict[str, str]]:
    """Enumerate Active Document, Local, Cloud, and Sample Fusion tool libraries."""
    libraries: List[Dict[str, str]] = []
    if not HAS_FUSION:
        return libraries

    if cam is not None:
        doc_count = 0
        try:
            doc_lib = cam.documentToolLibrary
            doc_count = doc_lib.count if doc_lib else 0
        except Exception:
            doc_count = 0
        libraries.append(
            {
                "id": "document://active",
                "name": f"[Document] Active Document Library ({doc_count} tools)",
                "category": "Document",
                "url": "document://active",
            }
        )

    try:
        cam_mgr = adsk.cam.CAMManager.get()
        tool_libs = cam_mgr.libraryManager.toolLibraries
    except Exception:
        return libraries

    location_specs: List[Tuple[str, Any]] = [
        ("Local", getattr(adsk.cam.LibraryLocations, "LocalLibraryLocation", None)),
        ("Cloud", getattr(adsk.cam.LibraryLocations, "CloudLibraryLocation", None)),
        ("Samples", getattr(adsk.cam.LibraryLocations, "Fusion360LibraryLocation", None)),
    ]

    for label, loc_enum in location_specs:
        if loc_enum is None:
            continue
        try:
            root_url = tool_libs.urlByLocation(loc_enum)
            _walk_library_urls(tool_libs, root_url, label, libraries, max_depth=3)
        except Exception:
            continue

    return libraries


def load_tools_from_fusion_library(
    library_url: str,
    cam: Any = None,
) -> Tuple[List[ToolSpec], str]:
    """Load and parse all tools from the selected Fusion tool library URL."""
    if not HAS_FUSION:
        return [], "Fusion CAM API is not available outside Autodesk Fusion."

    tool_lib = None
    lib_name = library_url

    try:
        if library_url == "document://active":
            if cam is None:
                return [], "No active CAM product available for document tool library."
            tool_lib = cam.documentToolLibrary
            lib_name = "Active Document"
        else:
            cam_mgr = adsk.cam.CAMManager.get()
            tool_libs = cam_mgr.libraryManager.toolLibraries
            url_obj = adsk.core.URL.create(library_url)
            tool_lib = tool_libs.toolLibraryAtURL(url_obj)
            lib_name = getattr(url_obj, "leafName", library_url)
    except Exception as exc:
        return [], f"Failed to open tool library '{library_url}': {exc}"

    if not tool_lib:
        return [], f"Tool library '{library_url}' returned empty."

    tools: List[ToolSpec] = []
    for idx in range(tool_lib.count):
        try:
            ftool = tool_lib.item(idx)
            raw_json = ftool.toJson()
            data = json.loads(raw_json)
            spec = parse_fusion_tool_dict(
                data,
                library_name=lib_name,
                library_url=library_url,
                fusion_tool=ftool,
                raw_json=raw_json,
            )
            if spec is not None:
                tools.append(spec)
        except Exception:
            continue

    return tools, f"Loaded {len(tools)} tools from {lib_name}."
