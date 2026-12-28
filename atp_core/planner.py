"""Automated 3-Axis CAM Process Planner.

Combines PartFeatures + Available ToolSpecs + Rust Milling Calculator physics
into a sequenced, ready-to-generate MachiningPlan.
"""

from __future__ import annotations

from typing import List, Optional

from .models import (
    MachiningPlan,
    PartFeatures,
    PlannedOperation,
    PlanningOptions,
    ToolSpec,
)
from .rust_client import RustCalculatorClient
from .tool_matcher import (
    select_3d_finisher,
    select_chamfer_tool,
    select_face_tool,
    select_flat_finisher,
    select_hole_strategy_and_tool,
    select_primary_rougher,
    select_rest_rougher,
    select_spot_drill,
    select_wall_finisher,
)


def build_machining_plan(
    features: PartFeatures,
    tools: List[ToolSpec],
    options: PlanningOptions,
    rust_client: RustCalculatorClient,
) -> MachiningPlan:
    """Build a sequenced 3-axis machining plan backed by the Rust calculator."""
    ok, status_msg = rust_client.ensure_connected()
    if not ok:
        raise RuntimeError(f"Rust Milling Calculator unavailable: {status_msg}")

    plan = MachiningPlan(
        setup_name=features.setup_name,
        material=options.material,
        unit_system=features.unit_system,
        features=features,
        calculator_url=rust_client.base_url or "",
        max_cut_depth_mm=(
            float(options.max_cut_depth_mm)
            if options.max_cut_depth_mm is not None and float(options.max_cut_depth_mm) > 0.05
            else None
        ),
        depth_limit_ref=options.depth_limit_ref if options.depth_limit_ref in ("stock_top", "model_top") else "stock_top",
        fixture_bottom_label=options.fixture_bottom_label or "",
        fixture_bottom_entity=options.fixture_bottom_entity,
    )

    # Effective machining depth respecting Fixture / Vise Z Depth Limit (without mutating caller's PartFeatures)
    from dataclasses import replace

    plan_features = features
    effective_depth_mm = features.max_machining_depth_mm
    fixture_bottom_z_mm: Optional[float] = None
    if plan.max_cut_depth_mm is not None:
        ref_top_z = features.stock_top_z_mm if plan.depth_limit_ref == "stock_top" else features.model_top_z_mm
        fixture_bottom_z_mm = ref_top_z - plan.max_cut_depth_mm
        effective_depth_mm = max(0.5, min(features.max_machining_depth_mm, features.stock_top_z_mm - fixture_bottom_z_mm))
        plan_features = replace(features, max_machining_depth_mm=effective_depth_mm)
        plan.features = plan_features
    features = plan_features

    if not tools:
        plan.skipped_notes.append("No usable cutting tools found in the selected tool library.")
        return plan

    op_counter = 0

    def next_id(prefix: str) -> str:
        nonlocal op_counter
        op_counter += 1
        return f"op_{op_counter:02d}_{prefix}"

    # ------------------------------------------------------------------
    # 1. FACING (when stock sits above the model top)
    # ------------------------------------------------------------------
    if options.enable_face and features.stock_top_allowance_mm > 0.05:
        face_tool = select_face_tool(tools, features, options.material)
        if face_tool:
            params = rust_client.compute_safe_milling_params(
                material=options.material,
                role="facing",
                tool=face_tool,
                machine=options.machine,
                aggressiveness_pct=options.aggressiveness_pct,
                max_doc_limit_mm=max(0.25, features.stock_top_allowance_mm),
                unit_system=features.unit_system,
                enforce_tool9_ref=options.enforce_tool9_ref,
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("face"),
                    name=f"Face Top ({face_tool.diameter_mm:.1f}mm)",
                    strategy="face",
                    strategy_aliases=["face"],
                    role="facing",
                    tool=face_tool,
                    params=params,
                    rationale=f"Removes {features.stock_top_allowance_mm:.2f} mm top stock allowance.",
                )
            )
        else:
            plan.skipped_notes.append("Skipped Facing: no face mill or flat end mill in library.")

    # ------------------------------------------------------------------
    # 2. PRIMARY 3D ADAPTIVE ROUGHING
    # ------------------------------------------------------------------
    primary_rougher: Optional[ToolSpec] = None
    if options.enable_rough:
        primary_rougher = select_primary_rougher(tools, features, options.material)
        if primary_rougher:
            params = rust_client.compute_safe_milling_params(
                material=options.material,
                role="roughing",
                tool=primary_rougher,
                machine=options.machine,
                aggressiveness_pct=options.aggressiveness_pct,
                max_doc_limit_mm=max(1.0, features.max_machining_depth_mm),
                unit_system=features.unit_system,
                enforce_tool9_ref=options.enforce_tool9_ref,
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("adaptive_rough"),
                    name=f"3D Adaptive Rough (Ø{primary_rougher.diameter_mm:.1f}mm)",
                    strategy="adaptive",
                    strategy_aliases=["adaptive", "adaptive3d"],
                    role="roughing",
                    tool=primary_rougher,
                    params=params,
                    radial_stock_to_leave_mm=options.radial_stock_to_leave_mm,
                    axial_stock_to_leave_mm=options.axial_stock_to_leave_mm,
                    rationale=(
                        f"Primary bulk material removal leaving {options.radial_stock_to_leave_mm:.2f} mm radial / "
                        f"{options.axial_stock_to_leave_mm:.2f} mm axial stock."
                    ),
                )
            )
        else:
            plan.skipped_notes.append("Skipped 3D Adaptive Roughing: no flat or bull-nose end mill in library.")

    # ------------------------------------------------------------------
    # 3. 3D ADAPTIVE REST ROUGHING (tight corners / narrow pockets)
    # ------------------------------------------------------------------
    if options.enable_rest_rough and primary_rougher is not None:
        rest_tool = select_rest_rougher(tools, features, primary_rougher, options.material)
        if rest_tool:
            params = rust_client.compute_safe_milling_params(
                material=options.material,
                role="rest_roughing",
                tool=rest_tool,
                machine=options.machine,
                aggressiveness_pct=max(30.0, options.aggressiveness_pct - 5.0),
                max_doc_limit_mm=max(0.5, features.max_machining_depth_mm),
                unit_system=features.unit_system,
                enforce_tool9_ref=options.enforce_tool9_ref,
            )
            reason = (
                f"Rest-clears internal corners (min R{features.min_internal_corner_radius_mm:.2f} mm) left by Ø{primary_rougher.diameter_mm:.1f} mm."
                if features.min_internal_corner_radius_mm
                else f"Rest-clears narrow pockets left by Ø{primary_rougher.diameter_mm:.1f} mm rougher."
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("adaptive_rest"),
                    name=f"3D Adaptive Rest (Ø{rest_tool.diameter_mm:.1f}mm)",
                    strategy="adaptive",
                    strategy_aliases=["adaptive", "adaptive3d"],
                    role="rest_roughing",
                    tool=rest_tool,
                    params=params,
                    radial_stock_to_leave_mm=options.radial_stock_to_leave_mm,
                    axial_stock_to_leave_mm=options.axial_stock_to_leave_mm,
                    rest_machining=True,
                    rest_tool_diameter_mm=primary_rougher.diameter_mm,
                    rationale=reason,
                )
            )

    # ------------------------------------------------------------------
    # 4. HORIZONTAL FLAT FINISHING (3D Flat)
    # ------------------------------------------------------------------
    if options.enable_flat_finish and features.has_flat_floors:
        flat_tool = select_flat_finisher(tools, features, options.material, primary_rougher)
        if flat_tool:
            params = rust_client.compute_safe_milling_params(
                material=options.material,
                role="flat_finishing",
                tool=flat_tool,
                machine=options.machine,
                aggressiveness_pct=min(options.aggressiveness_pct, 60.0),
                max_doc_limit_mm=max(0.15, options.axial_stock_to_leave_mm * 1.5),
                unit_system=features.unit_system,
                enforce_tool9_ref=options.enforce_tool9_ref,
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("flat_finish"),
                    name=f"Flat Floor Finish (Ø{flat_tool.diameter_mm:.1f}mm)",
                    strategy="flat",
                    strategy_aliases=["flat", "horizontal"],
                    role="flat_finishing",
                    tool=flat_tool,
                    params=params,
                    radial_stock_to_leave_mm=0.05,
                    axial_stock_to_leave_mm=0.0,
                    rationale=f"Finishes {features.flat_floor_count} horizontal floor/step face(s) to Z=0 stock.",
                )
            )
        else:
            plan.skipped_notes.append("Skipped Flat Floor Finish: no flat-bottom end mill in library.")

    # ------------------------------------------------------------------
    # 5. VERTICAL WALL & PROFILE FINISHING (3D Contour / 2D Pocket Finish)
    # ------------------------------------------------------------------
    if options.enable_wall_finish and features.has_vertical_walls:
        wall_tool = select_wall_finisher(tools, features, options.material, primary_rougher)
        if wall_tool:
            params = rust_client.compute_safe_milling_params(
                material=options.material,
                role="wall_finishing",
                tool=wall_tool,
                machine=options.machine,
                aggressiveness_pct=min(options.aggressiveness_pct, 60.0),
                max_doc_limit_mm=min(wall_tool.flute_length_mm * 0.75, features.max_machining_depth_mm),
                unit_system=features.unit_system,
                enforce_tool9_ref=options.enforce_tool9_ref,
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("wall_finish"),
                    name=f"Wall & Contour Finish (Ø{wall_tool.diameter_mm:.1f}mm)",
                    strategy="contour",
                    strategy_aliases=["contour", "contour3d", "parallel"],
                    role="wall_finishing",
                    tool=wall_tool,
                    params=params,
                    radial_stock_to_leave_mm=0.0,
                    axial_stock_to_leave_mm=0.0,
                    rest_machining=False,
                    target_pockets=list(features.pockets),
                    rationale="Finishes vertical outer profiles and internal pocket walls with low deflection.",
                )
            )
        else:
            plan.skipped_notes.append("Skipped Wall Finish: no flat or bull-nose end mill in library.")

    # ------------------------------------------------------------------
    # 6. 3D SURFACE FINISHING (Scallop / Parallel for curved/sloped faces)
    # ------------------------------------------------------------------
    if options.enable_3d_finish and features.has_3d_surfaces:
        surf_tool = select_3d_finisher(tools, features, options.material)
        if surf_tool:
            params = rust_client.compute_safe_milling_params(
                material=options.material,
                role="surface_finishing",
                tool=surf_tool,
                machine=options.machine,
                aggressiveness_pct=min(options.aggressiveness_pct, 60.0),
                override_woc_pct=0.07,
                unit_system=features.unit_system,
                enforce_tool9_ref=options.enforce_tool9_ref,
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("surface_3d"),
                    name=f"3D Scallop Finish (Ø{surf_tool.diameter_mm:.1f}mm)",
                    strategy="scallop",
                    strategy_aliases=["scallop", "parallel"],
                    role="surface_finishing",
                    tool=surf_tool,
                    params=params,
                    radial_stock_to_leave_mm=0.0,
                    axial_stock_to_leave_mm=0.0,
                    rationale=f"Finishes {features.surface_3d_face_count} curved/sloped 3D surface(s).",
                )
            )
        else:
            plan.skipped_notes.append(
                f"Skipped 3D Surface Finish ({features.surface_3d_face_count} curved faces): "
                "no ball-nose or bull-nose end mill in library."
            )

    # ------------------------------------------------------------------
    # 7 & 8. HOLE MAKING (Spot Drill + Twist Drill OR Helical Bore)
    # ------------------------------------------------------------------
    if options.enable_holes and features.hole_groups:
        drilled_groups = []
        bore_pairs = []

        for hg in sorted(features.hole_groups, key=lambda h: h.diameter_mm):
            # Enforce Fixture / Vise Z Depth Limit on holes so drills/bores never hit jaws or parallels
            eff_hg = hg
            if fixture_bottom_z_mm is not None:
                if hg.top_z_mm <= fixture_bottom_z_mm + 0.2:
                    plan.skipped_notes.append(
                        f"Skipped {hg.count}x Ø{hg.diameter_mm:.2f} mm hole(s): starts below fixture Z limit."
                    )
                    continue
                if hg.bottom_z_mm < fixture_bottom_z_mm:
                    from dataclasses import replace
                    clamped_depth = max(0.5, hg.top_z_mm - fixture_bottom_z_mm)
                    eff_hg = replace(
                        hg,
                        depth_mm=clamped_depth,
                        bottom_z_mm=fixture_bottom_z_mm,
                        is_through=False,
                    )
                    plan.skipped_notes.append(
                        f"Hole Ø{hg.diameter_mm:.2f} mm depth clamped to {clamped_depth:.2f} mm by fixture Z limit (breakout disabled)."
                    )

            mode, hole_tool, rationale = select_hole_strategy_and_tool(tools, eff_hg, options.material)
            if mode == "drill" and hole_tool is not None:
                drilled_groups.append((eff_hg, hole_tool, rationale))
            elif mode == "bore" and hole_tool is not None:
                bore_pairs.append((eff_hg, hole_tool, rationale))
            else:
                plan.skipped_notes.append(rationale)

        # Spot drill before twist drilling (if enabled & spot drill available)
        if options.enable_spot_drill and drilled_groups:
            spot_tool = select_spot_drill(tools)
            if spot_tool:
                for hg, _, _ in drilled_groups:
                    spot_depth = min(1.5, hg.diameter_mm * 0.25)
                    spot_params = rust_client.compute_drilling_params(
                        material=options.material,
                        tool=spot_tool,
                        hole_depth_mm=spot_depth,
                        is_through=False,
                        machine=options.machine,
                        aggressiveness_pct=options.aggressiveness_pct,
                    )
                    spot_params.cycle_type = "G81"
                    plan.operations.append(
                        PlannedOperation(
                            op_id=next_id("spot_drill"),
                            name=f"Spot Drill Ø{hg.diameter_mm:.1f}mm ({hg.count}x)",
                            strategy="drill",
                            strategy_aliases=["drill", "drilling"],
                            role="spot_drilling",
                            tool=spot_tool,
                            params=spot_params,
                            target_hole_group=hg,
                            rationale=f"Centers {hg.count}x Ø{hg.diameter_mm:.2f} mm hole(s) before drilling.",
                        )
                    )

        # Twist Drilling operations
        for hg, drill_tool, rationale in drilled_groups:
            d_params = rust_client.compute_drilling_params(
                material=options.material,
                tool=drill_tool,
                hole_depth_mm=hg.depth_mm,
                is_through=hg.is_through,
                machine=options.machine,
                aggressiveness_pct=options.aggressiveness_pct,
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("drill"),
                    name=f"Drill Ø{hg.diameter_mm:.2f}mm ({hg.count}x, {d_params.cycle_type})",
                    strategy="drill",
                    strategy_aliases=["drill", "drilling"],
                    role="drilling",
                    tool=drill_tool,
                    params=d_params,
                    target_hole_group=hg,
                    rationale=rationale,
                )
            )

        # Helical Boring operations (when exact drill is absent)
        for hg, bore_tool, rationale in bore_pairs:
            b_params = rust_client.compute_helical_bore_params(
                material=options.material,
                tool=bore_tool,
                hole_diameter_mm=hg.diameter_mm,
                hole_depth_mm=hg.depth_mm,
                machine=options.machine,
                aggressiveness_pct=options.aggressiveness_pct,
                unit_system=features.unit_system,
                enforce_tool9_ref=options.enforce_tool9_ref,
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("bore"),
                    name=f"Helical Bore Ø{hg.diameter_mm:.2f}mm ({hg.count}x w/ Ø{bore_tool.diameter_mm:.1f}mm)",
                    strategy="bore",
                    strategy_aliases=["bore", "circular"],
                    role="helical_boring",
                    tool=bore_tool,
                    params=b_params,
                    target_hole_group=hg,
                    rationale=rationale,
                )
            )

    # ------------------------------------------------------------------
    # 9. CHAMFER / DEBURR
    # ------------------------------------------------------------------
    if options.enable_chamfer and (features.has_chamfers or features.top_planar_faces):
        chamfer_tool = select_chamfer_tool(tools)
        if chamfer_tool:
            c_params = rust_client.compute_safe_milling_params(
                material=options.material,
                role="chamfering",
                tool=chamfer_tool,
                machine=options.machine,
                aggressiveness_pct=min(options.aggressiveness_pct, 55.0),
                max_doc_limit_mm=0.5,
                unit_system=features.unit_system,
                enforce_tool9_ref=options.enforce_tool9_ref,
            )
            plan.operations.append(
                PlannedOperation(
                    op_id=next_id("chamfer"),
                    name=f"2D Chamfer / Deburr (Ø{chamfer_tool.diameter_mm:.1f}mm)",
                    strategy="chamfer2d",
                    strategy_aliases=["chamfer2d", "chamfer"],
                    role="chamfering",
                    tool=chamfer_tool,
                    params=c_params,
                    chamfer_width_mm=0.4,
                    rationale=(
                        f"Machines {features.chamfer_count} detected chamfer edge(s)."
                        if features.has_chamfers
                        else "Breaks sharp top edges (0.4 mm deburr)."
                    ),
                )
            )
        else:
            plan.skipped_notes.append("Skipped Chamfering: no chamfer mill or 90° spot drill in library.")

    return plan
