"""Fusion 360 CAM operation builder that turns a MachiningPlan into generated Setup toolpaths."""

from __future__ import annotations

import json
import time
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
    """Safely assign a numeric/unit expression ONLY to non-boolean, non-choice parameters."""
    params = op_input.parameters
    for name in names:
        p = params.itemByName(name)
        if p is None:
            continue
        try:
            # Never overwrite a boolean or choice parameter with a numeric/length expression
            if adsk.cam.BooleanParameterValue.cast(p.value) is not None:
                continue
            if adsk.cam.ChoiceParameterValue.cast(p.value) is not None:
                continue
            p.expression = expression
            return True
        except Exception:
            continue
    return False


def _set_bool(op_input: Any, names: Sequence[str], value: bool) -> bool:
    """Safely assign a boolean value ONLY to BooleanParameterValue parameters."""
    params = op_input.parameters
    for name in names:
        p = params.itemByName(name)
        if p is None:
            continue
        try:
            bv = adsk.cam.BooleanParameterValue.cast(p.value)
            if bv is not None:
                bv.value = bool(value)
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
            continue
    return False


def _compatible_strategy_names(setup: Any) -> set:
    try:
        strats = setup.operations.compatibleStrategies
        return {s.name for s in strats} if strats else set()
    except Exception:
        return set()


def _create_operation_input(setup: Any, strategy_aliases: Sequence[str], compat: set) -> Optional[Any]:
    # Prefer strategies known to be compatible with this Setup
    ordered = list(strategy_aliases)
    if compat:
        in_compat = [s for s in ordered if s in compat]
        rest = [s for s in ordered if s not in compat]
        ordered = in_compat + rest

    for strat in ordered:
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
            td = json.loads(op.tool.raw_json)
            if "unit" not in td:
                td["unit"] = "millimeters"
            t = adsk.cam.Tool.createFromJson(json.dumps(td))
            if t is not None:
                return t
        except Exception:
            pass
        try:
            td = json.loads(op.tool.raw_json)
            if "unit" not in td:
                td["unit"] = "millimeters"
            tlib = adsk.cam.ToolLibrary.createFromJson(json.dumps({"data": [td], "version": 15}))
            if tlib is not None and tlib.count > 0:
                return tlib.item(0)
        except Exception:
            pass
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


def _apply_stock_to_leave(op_input: Any, radial_mm: float, axial_mm: float) -> None:
    enable = (radial_mm > 0.001) or (axial_mm > 0.001)
    _set_bool(op_input, ["useStockToLeave", "stockToLeave"], enable)
    if enable:
        _set_expr(op_input, ["radialStockToLeave", "stockToLeave"], f"{radial_mm:.3f} mm")
        _set_expr(op_input, ["verticalStockToLeave", "axialStockToLeave"], f"{axial_mm:.3f} mm")


def _apply_strategy_parameters(op_input: Any, op: PlannedOperation, plan: MachiningPlan) -> bool:
    """Apply strategy-specific parameters. Returns False if required geometry is missing."""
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
        _apply_stock_to_leave(op_input, op.radial_stock_to_leave_mm, op.axial_stock_to_leave_mm)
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
        _apply_stock_to_leave(op_input, op.radial_stock_to_leave_mm, 0.0)

    elif op.role == "wall_finishing":
        _set_expr(op_input, ["maximumStepdown", "stepdown"], f"{p.doc_mm:.3f} mm")
        _apply_stock_to_leave(op_input, 0.0, 0.0)

    elif op.role == "surface_finishing":
        _set_expr(op_input, ["stepover", "maximumStepover"], f"{max(0.15, p.woc_mm):.3f} mm")
        _apply_stock_to_leave(op_input, 0.0, 0.0)

    elif op.role in ("drilling", "spot_drilling"):
        hg = op.target_hole_group
        if not hg or not hg.face_refs:
            return False
        _set_choice(op_input, ["holeMode"], ["faces", "selectedFaces"])
        if not _set_cad_objects(op_input, ["holeFaces", "drillFaces"], hg.face_refs):
            return False

        if op.role == "spot_drilling":
            _set_choice(op_input, ["cycle_type", "cycleType"], ["drilling", "rapid-out"])
            spot_depth = min(1.5, hg.diameter_mm * 0.25)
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
            if hg.is_through:
                _set_bool(op_input, ["drillTipThroughBottom"], True)
                _set_expr(op_input, ["breakThroughDepth"], "1.0 mm")

    elif op.role == "helical_boring":
        hg = op.target_hole_group
        if not hg or not hg.face_refs:
            return False
        if not _set_cad_objects(op_input, ["circularFaces", "holeFaces"], hg.face_refs):
            return False
        _set_expr(op_input, ["pitch", "rampPitch"], f"{max(0.15, p.doc_mm):.3f} mm")
        _set_expr(op_input, ["rampAngle"], f"{min(max(p.max_ramp_angle_deg, 1.0), 3.0):.2f} deg")
        _apply_stock_to_leave(op_input, 0.0, 0.0)

    elif op.role == "chamfering":
        _set_expr(op_input, ["chamferWidth"], f"{op.chamfer_width_mm:.3f} mm")
        _set_expr(op_input, ["chamferTipOffset"], "0.5 mm")
        edges = list(plan.features.chamfer_edges)
        if not edges and plan.features.top_planar_faces:
            try:
                for face in plan.features.top_planar_faces:
                    for e in face.edges:
                        edges.append(e)
            except Exception:
                pass
        if not edges:
            return False
        applied = False
        try:
            p_cont = op_input.parameters.itemByName("contours")
            if p_cont is not None:
                c_val = adsk.cam.CadContours2dParameterValue.cast(p_cont.value)
                if c_val is not None:
                    sels = c_val.getCurveSelections()
                    chain = sels.createNewChainSelection()
                    chain.inputGeometry = edges[:40]
                    c_val.applyCurveSelections(sels)
                    applied = True
        except Exception:
            applied = False
        if not applied:
            return False

    return True


