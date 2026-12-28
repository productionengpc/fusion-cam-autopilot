"""Data models for AutoToolpath (all internal dimensions in millimeters, feeds in mm/min)."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


IN_TO_MM = 25.4


@dataclass
class MachineProfile:
    name: str = "Tormach 1100MX (3 HP, 10k RPM, Flood)"
    max_rpm: float = 10000.0
    spindle_hp: float = 3.0
    max_feed_xy_mmpm: float = 7620.0
    max_spindle_load_pct: float = 85.0
    max_rough_deflection_um: float = 18.0
    max_finish_deflection_um: float = 8.0
    coolant_mode: str = "flood_only"  # flood_only, flood_or_dry, dry_only

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ToolSpec:
    """Normalized cutting tool descriptor parsed from a Fusion Tool Library."""
    tool_id: str
    number: int
    description: str
    tool_type: str  # flat_end_mill, bull_nose, ball_end_mill, face_mill, drill, spot_drill, chamfer_mill, tap, other
    raw_type: str
    diameter_mm: float
    flutes: int
    flute_length_mm: float
    body_length_mm: float
    overall_length_mm: float
    corner_radius_mm: float = 0.0
    tip_angle_deg: float = 118.0
    tool_material: str = "carbide"  # carbide, hss, cobalt
    coating: str = "uncoated"       # uncoated, tin, tialn, altin, dlc, naco
    library_name: str = ""
    library_url: str = ""
    raw_json: Optional[str] = None
    # Non-serialized live Fusion adsk.cam.Tool reference (when loaded inside Fusion)
    fusion_tool: Any = field(default=None, repr=False)

    @property
    def stickout_mm(self) -> float:
        if self.body_length_mm > self.flute_length_mm:
            return self.body_length_mm
        if self.flute_length_mm > 0:
            return max(self.flute_length_mm * 1.25, self.diameter_mm * 2.5)
        return max(self.diameter_mm * 3.0, 20.0)

    @property
    def reach_mm(self) -> float:
        return max(self.body_length_mm, self.flute_length_mm, self.diameter_mm * 2.5)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "tool_id": self.tool_id,
            "number": self.number,
            "description": self.description,
            "tool_type": self.tool_type,
            "raw_type": self.raw_type,
            "diameter_mm": round(self.diameter_mm, 3),
            "flutes": self.flutes,
            "flute_length_mm": round(self.flute_length_mm, 2),
            "stickout_mm": round(self.stickout_mm, 2),
            "corner_radius_mm": round(self.corner_radius_mm, 3),
            "tip_angle_deg": round(self.tip_angle_deg, 1),
            "tool_material": self.tool_material,
            "coating": self.coating,
            "library_name": self.library_name,
        }


@dataclass
class HoleGroupFeature:
    """Group of cylindrical holes sharing diameter, top Z, and depth."""
    group_id: str
    diameter_mm: float
    depth_mm: float
    top_z_mm: float
    bottom_z_mm: float
    is_through: bool
    count: int
    centers_mm: List[List[float]] = field(default_factory=list)
    # Live Fusion BRepFace / RecognizedHole references (not JSON serialized)
    face_refs: List[Any] = field(default_factory=list, repr=False)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "group_id": self.group_id,
            "diameter_mm": round(self.diameter_mm, 3),
            "depth_mm": round(self.depth_mm, 2),
            "top_z_mm": round(self.top_z_mm, 2),
            "bottom_z_mm": round(self.bottom_z_mm, 2),
            "is_through": self.is_through,
            "count": self.count,
        }


@dataclass
class PocketFeature:
    """Detected planar pocket or stepped horizontal region."""
    pocket_id: str
    floor_z_mm: float
    depth_mm: float
    area_mm2: float
    width_estimate_mm: float
    min_corner_radius_mm: float
    is_open: bool = False
    face_refs: List[Any] = field(default_factory=list, repr=False)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "pocket_id": self.pocket_id,
            "floor_z_mm": round(self.floor_z_mm, 2),
            "depth_mm": round(self.depth_mm, 2),
            "area_mm2": round(self.area_mm2, 1),
            "width_estimate_mm": round(self.width_estimate_mm, 2),
            "min_corner_radius_mm": round(self.min_corner_radius_mm, 3),
            "is_open": self.is_open,
        }


@dataclass
class PartFeatures:
    """Aggregated geometric summary of the active CAM Setup in Setup WCS coordinates."""
    setup_name: str
    unit_system: str = "metric"  # "metric" or "imperial"
    stock_size_mm: List[float] = field(default_factory=lambda: [100.0, 80.0, 25.0])
    part_size_mm: List[float] = field(default_factory=lambda: [96.0, 76.0, 22.0])
    stock_top_z_mm: float = 0.0
    model_top_z_mm: float = -1.5
    model_bottom_z_mm: float = -23.5
    stock_top_allowance_mm: float = 1.5
    max_machining_depth_mm: float = 23.5
    has_flat_floors: bool = True
    flat_floor_count: int = 0
    has_vertical_walls: bool = True
    has_3d_surfaces: bool = False
    surface_3d_face_count: int = 0
    has_chamfers: bool = False
    chamfer_count: int = 0
    min_internal_corner_radius_mm: Optional[float] = None
    pockets: List[PocketFeature] = field(default_factory=list)
    hole_groups: List[HoleGroupFeature] = field(default_factory=list)
    # Live BRep refs for Fusion geometry selection
    top_planar_faces: List[Any] = field(default_factory=list, repr=False)
    pocket_floor_faces: List[Any] = field(default_factory=list, repr=False)
    chamfer_edges: List[Any] = field(default_factory=list, repr=False)
    surface_3d_faces: List[Any] = field(default_factory=list, repr=False)
    notes: List[str] = field(default_factory=list)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "setup_name": self.setup_name,
            "unit_system": self.unit_system,
            "stock_size_mm": [round(x, 2) for x in self.stock_size_mm],
            "part_size_mm": [round(x, 2) for x in self.part_size_mm],
            "stock_top_allowance_mm": round(self.stock_top_allowance_mm, 3),
            "max_machining_depth_mm": round(self.max_machining_depth_mm, 2),
            "has_flat_floors": self.has_flat_floors,
            "flat_floor_count": self.flat_floor_count,
            "has_vertical_walls": self.has_vertical_walls,
            "has_3d_surfaces": self.has_3d_surfaces,
            "surface_3d_face_count": self.surface_3d_face_count,
            "has_chamfers": self.has_chamfers,
            "chamfer_count": self.chamfer_count,
            "min_internal_corner_radius_mm": (
                round(self.min_internal_corner_radius_mm, 3)
                if self.min_internal_corner_radius_mm is not None
                else None
            ),
            "pockets": [p.to_public_dict() for p in self.pockets],
            "hole_groups": [h.to_public_dict() for h in self.hole_groups],
            "notes": list(self.notes),
        }


@dataclass
class CuttingParams:
    """Feeds, speeds, and physics telemetry returned by the Rust Milling Calculator."""
    rpm: float
    feed_cutting_mmpm: float
    feed_plunge_mmpm: float
    feed_ramp_mmpm: float
    feed_lead_in_mmpm: float
    feed_lead_out_mmpm: float
    doc_mm: float
    woc_mm: float
    woc_pct: float
    vc_m_min: float = 0.0
    sfm: float = 0.0
    chipload_mm: float = 0.0
    mrr_cm3_min: float = 0.0
    power_hp: float = 0.0
    load_pct: int = 0
    deflection_um: float = 0.0
    max_ramp_angle_deg: float = 2.0
    coolant: str = "flood"
    cycle_type: str = ""          # For drilling: G81 / G73 / G83
    peck_depth_mm: float = 0.0
    peck_min_mm: float = 0.0
    tip_breakout_mm: float = 0.0
    auto_tuned: bool = False
    ref_tag: str = ""
    warnings: List[str] = field(default_factory=list)
    calculator_source: str = "rust_api"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rpm": round(self.rpm),
            "feed_cutting_mmpm": round(self.feed_cutting_mmpm, 1),
            "feed_plunge_mmpm": round(self.feed_plunge_mmpm, 1),
            "feed_ramp_mmpm": round(self.feed_ramp_mmpm, 1),
            "feed_lead_in_mmpm": round(self.feed_lead_in_mmpm, 1),
            "feed_lead_out_mmpm": round(self.feed_lead_out_mmpm, 1),
            "doc_mm": round(self.doc_mm, 3),
            "woc_mm": round(self.woc_mm, 3),
            "woc_pct": round(self.woc_pct, 1),
            "vc_m_min": round(self.vc_m_min, 1),
            "sfm": round(self.sfm, 1),
            "chipload_mm": round(self.chipload_mm, 4),
            "mrr_cm3_min": round(self.mrr_cm3_min, 2),
            "power_hp": round(self.power_hp, 2),
            "load_pct": int(self.load_pct),
            "deflection_um": round(self.deflection_um, 1),
            "max_ramp_angle_deg": round(self.max_ramp_angle_deg, 2),
            "coolant": self.coolant,
            "cycle_type": self.cycle_type,
            "peck_depth_mm": round(self.peck_depth_mm, 2),
            "peck_min_mm": round(self.peck_min_mm, 2),
            "tip_breakout_mm": round(self.tip_breakout_mm, 2),
            "auto_tuned": self.auto_tuned,
            "ref_tag": self.ref_tag,
            "warnings": list(self.warnings),
            "calculator_source": self.calculator_source,
        }


@dataclass
class PlannedOperation:
    """Single planned CAM operation ready for user review and Fusion generation."""
    op_id: str
    name: str
    strategy: str              # Fusion strategy id: face, adaptive, flat, contour2d, pocket2d, scallop, drill, bore, chamfer2d
    strategy_aliases: List[str]
    role: str                  # facing, roughing, rest_roughing, flat_finishing, wall_finishing, surface_finishing, spot_drilling, drilling, helical_boring, chamfering
    tool: ToolSpec
    params: CuttingParams
    enabled: bool = True
    radial_stock_to_leave_mm: float = 0.0
    axial_stock_to_leave_mm: float = 0.0
    rest_machining: bool = False
    rest_tool_diameter_mm: Optional[float] = None
    target_hole_group: Optional[HoleGroupFeature] = None
    target_pockets: List[PocketFeature] = field(default_factory=list)
    chamfer_width_mm: float = 0.5
    rationale: str = ""

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "op_id": self.op_id,
            "name": self.name,
            "strategy": self.strategy,
            "role": self.role,
            "enabled": self.enabled,
            "tool": self.tool.to_public_dict(),
            "params": self.params.to_dict(),
            "radial_stock_to_leave_mm": round(self.radial_stock_to_leave_mm, 3),
            "axial_stock_to_leave_mm": round(self.axial_stock_to_leave_mm, 3),
            "rest_machining": self.rest_machining,
            "rationale": self.rationale,
            "hole_group": self.target_hole_group.to_public_dict() if self.target_hole_group else None,
        }


@dataclass
class PlanningOptions:
    material: str = "alu"
    enforce_tool9_ref: bool = True
    aggressiveness_pct: float = 55.0
    radial_stock_to_leave_mm: float = 0.25
    axial_stock_to_leave_mm: float = 0.15
    max_cut_depth_mm: Optional[float] = None     # Fixture/vise Z clearance limit below top
    depth_limit_ref: str = "stock_top"           # "stock_top" or "model_top"
    fixture_bottom_entity: Any = field(default=None, repr=False)
    fixture_bottom_label: str = ""
    enable_face: bool = True
    enable_rough: bool = True
    enable_rest_rough: bool = True
    enable_flat_finish: bool = True
    enable_wall_finish: bool = True
    enable_3d_finish: bool = True
    enable_holes: bool = True
    enable_spot_drill: bool = True
    enable_chamfer: bool = True
    create_in_folder: bool = True
    auto_generate_toolpaths: bool = True
    machine: MachineProfile = field(default_factory=MachineProfile)


@dataclass
class MachiningPlan:
    setup_name: str
    material: str
    unit_system: str
    features: PartFeatures
    operations: List[PlannedOperation] = field(default_factory=list)
    skipped_notes: List[str] = field(default_factory=list)
    calculator_url: str = ""
    max_cut_depth_mm: Optional[float] = None
    depth_limit_ref: str = "stock_top"
    fixture_bottom_label: str = ""
    fixture_bottom_entity: Any = field(default=None, repr=False)

    def to_public_dict(self) -> Dict[str, Any]:
        return {
            "setup_name": self.setup_name,
            "material": self.material,
            "unit_system": self.unit_system,
            "calculator_url": self.calculator_url,
            "max_cut_depth_mm": round(self.max_cut_depth_mm, 3) if self.max_cut_depth_mm else None,
            "depth_limit_ref": self.depth_limit_ref,
            "fixture_bottom_label": self.fixture_bottom_label,
            "features": self.features.to_public_dict(),
            "operations": [op.to_public_dict() for op in self.operations],
            "skipped_notes": list(self.skipped_notes),
        }
