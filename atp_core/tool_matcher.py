"""CloudNC-style intelligent tool matcher across available Fusion Tool Library tools."""

from __future__ import annotations

from typing import List, Optional, Tuple

from .models import HoleGroupFeature, PartFeatures, ToolSpec


def _is_soft_material(material: str) -> bool:
    return material in ("alu", "brass", "delrin", "wood")


def _material_flute_bonus(tool: ToolSpec, material: str, finishing: bool = False) -> float:
    """Prefer 2-3 flutes for aluminum/plastics, 4-5 flutes for steels/titanium."""
    if _is_soft_material(material):
        if tool.flutes == 3:
            return 15.0
        if tool.flutes == 2:
            return 10.0
        return -5.0 if tool.flutes >= 5 else 2.0
    else:
        if finishing:
            return 15.0 if tool.flutes >= 4 else 4.0
        if tool.flutes in (4, 5):
            return 14.0
        if tool.flutes == 3:
            return 8.0
        return 2.0


def _substrate_bonus(tool: ToolSpec, material: str) -> float:
    if tool.tool_material == "carbide":
        return 20.0
    if tool.tool_material == "cobalt":
        return 10.0
    return 4.0 if _is_soft_material(material) else 0.0


def _reach_score(tool: ToolSpec, required_depth_mm: float) -> float:
    if required_depth_mm <= 0.1:
        return 10.0
    if tool.reach_mm >= required_depth_mm * 1.05:
        # Reward sufficient reach without excessive overhang
        ld = tool.stickout_mm / max(tool.diameter_mm, 0.5)
        return 25.0 - max(0.0, ld - 3.5) * 4.0
    # Penalize insufficient reach heavily, but keep as fallback if nothing longer exists
    shortfall = required_depth_mm - tool.reach_mm
    return -40.0 - shortfall * 2.0


def select_face_tool(
    tools: List[ToolSpec],
    features: PartFeatures,
    material: str,
) -> Optional[ToolSpec]:
    """Select the best face mill (or largest flat/bullnose end mill) for facing."""
    min_xy = min(features.stock_size_mm[0], features.stock_size_mm[1]) if len(features.stock_size_mm) >= 2 else 60.0

    face_mills = [t for t in tools if t.tool_type == "face_mill"]
    if face_mills:
        # Prefer face mill sized reasonably relative to stock (up to ~1.5x stock width)
        def score_fm(t: ToolSpec) -> float:
            size_fit = 30.0 if t.diameter_mm <= min_xy * 1.6 else 10.0
            return size_fit + min(t.diameter_mm, 80.0) * 0.5 + _substrate_bonus(t, material)

        return max(face_mills, key=score_fm)

    # Fallback: largest rigid flat or bullnose end mill
    endmills = [t for t in tools if t.tool_type in ("flat_end_mill", "bull_nose")]
    if not endmills:
        return None

    return max(
        endmills,
        key=lambda t: t.diameter_mm * 2.0 + _substrate_bonus(t, material) + _material_flute_bonus(t, material),
    )


def select_primary_rougher(
    tools: List[ToolSpec],
    features: PartFeatures,
    material: str,
) -> Optional[ToolSpec]:
    """Select the primary 3D Adaptive roughing end mill (largest rigid tool that fits)."""
    candidates = [t for t in tools if t.tool_type in ("flat_end_mill", "bull_nose")]
    if not candidates:
        return None

    min_part_xy = min(features.part_size_mm[0], features.part_size_mm[1]) if len(features.part_size_mm) >= 2 else 60.0
    # Target diameter: roughly 15-35% of part width, capped around 16mm for bench/medium VMCs
    ideal_max_dia = max(6.0, min(20.0, min_part_xy * 0.35))
    depth_req = max(1.0, features.max_machining_depth_mm - features.stock_top_allowance_mm)

    def score(t: ToolSpec) -> float:
        s = 0.0
        # Prefer larger diameter up to ideal_max_dia for high MRR
        if t.diameter_mm <= ideal_max_dia:
            s += t.diameter_mm * 3.2
        else:
            s += ideal_max_dia * 3.2 - (t.diameter_mm - ideal_max_dia) * 1.5

        # Slight preference for bull-nose / flat roughers
        if t.tool_type == "bull_nose":
            s += 3.0
        elif t.tool_type == "flat_end_mill":
            s += 4.0

        s += _reach_score(t, depth_req)
        s += _substrate_bonus(t, material)
        s += _material_flute_bonus(t, material, finishing=False)
        return s

    return max(candidates, key=score)


