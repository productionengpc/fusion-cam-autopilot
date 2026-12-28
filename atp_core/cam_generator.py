"""Fusion 360 CAM operation builder that turns a MachiningPlan into live Setup toolpaths."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .models import MachiningPlan, PlannedOperation

try:
    import adsk.cam
    import adsk.core
    HAS_FUSION = True
except ImportError:
    adsk = None  # type: ignore
    HAS_FUSION = False


def _set_expr(op_input: Any, names: Sequence[str], expression: str) -> bool:
    """Safely assign a Fusion parameter expression across candidate parameter names."""
    params = op_input.parameters
    for name in names:
        p = params.itemByName(name)
        if p is not None:
            try:
                p.expression = expression
                return True
            except Exception:
                continue
    return False


def _set_bool(op_input: Any, names: Sequence[str], value: bool) -> bool:
    params = op_input.parameters
    for name in names:
        p = params.itemByName(name)
        if p is not None:
            try:
                bv = adsk.cam.BooleanParameterValue.cast(p.value)
                if bv is not None:
                    bv.value = bool(value)
                    return True
                p.expression = "true" if value else "false"
                return True
            except Exception:
                continue
    return False


def _set_choice(op_input: Any, names: Sequence[str], choices: Sequence[str]) -> bool:
    params = op_input.parameters
    for name in names:
        p = params.itemByName(name)
        if p is None:
            continue
        cv = adsk.cam.ChoiceParameterValue.cast(p.value)
        if cv is None:
            continue
        for choice in choices:
            try:
                cv.value = choice
                return True
            except Exception:
                continue
    return False


def _set_cad_objects(op_input: Any, names: Sequence[str], entities: List[Any]) -> bool:
    if not entities:
        return False
    params = op_input.parameters
    for name in names:
        p = params.itemByName(name)
        if p is None:
            continue
        try:
            cad_val = adsk.cam.CadObjectParameterValue.cast(p.value)
            if cad_val is None:
                continue
            cad_val.value = list(entities)
            return True
        except Exception:
            try:
                col = adsk.core.ObjectCollection.create()
                for ent in entities:
                    col.add(ent)
                cad_val = adsk.cam.CadObjectParameterValue.cast(p.value)
                if cad_val is not None:
                    cad_val.value = col
                    return True
            except Exception:
                continue
    return False


def _create_operation_input(setup: Any, strategy_aliases: Sequence[str]) -> Optional[Any]:
    for strat in strategy_aliases:
        try:
            op_input = setup.operations.createInput(strat)
            if op_input is not None:
                return op_input
        except Exception:
            continue
    return None


def _resolve_fusion_tool(op: PlannedOperation) -> Optional[Any]:
    if op.tool.fusion_tool is not None:
        return op.tool.fusion_tool
    if op.tool.raw_json and HAS_FUSION:
        try:
            return adsk.cam.Tool.createFromJson(op.tool.raw_json)
        except Exception:
            return None
    return None


def _apply_common_feeds_and_speeds(op_input: Any, op: PlannedOperation) -> None:
    p = op.params
    _set_expr(op_input, ["tool_spindleSpeed"], f"{p.rpm:.0f} rpm")
    _set_expr(op_input, ["tool_rampSpindleSpeed"], f"{p.rpm:.0f} rpm")
    _set_expr(op_input, ["tool_feedCutting"], f"{p.feed_cutting_mmpm:.1f} mm/min")
    _set_expr(op_input, ["tool_feedPlunge"], f"{p.feed_plunge_mmpm:.1f} mm/min")
    _set_expr(op_input, ["tool_feedRamp"], f"{p.feed_ramp_mmpm:.1f} mm/min")
    _set_expr(op_input, ["tool_feedEntry", "tool_feedLeadIn"], f"{p.feed_lead_in_mmpm:.1f} mm/min")
    _set_expr(op_input, ["tool_feedExit", "tool_feedLeadOut"], f"{p.feed_lead_out_mmpm:.1f} mm/min")
    _set_choice(op_input, ["tool_coolant"], [p.coolant, "flood"])


def _apply_strategy_parameters(op_input: Any, op: PlannedOperation, plan: MachiningPlan) -> None:
    p = op.params

    if op.role == "facing":
        _set_expr(op_input, ["stepover", "passStepover"], f"{p.woc_mm:.3f} mm")
        if plan.features.stock_top_allowance_mm > p.doc_mm * 1.05:
            _set_bool(op_input, ["doMultipleDepths"], True)
            _set_expr(op_input, ["maximumStepdown", "maximumRoughingStepdown"], f"{p.doc_mm:.3f} mm")
        _set_expr(op_input, ["passExtension"], f"{max(2.0, op.tool.diameter_mm * 0.15):.2f} mm")

    elif op.role in ("roughing", "rest_roughing"):
        _set_expr(op_input, ["optimalLoad", "maximumStepover", "stepover"], f"{p.woc_mm:.3f} mm")
        _set_expr(op_input, ["maximumRoughingStepdown", "maximumStepdown"], f"{p.doc_mm:.3f} mm")
        _set_expr(op_input, ["fineStepdown"], f"{max(0.25, p.doc_mm * 0.25):.3f} mm")
        _set_expr(op_input, ["rampAngle", "helicalRampAngle"], f"{min(max(p.max_ramp_angle_deg, 1.0), 4.0):.2f} deg")
        _set_bool(op_input, ["stockToLeave"], True)
        _set_expr(op_input, ["stockToLeave", "radialStockToLeave"], f"{op.radial_stock_to_leave_mm:.3f} mm")
        _set_expr(op_input, ["verticalStockToLeave", "axialStockToLeave"], f"{op.axial_stock_to_leave_mm:.3f} mm")
        if op.rest_machining:
            _set_bool(op_input, ["useRestMachining", "restMachining"], True)
            _set_choice(
                op_input,
                ["restMaterialSource"],
                ["previousOperations", "frompreviousoperations", "fromtool"],
            )
            if op.rest_tool_diameter_mm:
                _set_expr(op_input, ["restMaterialToolDiameter"], f"{op.rest_tool_diameter_mm:.3f} mm")

    elif op.role == "flat_finishing":
        _set_expr(op_input, ["stepover", "maximumStepover"], f"{p.woc_mm:.3f} mm")
        has_rad = op.radial_stock_to_leave_mm > 0.001
        _set_bool(op_input, ["stockToLeave"], has_rad)
        if has_rad:
            _set_expr(op_input, ["radialStockToLeave"], f"{op.radial_stock_to_leave_mm:.3f} mm")
            _set_expr(op_input, ["verticalStockToLeave", "axialStockToLeave"], "0 mm")

    elif op.role == "wall_finishing":
        _set_expr(op_input, ["maximumStepdown", "stepdown"], f"{p.doc_mm:.3f} mm")
        _set_bool(op_input, ["stockToLeave"], False)
        _set_bool(op_input, ["doFlatAreaDetection"], False)

    elif op.role == "surface_finishing":
        _set_expr(op_input, ["stepover", "maximumStepover"], f"{max(0.1, p.woc_mm):.3f} mm")
        _set_bool(op_input, ["stockToLeave"], False)
        if plan.features.surface_3d_faces:
            _set_bool(op_input, ["useTouchSurfaces", "useAvoidTouchSurfaces"], True)
            _set_cad_objects(op_input, ["touchSurfaces", "avoidTouchSurfaces"], plan.features.surface_3d_faces)

    elif op.role in ("drilling", "spot_drilling"):
        hg = op.target_hole_group
        if hg and hg.face_refs:
            _set_choice(op_input, ["holeMode"], ["faces", "selectedFaces"])
            _set_cad_objects(op_input, ["holeFaces", "drillFaces"], hg.face_refs)

        if op.role == "spot_drilling":
            _set_choice(op_input, ["cycle_type", "cycleType"], ["drilling", "rapid-out"])
            spot_depth = min(1.5, (hg.diameter_mm * 0.25) if hg else 1.0)
            _set_choice(op_input, ["bottomHeight_mode"], ["from hole top", "hole top", "top height"])
            _set_expr(op_input, ["bottomHeight_offset"], f"-{spot_depth:.2f} mm")
        else:
            cycle_map = {
                "G83": ["deep-drilling", "deep-drilling-full-retract", "chip-breaking"],
                "G73": ["chip-breaking", "chip-breaking-partial-retract", "deep-drilling"],
                "G81": ["drilling", "rapid-out"],
            }
            _set_choice(op_input, ["cycle_type", "cycleType"], cycle_map.get(p.cycle_type, ["drilling"]))
            if p.cycle_type in ("G73", "G83"):
                _set_expr(op_input, ["peckingDepth", "peckDepth"], f"{max(0.5, p.peck_depth_mm):.2f} mm")
                _set_expr(op_input, ["minimumPeckingDepth", "minPeckingDepth"], f"{max(0.3, p.peck_min_mm):.2f} mm")
            if hg and hg.is_through:
                _set_bool(op_input, ["drillTipThroughBottom"], True)
                _set_expr(op_input, ["breakThroughDepth"], "1.0 mm")

    elif op.role == "helical_boring":
        hg = op.target_hole_group
        if hg and hg.face_refs:
            _set_cad_objects(op_input, ["circularFaces", "holeFaces"], hg.face_refs)
        _set_expr(op_input, ["pitch", "rampPitch"], f"{max(0.15, p.doc_mm):.3f} mm")
        _set_expr(op_input, ["rampAngle"], f"{min(max(p.max_ramp_angle_deg, 1.0), 3.0):.2f} deg")
        _set_bool(op_input, ["stockToLeave"], False)

    elif op.role == "chamfering":
        _set_expr(op_input, ["chamferWidth"], f"{op.chamfer_width_mm:.3f} mm")
        _set_expr(op_input, ["chamferTipOffset"], "0.5 mm")
        # Attempt to attach detected chamfer edges as contour selections
        if plan.features.chamfer_edges:
            try:
                p_cont = op_input.parameters.itemByName("contours")
                if p_cont is not None:
                    c_val = adsk.cam.CadContours2dParameterValue.cast(p_cont.value)
                    if c_val is not None:
                        sels = c_val.getCurveSelections()
                        chain = sels.createNewChainSelection()
                        chain.inputGeometry = list(plan.features.chamfer_edges[:40])
                        c_val.applyCurveSelections(sels)
            except Exception:
                pass


def generate_fusion_operations(
    cam: Any,
    setup: Any,
    plan: MachiningPlan,
    selected_op_ids: Optional[Sequence[str]] = None,
    create_in_folder: bool = True,
    auto_generate_toolpaths: bool = True,
) -> Dict[str, Any]:
    """Instantiate enabled PlannedOperations inside the target Fusion CAM Setup."""
    if not HAS_FUSION:
        raise RuntimeError("generate_fusion_operations requires Autodesk Fusion.")

    allowed_ids = set(selected_op_ids) if selected_op_ids is not None else None
    target_container = setup.operations
    folder_name = ""

    if create_in_folder:
        try:
            folder_input = setup.folders.createInput()
            folder_name = f"Auto Toolpath ({plan.material})"
            folder_input.displayName = folder_name
            folder = setup.folders.add(folder_input)
            if folder is not None and hasattr(folder, "operations"):
                target_container = folder.operations
        except Exception:
            folder_name = ""
            target_container = setup.operations

    created_ops = adsk.core.ObjectCollection.create()
    results: List[Dict[str, Any]] = []
    errors: List[str] = []

    for op in plan.operations:
        if not op.enabled:
            continue
        if allowed_ids is not None and op.op_id not in allowed_ids:
            continue

        op_input = _create_operation_input(setup, op.strategy_aliases)
        if op_input is None:
            msg = f"{op.name}: strategy '{op.strategy}' not supported in this Fusion setup."
            errors.append(msg)
            results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})
            continue

        op_input.displayName = op.name
        ftool = _resolve_fusion_tool(op)
        if ftool is not None:
            try:
                op_input.tool = ftool
            except Exception as exc:
                errors.append(f"{op.name}: tool assignment warning ({exc})")

        _apply_common_feeds_and_speeds(op_input, op)
        _apply_strategy_parameters(op_input, op, plan)

        try:
            created = target_container.add(op_input)
            if created is not None:
                created_ops.add(created)
                results.append(
                    {
                        "op_id": op.op_id,
                        "name": op.name,
                        "status": "created",
                        "detail": f"T{op.tool.number} | {op.params.rpm:.0f} RPM | {op.params.feed_cutting_mmpm:.0f} mm/min",
                    }
                )
            else:
                msg = f"{op.name}: setup.operations.add returned None."
                errors.append(msg)
                results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})
        except Exception as exc:
            msg = f"{op.name}: failed to add operation ({exc})"
            errors.append(msg)
            results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})

    generation_started = False
    if auto_generate_toolpaths and created_ops.count > 0:
        try:
            cam.generateToolpath(created_ops)
            generation_started = True
        except Exception as exc:
            errors.append(f"Toolpath generation trigger error: {exc}")

    return {
        "created_count": created_ops.count,
        "folder_name": folder_name,
        "generation_started": generation_started,
        "results": results,
        "errors": errors,
    }
