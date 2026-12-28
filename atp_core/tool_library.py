"""Fusion 360 Tool Library discovery, loading, and JSON normalization.

Supports:
- Fusion Team Hub Libraries (both API HubLibraryLocation and NsHubLibrariesCache folders)
- Active Document Tool Library
- Fusion Cloud Libraries (API CloudLibraryLocation + W.login CAMTools cache)
- Local Libraries (API LocalLibraryLocation + CAM360/libraries/Local)
- Fusion Sample Libraries
"""

from __future__ import annotations

import glob
import json
import os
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


def normalize_tool_type(raw_type: str, description: str = "") -> str:
    desc = (description or "").lower()
    if any(bad in desc for bad in ("broken", "damaged", "scrap", "do not use")):
        return "other"
    t = (raw_type or "").strip().lower()
    if any(k in t for k in ("probe", "turning", "holder", "boring", "laser", "plasma", "waterjet")):
        return "other"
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
    raw_desc = str(data.get("description") or data.get("name") or "").strip()
    tool_type = normalize_tool_type(raw_type, raw_desc)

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

    sig_raw = geom.get("SIG", geom.get("PA"))
    ta_raw = geom.get("TA")
    try:
        if sig_raw is not None:
            tip_angle_deg = float(sig_raw)
            if 0.1 < tip_angle_deg < 3.2:
                import math
                tip_angle_deg = math.degrees(tip_angle_deg)
        elif ta_raw is not None and float(ta_raw) > 0.0:
            # Fusion stores TA as half-taper angle (e.g., 45 deg -> 90 deg included chamfer angle)
            ta_val = float(ta_raw)
            if 0.05 < ta_val < 1.6:
                import math
                ta_val = math.degrees(ta_val)
            tip_angle_deg = ta_val * 2.0 if ta_val <= 60.0 else ta_val
        else:
            tip_angle_deg = 90.0 if tool_type in ("chamfer_mill", "spot_drill") else 118.0
    except (TypeError, ValueError):
        tip_angle_deg = 118.0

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
        raw_json=raw_json if raw_json is not None else json.dumps(data),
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
# Fusion Hub Cache (NsHubLibrariesCache) & Cloud CAMTools Cache Parsing
# ----------------------------------------------------------------------
def parse_ns_hub_cache_file(file_path: str) -> Dict[str, List[Dict[str, Any]]]:
    """Parse a Fusion NsHubLibrariesCache JSON file into {folder_name: [raw_tool_dict, ...]}."""
    folders_tools: Dict[str, List[Dict[str, Any]]] = {}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            doc = json.load(f)
    except Exception:
        return folders_tools

    for lib in doc.get("libraries", []) or []:
        folder_map: Dict[str, str] = {}
        for folder in lib.get("folders", []) or []:
            comps = folder.get("components") or {}
            fname = (comps.get("info") or {}).get("name") or ""
            lib_data = (comps.get("libraryData") or {}).get("$value") or {}
            item_id = (lib_data.get("idInfo") or {}).get("itemId")
            fid = folder.get("id")
            if fname:
                if item_id:
                    folder_map[item_id] = fname
                if fid:
                    folder_map[fid] = fname

        for item in lib.get("items", []) or []:
            comps = item.get("components") or {}
            td_wrap = (comps.get("toolData") or {}).get("$value") or {}
            tool_dict = td_wrap.get("toolData")
            if not isinstance(tool_dict, dict):
                continue

            # Resolve Hub folder name from item categories
            folder_name = "Hub Tools"
            for cat in item.get("categories") or []:
                ext_id = cat.get("externalId")
                cid = cat.get("id")
                if ext_id and ext_id in folder_map:
                    folder_name = folder_map[ext_id]
                    break
                if cid and cid in folder_map:
                    folder_name = folder_map[cid]
                    break

            if folder_name.lower() == "toplevelfolder":
                folder_name = "Hub Root"

            # Attach item display name if description is blank
            if not (tool_dict.get("description") or "").strip():
                info_name = (comps.get("info") or {}).get("name") or ""
                if info_name:
                    tool_dict = dict(tool_dict)
                    tool_dict["description"] = info_name

            folders_tools.setdefault(folder_name, []).append(tool_dict)

    return folders_tools