def select_rest_rougher(
    tools: List[ToolSpec],
    features: PartFeatures,
    primary_rougher: ToolSpec,
    material: str,
) -> Optional[ToolSpec]:
    """Select a smaller rest-roughing end mill if internal pockets/corners are tighter than primary rougher."""
    target_max_dia: Optional[float] = None
    if features.min_internal_corner_radius_mm is not None and features.min_internal_corner_radius_mm > 0.2:
        corner_max_dia = features.min_internal_corner_radius_mm * 2.0 * 0.92
        if corner_max_dia < primary_rougher.diameter_mm * 0.85:
            target_max_dia = corner_max_dia

    if features.pockets:
        narrowest = min((p.width_estimate_mm for p in features.pockets if p.width_estimate_mm > 0.5), default=None)
        if narrowest is not None and narrowest * 0.70 < primary_rougher.diameter_mm * 0.85:
            pocket_cap = narrowest * 0.70
            target_max_dia = min(target_max_dia, pocket_cap) if target_max_dia else pocket_cap

    if target_max_dia is None:
        # No tight corners detected; only rest-rough if primary tool is large (>= 10mm) and pockets exist
        if not features.pockets or primary_rougher.diameter_mm < 10.0:
            return None
        target_max_dia = primary_rougher.diameter_mm * 0.55

    candidates = [
        t
        for t in tools
        if t.tool_type in ("flat_end_mill", "bull_nose")
        and t.tool_id != primary_rougher.tool_id
        and 1.5 <= t.diameter_mm <= min(target_max_dia, primary_rougher.diameter_mm * 0.78)
    ]
    if not candidates:
        return None

    depth_req = max(
        (p.depth_mm for p in features.pockets),
        default=features.max_machining_depth_mm * 0.6,
    )

    def score(t: ToolSpec) -> float:
        return (
            t.diameter_mm * 3.0
            + _reach_score(t, depth_req)
            + _substrate_bonus(t, material)
            + _material_flute_bonus(t, material, finishing=False)
        )

    return max(candidates, key=score)


def select_flat_finisher(
    tools: List[ToolSpec],
    features: PartFeatures,
    material: str,
    primary_rougher: Optional[ToolSpec] = None,
) -> Optional[ToolSpec]:
    """Select a true flat-bottom end mill to finish horizontal floors."""
    flats = [t for t in tools if t.tool_type == "flat_end_mill"]
    if not flats:
        return primary_rougher if primary_rougher and primary_rougher.tool_type == "flat_end_mill" else None

    max_dia = None
    if features.min_internal_corner_radius_mm is not None and features.min_internal_corner_radius_mm > 0.3:
        max_dia = features.min_internal_corner_radius_mm * 2.0 * 0.98

    depth_req = max((p.depth_mm for p in features.pockets), default=features.max_machining_depth_mm * 0.5)

    def score(t: ToolSpec) -> float:
        s = _reach_score(t, depth_req) + _substrate_bonus(t, material) + _material_flute_bonus(t, material, finishing=True)
        if max_dia is not None:
            if t.diameter_mm <= max_dia:
                s += 20.0 + t.diameter_mm * 2.0
            else:
                s -= (t.diameter_mm - max_dia) * 4.0
        else:
            s += min(t.diameter_mm, 12.0) * 1.8
        return s

    return max(flats, key=score)


def select_wall_finisher(
    tools: List[ToolSpec],
    features: PartFeatures,
    material: str,
    primary_rougher: Optional[ToolSpec] = None,
) -> Optional[ToolSpec]:
    """Select a rigid finishing end mill that clears internal corner fillets cleanly."""
    candidates = [t for t in tools if t.tool_type in ("flat_end_mill", "bull_nose")]
    if not candidates:
        return None

    max_dia: Optional[float] = None
    if features.min_internal_corner_radius_mm is not None and features.min_internal_corner_radius_mm > 0.3:
        max_dia = features.min_internal_corner_radius_mm * 2.0 * 0.96

    depth_req = max(1.0, features.max_machining_depth_mm - features.stock_top_allowance_mm)

    def score(t: ToolSpec) -> float:
        s = _reach_score(t, depth_req) + _substrate_bonus(t, material) + _material_flute_bonus(t, material, finishing=True)
        if t.tool_type == "flat_end_mill":
            s += 5.0
        if max_dia is not None:
            if t.diameter_mm <= max_dia:
                # Prefer largest tool that still fits corner radius (maximum rigidity)
                s += 30.0 + t.diameter_mm * 2.5
            else:
                s -= (t.diameter_mm - max_dia) * 6.0
        else:
            # Prefer a medium-sized rigid finisher (6-12mm)
            s += 20.0 - abs(t.diameter_mm - 8.0) * 1.2
        return s

    return max(candidates, key=score)