def _wait_for_future(future: Any, timeout_sec: float = 45.0) -> bool:
    if future is None:
        return False
    deadline = time.time() + timeout_sec
    while not future.isGenerationCompleted:
        if time.time() > deadline:
            return False
        try:
            adsk.doEvents()
        except Exception:
            pass
        time.sleep(0.08)
    return True


def generate_fusion_operations(
    cam: Any,
    setup: Any,
    plan: MachiningPlan,
    selected_op_ids: Optional[Sequence[str]] = None,
    create_in_folder: bool = False,
    auto_generate_toolpaths: bool = True,
) -> Dict[str, Any]:
    """Instantiate enabled PlannedOperations inside the target Fusion CAM Setup and generate them."""
    if not HAS_FUSION:
        raise RuntimeError("generate_fusion_operations requires Autodesk Fusion.")

    allowed_ids = set(selected_op_ids) if selected_op_ids is not None else None
    compat = _compatible_strategy_names(setup)

    created_pairs: List[tuple] = []
    created_ops = adsk.core.ObjectCollection.create()
    results: List[Dict[str, Any]] = []
    errors: List[str] = []

    for op in plan.operations:
        if not op.enabled:
            continue
        if allowed_ids is not None and op.op_id not in allowed_ids:
            continue

        op_input = _create_operation_input(setup, op.strategy_aliases, compat)
        if op_input is None:
            msg = f"{op.name}: strategy '{op.strategy}' not supported in this Setup."
            errors.append(msg)
            results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})
            continue

        op_input.displayName = op.name
        try:
            op_input.generationMode = adsk.cam.AutomaticGenerationModes.SkipGeneration
        except Exception:
            pass

        ftool = _resolve_fusion_tool(op)
        if ftool is not None:
            try:
                op_input.tool = ftool
            except Exception as exc:
                errors.append(f"{op.name}: tool assign warning ({exc})")
        else:
            msg = f"{op.name}: could not build Fusion Tool object for '{op.tool.description}'."
            errors.append(msg)
            results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})
            continue

        _apply_common_feeds_and_speeds(op_input, op)
        geom_ok = _apply_strategy_parameters(op_input, op, plan)
        if not geom_ok:
            msg = f"{op.name}: skipped (no valid target geometry edges/faces to bind)."
            errors.append(msg)
            results.append({"op_id": op.op_id, "name": op.name, "status": "skipped", "detail": msg})
            continue

        try:
            created = setup.operations.add(op_input)
            if created is not None:
                created_ops.add(created)
                created_pairs.append((op, created))
            else:
                msg = f"{op.name}: setup.operations.add returned None."
                errors.append(msg)
                results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})
        except Exception as exc:
            msg = f"{op.name}: add failed ({exc})"
            errors.append(msg)
            results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})

    generation_completed = False
    generated_count = 0

    if auto_generate_toolpaths and created_ops.count > 0:
        future = None
        try:
            future = cam.generateToolpath(created_ops)
        except Exception:
            try:
                future = cam.generateToolpath(setup)
            except Exception as exc:
                errors.append(f"generateToolpath failed: {exc}")

        if future is not None:
            generation_completed = _wait_for_future(future, timeout_sec=45.0)

        # Inspect every generated operation for validity, warnings, or Fusion kernel errors
        for op, f_op in created_pairs:
            is_valid = bool(getattr(f_op, "isToolpathValid", False))
            has_err = bool(getattr(f_op, "hasError", False))
            err_msg = str(getattr(f_op, "error", "") or "").strip()
            has_warn = bool(getattr(f_op, "hasWarning", False))
            warn_msg = str(getattr(f_op, "warning", "") or "").strip()

            # Retry once individually if still ungenerated without error
            if not is_valid and not has_err:
                try:
                    f2 = cam.generateToolpath(f_op)
                    _wait_for_future(f2, timeout_sec=15.0)
                    is_valid = bool(getattr(f_op, "isToolpathValid", False))
                    has_err = bool(getattr(f_op, "hasError", False))
                    err_msg = str(getattr(f_op, "error", "") or "").strip()
                    has_warn = bool(getattr(f_op, "hasWarning", False))
                    warn_msg = str(getattr(f_op, "warning", "") or "").strip()
                except Exception:
                    pass

            if is_valid and not has_err:
                generated_count += 1
                results.append(
                    {
                        "op_id": op.op_id,
                        "name": op.name,
                        "status": "warning" if has_warn else "generated",
                        "detail": warn_msg if has_warn else f"Generated ({op.params.rpm:.0f} RPM, {op.params.feed_cutting_mmpm:.0f} mm/min)",
                    }
                )
            else:
                detail = err_msg or warn_msg or "Toolpath could not be generated (check Setup stock/model & tool reach)."
                errors.append(f"{op.name}: {detail}")
                results.append(
                    {
                        "op_id": op.op_id,
                        "name": op.name,
                        "status": "error",
                        "detail": detail,
                    }
                )
    else:
        for op, _ in created_pairs:
            results.append(
                {
                    "op_id": op.op_id,
                    "name": op.name,
                    "status": "created",
                    "detail": f"Created (not auto-generated)",
                }
            )

    return {
        "created_count": created_ops.count,
        "generated_count": generated_count,
        "generation_started": auto_generate_toolpaths and created_ops.count > 0,
        "generation_completed": generation_completed,
        "results": results,
        "errors": errors,
    }
