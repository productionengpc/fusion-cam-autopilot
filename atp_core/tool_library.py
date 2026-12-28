"""Fusion 360 Tool Library discovery, loading, and JSON normalization.

Supports Active Document, Fusion Hub (Team Hub), Cloud, Local, and Fusion Sample libraries.
"""

from __future__ import annotations

import json
import re
import urllib.parse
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
def _clean_url_label(tool_libs: Any, url_obj: Any, fallback_prefix: str = "") -> str:
    """Resolve a human-readable display name for a Fusion library folder or asset URL."""
    label = ""
    try:
        dn = tool_libs.displayName(url_obj)
        if dn and dn.strip():
            label = dn.strip()
    except Exception:
        pass
    if not label:
        leaf = getattr(url_obj, "leafName", "") or str(url_obj.toString())
        label = urllib.parse.unquote(leaf)
    label = re.sub(r"\.(json|tools|hsmlib)$", "", label, flags=re.IGNORECASE).strip()
    if fallback_prefix and label and label.lower() != fallback_prefix.lower():
        return f"{fallback_prefix} / {label}"
    return label or fallback_prefix or "Unnamed Library"


def _walk_library_urls(
    tool_libs: Any,
    root_url: Any,
    category: str,
    results: List[Dict[str, str]],
    seen_urls: set,
    folder_prefix: str = "",
    max_depth: int = 5,
) -> None:
    if not root_url or max_depth < 0:
        return
    try:
        assets = tool_libs.childAssetURLs(root_url) or []
        for asset_url in assets:
            url_str = asset_url.toString()
            if url_str in seen_urls:
                continue
            seen_urls.add(url_str)
            display_name = _clean_url_label(tool_libs, asset_url, folder_prefix)
            results.append(
                {
                    "id": url_str,
                    "name": display_name,
                    "category": category,
                    "url": url_str,
                }
            )
    except Exception:
        pass

    if max_depth > 0:
        try:
            folders = tool_libs.childFolderURLs(root_url) or []
            for folder_url in folders:
                folder_name = _clean_url_label(tool_libs, folder_url, "")
                # Skip redundant root names like "Hub" or "Local"
                if folder_name.lower() in (category.lower(), "hub", "hub libraries", "cloud", "local", "assets", "camtools"):
                    next_prefix = folder_prefix
                else:
                    next_prefix = f"{folder_prefix} / {folder_name}" if folder_prefix else folder_name
                _walk_library_urls(
                    tool_libs,
                    folder_url,
                    category,
                    results,
                    seen_urls,
                    folder_prefix=next_prefix,
                    max_depth=max_depth - 1,
                )
        except Exception:
            pass


def list_fusion_tool_libraries(cam: Any = None) -> List[Dict[str, str]]:
    """Enumerate Hub, Active Document, Cloud, Local, and Sample Fusion tool libraries."""
    libraries: List[Dict[str, str]] = []
    seen_urls: set = set()
    if not HAS_FUSION:
        return libraries

    cam_mgr = None
    tool_libs = None
    try:
        cam_mgr = adsk.cam.CAMManager.get()
        tool_libs = cam_mgr.libraryManager.toolLibraries
    except Exception:
        tool_libs = None

    # 1. Fusion Team Hub Libraries (HubLibraryLocation) — shown first!
    hub_entries: List[Dict[str, str]] = []
    if tool_libs is not None:
        hub_loc = getattr(adsk.cam.LibraryLocations, "HubLibraryLocation", None)
        if hub_loc is not None:
            try:
                hub_url = tool_libs.urlByLocation(hub_loc)
                _walk_library_urls(tool_libs, hub_url, "Hub", hub_entries, seen_urls, max_depth=5)
            except Exception:
                pass

        # If multiple Hub libraries exist (or even via ToolQuery), offer combined "All Hub Tools"
        if len(hub_entries) > 1:
            libraries.append(
                {
                    "id": "hub://all",
                    "name": f"All Hub Libraries ({len(hub_entries)} combined)",
                    "category": "Hub",
                    "url": "hub://all",
                }
            )
        libraries.extend(hub_entries)

        # Fallback: if Hub folder walk returned empty, probe Hub via ToolQuery
        if not hub_entries and hub_loc is not None:
            try:
                q = tool_libs.createQuery(hub_loc)
                q_res = q.execute()
                if q_res and len(q_res) > 0:
                    libraries.append(
                        {
                            "id": "hub://all",
                            "name": f"All Hub Tools ({len(q_res)} tools)",
                            "category": "Hub",
                            "url": "hub://all",
                        }
                    )
            except Exception:
                pass

    # 2. Active Document Library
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
                "name": f"Active Document ({doc_count} tools)",
                "category": "Document",
                "url": "document://active",
            }
        )

    # 3. Cloud, Local, External, and Fusion Samples
    if tool_libs is not None:
        location_specs: List[Tuple[str, Any]] = [
            ("Cloud", getattr(adsk.cam.LibraryLocations, "CloudLibraryLocation", None)),
            ("Local", getattr(adsk.cam.LibraryLocations, "LocalLibraryLocation", None)),
            ("Samples", getattr(adsk.cam.LibraryLocations, "Fusion360LibraryLocation", None)),
        ]
        for label, loc_enum in location_specs:
            if loc_enum is None:
                continue
            try:
                root_url = tool_libs.urlByLocation(loc_enum)
                _walk_library_urls(tool_libs, root_url, label, libraries, seen_urls, max_depth=4)
            except Exception:
                continue

    return libraries