def select_3d_finisher(
    tools: List[ToolSpec],
    features: PartFeatures,
    material: str,
) -> Optional[ToolSpec]:
    """Select a ball-nose (preferred) or bull-nose end mill for 3D curved/sloped surfaces."""
    balls = [t for t in tools if t.tool_type == "ball_end_mill"]
    pool = balls if balls else [t for t in tools if t.tool_type == "bull_nose"]
    if not pool:
        return None

    depth_req = max(1.0, features.max_machining_depth_mm * 0.7)

    def score(t: ToolSpec) -> float:
        s = 25.0 if t.tool_type == "ball_end_mill" else 10.0
        # Prefer 4–10mm ball end mill for good balance of detail & stepover speed
        s += 15.0 - abs(t.diameter_mm - 6.0) * 1.5
        s += _reach_score(t, depth_req) + _substrate_bonus(t, material)
        return s

    return max(pool, key=score)


def select_spot_drill(tools: List[ToolSpec]) -> Optional[ToolSpec]:
    spots = [t for t in tools if t.tool_type == "spot_drill"]
    if spots:
        return max(spots, key=lambda t: t.diameter_mm)
    # 90-deg chamfer mill can double as a spot drill
    chamfers = [t for t in tools if t.tool_type == "chamfer_mill" and 85.0 <= t.tip_angle_deg <= 95.0]
    if chamfers:
        return min(chamfers, key=lambda t: t.diameter_mm)
    return None


def select_hole_strategy_and_tool(
    tools: List[ToolSpec],
    hole_group: HoleGroupFeature,
    material: str,
) -> Tuple[Optional[str], Optional[ToolSpec], str]:
    """Match an exact twist drill OR fall back to a helical boring end mill.

    Returns (mode, tool, rationale) where mode is 'drill', 'bore', or None.
    """
    d_hole = hole_group.diameter_mm
    depth = hole_group.depth_mm

    # 1. Exact twist drill match (within ±0.12 mm)
    drills = [
        t
        for t in tools
        if t.tool_type == "drill" and abs(t.diameter_mm - d_hole) <= 0.12
    ]
    if drills:
        best_drill = max(
            drills,
            key=lambda t: (
                -abs(t.diameter_mm - d_hole) * 100.0
                + _reach_score(t, depth)
                + _substrate_bonus(t, material)
            ),
        )
        return (
            "drill",
            best_drill,
            f"Exact drill match Ø{best_drill.diameter_mm:.2f} mm for {hole_group.count}x Ø{d_hole:.2f} mm hole(s).",
        )

    # 2. Helical bore fallback using an available flat/bullnose end mill
    #    Ideal ratio: tool diameter is 45% to 78% of hole diameter
    bore_mills = [
        t
        for t in tools
        if t.tool_type in ("flat_end_mill", "bull_nose")
        and (d_hole * 0.35) <= t.diameter_mm <= (d_hole * 0.82)
        and t.diameter_mm <= d_hole - 0.4
    ]
    if bore_mills:
        def score_bore(t: ToolSpec) -> float:
            ratio = t.diameter_mm / d_hole
            ratio_score = 25.0 - abs(ratio - 0.65) * 40.0
            return (
                ratio_score
                + _reach_score(t, depth)
                + _substrate_bonus(t, material)
                + _material_flute_bonus(t, material, finishing=False)
            )

        best_mill = max(bore_mills, key=score_bore)
        return (
            "bore",
            best_mill,
            f"No Ø{d_hole:.2f} mm drill in library — using helical bore with Ø{best_mill.diameter_mm:.2f} mm end mill.",
        )

    return (
        None,
        None,
        f"Skipped {hole_group.count}x Ø{d_hole:.2f} mm hole(s): no matching drill or helical-bore end mill in library.",
    )


def select_chamfer_tool(tools: List[ToolSpec]) -> Optional[ToolSpec]:
    chamfers = [t for t in tools if t.tool_type == "chamfer_mill"]
    if chamfers:
        return min(chamfers, key=lambda t: abs(t.diameter_mm - 6.0))
    spots = [t for t in tools if t.tool_type == "spot_drill" and 85.0 <= t.tip_angle_deg <= 95.0]
    if spots:
        return min(spots, key=lambda t: abs(t.diameter_mm - 6.0))
    return None