def _discover_hub_cache_libraries() -> List[Dict[str, str]]:
    """Discover Autodesk Fusion Hub Libraries cached locally under NsHubLibrariesCache."""
    entries: List[Dict[str, str]] = []
    local_app = os.environ.get("LOCALAPPDATA", "")
    if not local_app:
        return entries

    pattern = os.path.join(
        local_app,
        "Autodesk",
        "Autodesk Fusion 360",
        "*",
        "NsHubLibrariesCache",
        "adsk.libraries.manufacturing.tools",
        "*.json",
    )
    for json_path in sorted(glob.glob(pattern)):
        folders_tools = parse_ns_hub_cache_file(json_path)
        for folder_name, raw_tools in sorted(folders_tools.items()):
            if not raw_tools:
                continue
            # Count milling/drilling tools vs total
            valid_count = sum(
                1
                for td in raw_tools
                if normalize_tool_type(str(td.get("type", "")), str(td.get("description", ""))) != "other"
            )
            encoded_path = urllib.parse.quote(json_path, safe="")
            encoded_folder = urllib.parse.quote(folder_name, safe="")
            url = f"hubcache://{encoded_path}::{encoded_folder}"
            label = f"{folder_name} ({len(raw_tools)} tools)" if valid_count == len(raw_tools) else f"{folder_name} ({valid_count} mill / {len(raw_tools)} total)"
            entries.append(
                {
                    "id": url,
                    "name": label,
                    "category": "Hub",
                    "url": url,
                    "_sort_mill": valid_count,
                }
            )
    entries.sort(key=lambda e: (-int(e.get("_sort_mill", 0)), e["name"].lower()))
    for e in entries:
        e.pop("_sort_mill", None)
    return entries


def _discover_cloud_camtools_cache_libraries() -> List[Dict[str, str]]:
    """Discover synced Fusion Cloud CAMTools libraries under W.login/M2/*/CAMTools/*.json."""
    entries: List[Dict[str, str]] = []
    seen_names: set = set()
    local_app = os.environ.get("LOCALAPPDATA", "")
    if not local_app:
        return entries

    pattern = os.path.join(
        local_app,
        "Autodesk",
        "Autodesk Fusion 360",
        "*",
        "W.login",
        "M2",
        "*",
        "CAMTools",
        "*.json",
    )
    # Sort newest first so the most recent synced copy wins if duplicated across user dirs
    paths = sorted(glob.glob(pattern), key=lambda p: os.path.getmtime(p), reverse=True)
    for json_path in paths:
        base = os.path.splitext(os.path.basename(json_path))[0].strip()
        if not base or base.lower() in seen_names:
            continue
        seen_names.add(base.lower())
        encoded = urllib.parse.quote(json_path, safe="")
        url = f"jsonfile://{encoded}"
        entries.append(
            {
                "id": url,
                "name": base,
                "category": "Cloud",
                "url": url,
            }
        )
    return entries


def _create_live_fusion_tool(tool_dict: Dict[str, Any], raw_json: str) -> Any:
    """Instantiate a native adsk.cam.Tool from a tool dictionary when running inside Fusion."""
    if not HAS_FUSION:
        return None
    # Ensure unit is present
    clean_dict = dict(tool_dict)
    if "unit" not in clean_dict:
        clean_dict["unit"] = "millimeters"
    clean_json = json.dumps(clean_dict)
    try:
        t = adsk.cam.Tool.createFromJson(clean_json)
        if t is not None:
            return t
    except Exception:
        pass
    try:
        wrapped = json.dumps({"data": [clean_dict], "version": 15})
        tlib = adsk.cam.ToolLibrary.createFromJson(wrapped)
        if tlib is not None and tlib.count > 0:
            return tlib.item(0)
    except Exception:
        pass
    try:
        t = adsk.cam.Tool.createFromJson(raw_json)
        if t is not None:
            return t
    except Exception:
        pass
    return None