def _extract_tools_from_tool_library(
    tool_lib: Any,
    lib_name: str,
    library_url: str,
    seen_ids: set,
) -> List[ToolSpec]:
    tools: List[ToolSpec] = []
    if not tool_lib:
        return tools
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
            if spec is not None and spec.tool_id not in seen_ids:
                seen_ids.add(spec.tool_id)
                tools.append(spec)
        except Exception:
            continue
    return tools


def load_tools_from_fusion_library(
    library_url: str,
    cam: Any = None,
) -> Tuple[List[ToolSpec], str]:
    """Load and parse all tools from the selected Fusion tool library URL (including Hub)."""
    if not HAS_FUSION:
        return [], "Fusion CAM API is not available outside Autodesk Fusion."

    seen_ids: set = set()

    # Special combined Hub mode: load all tools across HubLibraryLocation
    if library_url == "hub://all":
        try:
            cam_mgr = adsk.cam.CAMManager.get()
            tool_libs = cam_mgr.libraryManager.toolLibraries
            hub_loc = getattr(adsk.cam.LibraryLocations, "HubLibraryLocation", None)
            if hub_loc is None:
                return [], "Hub libraries are not supported in this Fusion build."

            tools: List[ToolSpec] = []
            # Try ToolQuery first (fast and covers all Hub libraries)
            try:
                q = tool_libs.createQuery(hub_loc)
                results = q.execute() or []
                for qr in results:
                    try:
                        ftool = qr.tool
                        raw_json = ftool.toJson()
                        data = json.loads(raw_json)
                        spec = parse_fusion_tool_dict(
                            data,
                            library_name="Hub",
                            library_url=library_url,
                            fusion_tool=ftool,
                            raw_json=raw_json,
                        )
                        if spec is not None and spec.tool_id not in seen_ids:
                            seen_ids.add(spec.tool_id)
                            tools.append(spec)
                    except Exception:
                        continue
            except Exception:
                pass

            # Fallback to walking Hub URLs if ToolQuery returned nothing
            if not tools:
                hub_entries: List[Dict[str, str]] = []
                hub_url = tool_libs.urlByLocation(hub_loc)
                _walk_library_urls(tool_libs, hub_url, "Hub", hub_entries, set(), max_depth=5)
                for entry in hub_entries:
                    try:
                        u = adsk.core.URL.create(entry["url"])
                        tlib = tool_libs.toolLibraryAtURL(u)
                        tools.extend(_extract_tools_from_tool_library(tlib, entry["name"], entry["url"], seen_ids))
                    except Exception:
                        continue

            return tools, f"Loaded {len(tools)} tools from Hub Libraries."
        except Exception as exc:
            return [], f"Failed to load Hub libraries: {exc}"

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
            lib_name = _clean_url_label(tool_libs, url_obj)
    except Exception as exc:
        return [], f"Failed to open tool library '{library_url}': {exc}"

    if not tool_lib:
        return [], f"Tool library '{lib_name}' returned empty."

    tools = _extract_tools_from_tool_library(tool_lib, lib_name, library_url, seen_ids)
    return tools, f"Loaded {len(tools)} tools from {lib_name}."