# ----------------------------------------------------------------------
# Live Autodesk Fusion 360 Tool Library Discovery & Loading
# ----------------------------------------------------------------------
def _clean_url_label(tool_libs: Any, url_obj: Any, fallback_prefix: str = "") -> str:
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
    seen_names_by_cat: set = set()

    def add_entry(entry: Dict[str, str]) -> None:
        key = (entry["category"].lower(), entry["name"].lower())
        if entry["url"] in seen_urls or key in seen_names_by_cat:
            return
        seen_urls.add(entry["url"])
        seen_names_by_cat.add(key)
        libraries.append(entry)

    tool_libs = None
    if HAS_FUSION:
        try:
            cam_mgr = adsk.cam.CAMManager.get()
            tool_libs = cam_mgr.libraryManager.toolLibraries
        except Exception:
            tool_libs = None

    # 1. Fusion Hub Libraries: NsHubLibrariesCache (exact Hub folders!) + API HubLibraryLocation
    hub_cache_entries = _discover_hub_cache_libraries()
    for e in hub_cache_entries:
        add_entry(e)

    if tool_libs is not None:
        hub_loc = getattr(adsk.cam.LibraryLocations, "HubLibraryLocation", None)
        if hub_loc is not None:
            api_hub: List[Dict[str, str]] = []
            try:
                hub_url = tool_libs.urlByLocation(hub_loc)
                _walk_library_urls(tool_libs, hub_url, "Hub", api_hub, set(), max_depth=5)
            except Exception:
                pass
            for e in api_hub:
                add_entry(e)

    # 2. Active Document Library
    if HAS_FUSION and cam is not None:
        doc_count = 0
        try:
            doc_lib = cam.documentToolLibrary
            doc_count = doc_lib.count if doc_lib else 0
        except Exception:
            doc_count = 0
        add_entry(
            {
                "id": "document://active",
                "name": f"Active Document ({doc_count} tools)",
                "category": "Document",
                "url": "document://active",
            }
        )

    # 3. Cloud Libraries (API + synced W.login CAMTools cache!)
    if tool_libs is not None:
        cloud_loc = getattr(adsk.cam.LibraryLocations, "CloudLibraryLocation", None)
        if cloud_loc is not None:
            api_cloud: List[Dict[str, str]] = []
            try:
                _walk_library_urls(tool_libs, tool_libs.urlByLocation(cloud_loc), "Cloud", api_cloud, set(), max_depth=4)
            except Exception:
                pass
            for e in api_cloud:
                add_entry(e)

    for e in _discover_cloud_camtools_cache_libraries():
        add_entry(e)

    # 4. Local & Fusion Sample Libraries
    if tool_libs is not None:
        for label, attr in (
            ("Local", "LocalLibraryLocation"),
            ("Samples", "Fusion360LibraryLocation"),
        ):
            loc_enum = getattr(adsk.cam.LibraryLocations, attr, None)
            if loc_enum is None:
                continue
            api_list: List[Dict[str, str]] = []
            try:
                _walk_library_urls(tool_libs, tool_libs.urlByLocation(loc_enum), label, api_list, set(), max_depth=4)
            except Exception:
                pass
            for e in api_list:
                add_entry(e)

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
    """Load and parse all tools from Hub cache, Cloud JSON cache, Document, or Fusion API URL."""
    seen_ids: set = set()

    # 1. Hub Cache folder (`hubcache://<encoded_path>::<encoded_folder>`)
    if library_url.startswith("hubcache://"):
        body = library_url[len("hubcache://"):]
        if "::" not in body:
            return [], "Invalid Hub cache library identifier."
        enc_path, enc_folder = body.split("::", 1)
        json_path = urllib.parse.unquote(enc_path)
        folder_name = urllib.parse.unquote(enc_folder)
        folders_tools = parse_ns_hub_cache_file(json_path)
        raw_list = folders_tools.get(folder_name, [])
        tools: List[ToolSpec] = []
        for td in raw_list:
            raw_json = json.dumps(td)
            ftool = _create_live_fusion_tool(td, raw_json) if HAS_FUSION else None
            spec = parse_fusion_tool_dict(
                td,
                library_name=folder_name,
                library_url=library_url,
                fusion_tool=ftool,
                raw_json=raw_json,
            )
            if spec is not None and spec.tool_id not in seen_ids:
                seen_ids.add(spec.tool_id)
                tools.append(spec)
        return tools, f"Loaded {len(tools)} tools from Hub folder '{folder_name}'."

    # 2. Direct synced Fusion JSON library (`jsonfile://<encoded_path>`)
    if library_url.startswith("jsonfile://"):
        json_path = urllib.parse.unquote(library_url[len("jsonfile://"):])
        lib_name = os.path.splitext(os.path.basename(json_path))[0]
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                raw_text = f.read()
        except Exception as exc:
            return [], f"Could not read library file '{lib_name}': {exc}"

        if HAS_FUSION:
            try:
                tlib = adsk.cam.ToolLibrary.createFromJson(raw_text)
                if tlib is not None and tlib.count > 0:
                    tools = _extract_tools_from_tool_library(tlib, lib_name, library_url, seen_ids)
                    return tools, f"Loaded {len(tools)} tools from '{lib_name}'."
            except Exception:
                pass

        tools = parse_fusion_library_json(raw_text, library_name=lib_name, library_url=library_url)
        if HAS_FUSION:
            for spec in tools:
                if spec.fusion_tool is None and spec.raw_json:
                    try:
                        spec.fusion_tool = _create_live_fusion_tool(json.loads(spec.raw_json), spec.raw_json)
                    except Exception:
                        pass
        return tools, f"Loaded {len(tools)} tools from '{lib_name}'."

    if not HAS_FUSION:
        return [], "Fusion CAM API is not available outside Autodesk Fusion."

    # 3. Native Fusion API Tool Library URL or Active Document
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
