"""Fusion 360 CAM operation builder that turns a MachiningPlan into generated Setup toolpaths."""

from __future__ import annotations

import json
import math
import os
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


def _set_float_or_expr(
    params: Any,
    names: Sequence[str],
    internal_value: Optional[float],
    expression: str,
) -> bool:
    """Safely assign a numeric CAM parameter via expression AND FloatParameterValue fallback."""
    for name in names:
        p = params.itemByName(name)
        if p is None:
            continue
        try:
            if adsk.cam.BooleanParameterValue.cast(p.value) is not None:
                continue
            if adsk.cam.ChoiceParameterValue.cast(p.value) is not None:
                continue
            # Prefer FloatParameterValue.value in Fusion's standardized internal units
            # (cm, mm/min, rpm, rad) AND set explicit expression so dependent formulas update cleanly.
            ok = False
            try:
                p.expression = expression
                ok = True
            except Exception:
                pass
            if internal_value is not None:
                fv = adsk.cam.FloatParameterValue.cast(p.value)
                if fv is not None:
                    try:
                        fv.value = float(internal_value)
                        ok = True
                    except Exception:
                        pass
            if ok:
                return True
        except Exception:
            continue
    return False


def _set_bool(params: Any, names: Sequence[str], value: bool) -> bool:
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


def _set_choice(params: Any, names: Sequence[str], desired_tokens: Sequence[str]) -> bool:
    """Match a choice parameter against Fusion's live getChoices() values and localized names."""
    for name in names:
        p = params.itemByName(name)
        if p is None:
            continue
        cv = adsk.cam.ChoiceParameterValue.cast(p.value)
        if cv is None:
            continue

        # 1. Inspect live choices exposed by Fusion for this parameter
        avail_names: List[str] = []
        avail_values: List[str] = []
        try:
            res = cv.getChoices()
            if isinstance(res, tuple) and len(res) >= 3 and res[0]:
                avail_names = [str(x) for x in (res[1] or [])]
                avail_values = [str(x) for x in (res[2] or [])]
        except Exception:
            pass

        if avail_values:
            # Exact value match first
            for tok in desired_tokens:
                tl = tok.lower()
                for val in avail_values:
                    if val.lower() == tl:
                        try:
                            cv.value = val
                            return True
                        except Exception:
                            pass
            # Substring match across value or display name
            for tok in desired_tokens:
                tl = tok.lower()
                for idx, val in enumerate(avail_values):
                    disp = avail_names[idx].lower() if idx < len(avail_names) else ""
                    if tl in val.lower() or tl in disp:
                        try:
                            cv.value = val
                            return True
                        except Exception:
                            pass

        # 2. Fallback direct assignment
        for tok in desired_tokens:
            try:
                cv.value = tok
                return True
            except Exception:
                continue
    return False


def _set_cad_objects(params: Any, names: Sequence[str], entities: List[Any]) -> bool:
    if not entities:
        return False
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


def _apply_common_feeds_and_speeds(params: Any, op: PlannedOperation) -> None:
    """Apply Rust / Tool #9 RPM, Vc, fz, and feedrates (in Fusion internal units + expressions)."""
    p = op.params
    # Set spindle speed first, then cutting/plunge/ramp/lead feedrates so preset links don't override them
    _set_float_or_expr(params, ["tool_spindleSpeed"], p.rpm, f"{p.rpm:.0f} rpm")
    _set_float_or_expr(params, ["tool_rampSpindleSpeed"], p.rpm, f"{p.rpm:.0f} rpm")
    if p.vc_m_min > 0.1:
        # Surface speed internal unit in Fusion is mm/min (m/min * 1000) or m/min expression
        _set_float_or_expr(params, ["tool_surfaceSpeed"], None, f"{p.vc_m_min:.2f} m/min")
        # Re-assert exact RPM after surfaceSpeed in case of rounding
        _set_float_or_expr(params, ["tool_spindleSpeed"], p.rpm, f"{p.rpm:.0f} rpm")

    _set_float_or_expr(params, ["tool_feedCutting"], p.feed_cutting_mmpm, f"{p.feed_cutting_mmpm:.1f} mm/min")
    _set_float_or_expr(params, ["tool_feedEntry", "tool_feedLeadIn"], p.feed_lead_in_mmpm, f"{p.feed_lead_in_mmpm:.1f} mm/min")
    _set_float_or_expr(params, ["tool_feedExit", "tool_feedLeadOut"], p.feed_lead_out_mmpm, f"{p.feed_lead_out_mmpm:.1f} mm/min")
    _set_float_or_expr(params, ["tool_feedRamp"], p.feed_ramp_mmpm, f"{p.feed_ramp_mmpm:.1f} mm/min")
    _set_float_or_expr(params, ["tool_feedPlunge"], p.feed_plunge_mmpm, f"{p.feed_plunge_mmpm:.1f} mm/min")
    _set_choice(params, ["tool_coolant"], [p.coolant, "flood"])


def _apply_stock_to_leave(params: Any, radial_mm: float, axial_mm: float) -> None:
    enable = (radial_mm > 0.001) or (axial_mm > 0.001)
    _set_bool(params, ["useStockToLeave", "stockToLeave"], enable)
    if enable:
        _set_float_or_expr(params, ["radialStockToLeave", "stockToLeave"], radial_mm / 10.0, f"{radial_mm:.3f} mm")
        _set_float_or_expr(params, ["verticalStockToLeave", "axialStockToLeave"], axial_mm / 10.0, f"{axial_mm:.3f} mm")


def _apply_fixture_depth_limit(params: Any, op: PlannedOperation, plan: MachiningPlan) -> None:
    """Clamp Fusion operation Bottom Height using a picked Plane/Face OR numeric depth offset."""
    has_plane = plan.fixture_bottom_entity is not None
    has_depth = plan.max_cut_depth_mm is not None and plan.max_cut_depth_mm > 0.05
    if not has_plane and not has_depth:
        return
    # Facing, spot drilling & chamfering stay near the top; only clamp depth-cutting strategies
    if op.role in ("facing", "spot_drilling", "chamfering"):
        return

    depth_mm = float(plan.max_cut_depth_mm) if has_depth else 0.0
    if plan.depth_limit_ref == "model_top":
        mode_tokens = ["from model top", "model top", "modeltop"]
    else:
        mode_tokens = ["from stock top", "stock top", "stocktop"]

    def _bind_plane_or_offset() -> None:
        # 1. Prefer Fusion's parametric Selection bottom height when a Construction Plane / Face was picked
        if has_plane:
            if _set_choice(params, ["bottomHeight_mode"], ["selection", "from selection"]):
                if _set_cad_objects(params, ["bottomHeight_ref"], [plan.fixture_bottom_entity]):
                    _set_float_or_expr(params, ["bottomHeight_offset"], 0.0, "0 mm")
                    return
        # 2. Fallback (or manual numeric mode): exact offset below Stock Top / Model Top
        if has_depth:
            _set_choice(params, ["bottomHeight_mode"], mode_tokens)
            _set_float_or_expr(params, ["bottomHeight_offset"], -depth_mm / 10.0, f"-{depth_mm:.3f} mm")

    if op.role == "drilling":
        hg = op.target_hole_group
        if has_depth:
            ref_top_z = (
                plan.features.model_top_z_mm if plan.depth_limit_ref == "model_top" else plan.features.stock_top_z_mm
            )
            fixture_z = ref_top_z - depth_mm
            if hg is not None and hg.bottom_z_mm <= fixture_z + 0.05:
                _set_bool(params, ["drillTipThroughBottom"], False)
                _bind_plane_or_offset()
        return

    # 3D Adaptive, Rest Adaptive, Flat, Contour, Scallop, Helical Bore
    _bind_plane_or_offset()


def _remove_previous_managed_operations(setup: Any, debug_lines: List[str]) -> int:
    """Remove only operations previously created by AutoToolpath in this Setup (keeps manual ops)."""
    to_delete: List[Any] = []
    try:
        ops = setup.operations
        for idx in range(ops.count):
            f_op = ops.item(idx)
            is_managed = False
            try:
                attr = f_op.attributes.itemByName("AutoToolpath", "managed")
                if attr is not None and str(attr.value).lower() == "true":
                    is_managed = True
            except Exception:
                pass
            if is_managed:
                to_delete.append(f_op)
    except Exception as exc:
        debug_lines.append(f"[CLEANUP-WARN] Could not scan previous ops: {exc}")

    removed = 0
    for f_op in reversed(to_delete):
        try:
            name = getattr(f_op, "name", "")
            if f_op.deleteMe():
                removed += 1
                debug_lines.append(f"[REPLACE] Removed previous AutoToolpath op: {name}")
        except Exception as exc:
            debug_lines.append(f"[CLEANUP-WARN] deleteMe failed: {exc}")
    return removed


def _apply_strategy_parameters(op_input: Any, op: PlannedOperation, plan: MachiningPlan) -> bool:
    """Apply strategy-specific parameters. Returns False if required geometry cannot be bound."""
    params = op_input.parameters
    p = op.params

    if op.role == "facing":
        _set_float_or_expr(params, ["stepover", "passStepover"], p.woc_mm / 10.0, f"{p.woc_mm:.3f} mm")
        if plan.features.stock_top_allowance_mm > p.doc_mm * 1.05:
            _set_bool(params, ["doMultipleDepths"], True)
            _set_float_or_expr(params, ["maximumStepdown", "maximumRoughingStepdown"], p.doc_mm / 10.0, f"{p.doc_mm:.3f} mm")
        ext_mm = max(2.0, op.tool.diameter_mm * 0.15)
        _set_float_or_expr(params, ["passExtension"], ext_mm / 10.0, f"{ext_mm:.2f} mm")

    elif op.role in ("roughing", "rest_roughing"):
        _set_float_or_expr(params, ["optimalLoad", "maximumStepover", "stepover"], p.woc_mm / 10.0, f"{p.woc_mm:.3f} mm")
        _set_float_or_expr(params, ["maximumRoughingStepdown", "maximumStepdown"], p.doc_mm / 10.0, f"{p.doc_mm:.3f} mm")
        fine_mm = max(0.25, p.doc_mm * 0.25)
        _set_float_or_expr(params, ["fineStepdown"], fine_mm / 10.0, f"{fine_mm:.3f} mm")
        ramp_deg = min(max(p.max_ramp_angle_deg, 1.0), 4.0)
        _set_float_or_expr(params, ["rampAngle", "helicalRampAngle"], math.radians(ramp_deg), f"{ramp_deg:.2f} deg")
        # Keep helical ramp diameter compact so it enters narrow pockets without failing
        min_ramp_mm = max(0.5, op.tool.diameter_mm * 0.25)
        _set_float_or_expr(params, ["minimumRampDiameter"], min_ramp_mm / 10.0, f"{min_ramp_mm:.2f} mm")
        _apply_stock_to_leave(params, op.radial_stock_to_leave_mm, op.axial_stock_to_leave_mm)
        if op.rest_machining:
            _set_bool(params, ["useRestMachining", "restMachining"], True)
            _set_choice(params, ["restMaterialSource"], ["frompreviousoperations", "previousoperations", "previous", "fromtool"])
            if op.rest_tool_diameter_mm:
                _set_float_or_expr(
                    params,
                    ["restMaterialToolDiameter"],
                    op.rest_tool_diameter_mm / 10.0,
                    f"{op.rest_tool_diameter_mm:.3f} mm",
                )

    elif op.role == "flat_finishing":
        _set_float_or_expr(params, ["stepover", "maximumStepover"], p.woc_mm / 10.0, f"{p.woc_mm:.3f} mm")
        _apply_stock_to_leave(params, op.radial_stock_to_leave_mm, 0.0)

    elif op.role == "wall_finishing":
        stepdown_mm = max(0.5, min(p.doc_mm, max(1.0, plan.features.max_machining_depth_mm * 0.5)))
        _set_float_or_expr(params, ["maximumStepdown", "stepdown"], stepdown_mm / 10.0, f"{stepdown_mm:.3f} mm")
        _apply_stock_to_leave(params, 0.0, 0.0)

    elif op.role == "surface_finishing":
        stepover_mm = max(0.2, p.woc_mm)
        _set_float_or_expr(params, ["stepover", "maximumStepover"], stepover_mm / 10.0, f"{stepover_mm:.3f} mm")
        _apply_stock_to_leave(params, 0.0, 0.0)

    elif op.role in ("drilling", "spot_drilling"):
        hg = op.target_hole_group
        if not hg or not hg.face_refs:
            return False
        _set_choice(params, ["holeMode"], ["faces", "selected", "selectedFaces"])
        if not _set_cad_objects(params, ["holeFaces", "drillFaces"], hg.face_refs):
            return False

        if op.role == "spot_drilling":
            _set_choice(params, ["cycle_type", "cycleType"], ["drilling", "rapid-out", "rapid"])
            spot_depth = min(1.5, hg.diameter_mm * 0.25)
            _set_choice(params, ["bottomHeight_mode"], ["from hole top", "hole top", "top height"])
            _set_float_or_expr(params, ["bottomHeight_offset"], -spot_depth / 10.0, f"-{spot_depth:.2f} mm")
        else:
            cycle_tokens = {
                "G83": ["deep-drilling", "deep drilling", "full retract", "chip-breaking"],
                "G73": ["chip-breaking", "chip breaking", "partial retract", "deep-drilling"],
                "G81": ["drilling", "rapid-out", "rapid"],
            }
            _set_choice(params, ["cycle_type", "cycleType"], cycle_tokens.get(p.cycle_type, ["drilling"]))
            if p.cycle_type in ("G73", "G83"):
                peck = max(0.5, p.peck_depth_mm)
                peck_min = max(0.3, p.peck_min_mm)
                _set_float_or_expr(params, ["peckingDepth", "peckDepth"], peck / 10.0, f"{peck:.2f} mm")
                _set_float_or_expr(params, ["minimumPeckingDepth", "minPeckingDepth"], peck_min / 10.0, f"{peck_min:.2f} mm")
            if hg.is_through:
                _set_bool(params, ["drillTipThroughBottom"], True)
                _set_float_or_expr(params, ["breakThroughDepth"], 0.1, "1.0 mm")

    elif op.role == "helical_boring":
        hg = op.target_hole_group
        if not hg or not hg.face_refs:
            return False
        if not _set_cad_objects(params, ["circularFaces", "holeFaces"], hg.face_refs):
            return False
        pitch = max(0.15, p.doc_mm)
        _set_float_or_expr(params, ["pitch", "rampPitch"], pitch / 10.0, f"{pitch:.3f} mm")
        ramp_deg = min(max(p.max_ramp_angle_deg, 1.0), 3.0)
        _set_float_or_expr(params, ["rampAngle"], math.radians(ramp_deg), f"{ramp_deg:.2f} deg")
        _apply_stock_to_leave(params, 0.0, 0.0)

    elif op.role == "chamfering":
        # Use FaceContourSelection on top planar faces (clean closed loops — never disconnected edge lists!).
        # If the CAD model already has modeled chamfer faces, set chamferWidth = 0 mm so Fusion doesn't reject it.
        top_faces = list(plan.features.top_planar_faces)
        if not top_faces:
            return False

        width_mm = 0.0 if plan.features.has_chamfers else max(0.2, min(op.chamfer_width_mm, op.tool.diameter_mm * 0.20))
        tip_offset_mm = max(0.2, min(0.5, op.tool.diameter_mm * 0.12))
        _set_float_or_expr(params, ["chamferWidth"], width_mm / 10.0, f"{width_mm:.3f} mm")
        _set_float_or_expr(params, ["chamferTipOffset"], tip_offset_mm / 10.0, f"{tip_offset_mm:.3f} mm")
        _set_float_or_expr(params, ["chamferClearance"], 0.05, "0.5 mm")

        applied = False
        try:
            p_cont = params.itemByName("contours")
            if p_cont is not None:
                c_val = adsk.cam.CadContours2dParameterValue.cast(p_cont.value)
                if c_val is not None:
                    sels = c_val.getCurveSelections()
                    for face in top_faces[:12]:
                        f_sel = sels.createNewFaceContourSelection()
                        f_sel.inputGeometry = [face]
                        try:
                            f_sel.loopType = adsk.cam.LoopTypes.OnlyOutsideLoops
                        except Exception:
                            pass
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


def _write_debug_log(lines: List[str]) -> None:
    try:
        addin_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        log_path = os.path.join(addin_dir, "autotoolpath_debug.log")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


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
    debug_lines: List[str] = [
        f"Setup: {setup.name} | Material: {plan.material} | Fixture Z Limit: "
        f"{f'{plan.max_cut_depth_mm:.2f} mm ({plan.depth_limit_ref})' if plan.max_cut_depth_mm else 'None'} | "
        f"Compatible strategies: {sorted(compat)}"
    ]

    # Replace existing AutoToolpath-managed operations in this Setup instead of duplicating them
    replaced_count = _remove_previous_managed_operations(setup, debug_lines)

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
            debug_lines.append(f"[FAIL] {msg}")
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
                debug_lines.append(f"[WARN] {op.name} tool assign: {exc}")
        else:
            msg = f"{op.name}: could not build Fusion Tool object for '{op.tool.description}'."
            errors.append(msg)
            debug_lines.append(f"[FAIL] {msg}")
            results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})
            continue

        # 1. Apply Tool #9 / Rust feeds & speeds, strategy parameters, and fixture bottom-Z limit
        _apply_common_feeds_and_speeds(op_input.parameters, op)
        geom_ok = _apply_strategy_parameters(op_input, op, plan)
        if not geom_ok:
            msg = f"{op.name}: skipped (no valid target geometry edges/faces to bind)."
            debug_lines.append(f"[SKIP] {msg}")
            results.append({"op_id": op.op_id, "name": op.name, "status": "skipped", "detail": msg})
            continue
        _apply_fixture_depth_limit(op_input.parameters, op, plan)

        try:
            created = setup.operations.add(op_input)
            if created is not None:
                # Tag this operation as managed by AutoToolpath so future updates replace it cleanly
                try:
                    created.attributes.add("AutoToolpath", "managed", "true")
                    created.attributes.add("AutoToolpath", "op_id", op.op_id)
                except Exception:
                    pass
                # 2. Re-assert Tool #9 / Rust feeds & speeds + fixture limit on the created Operation
                try:
                    _apply_common_feeds_and_speeds(created.parameters, op)
                    _apply_fixture_depth_limit(created.parameters, op, plan)
                    p_rpm = created.parameters.itemByName("tool_spindleSpeed")
                    p_feed = created.parameters.itemByName("tool_feedCutting")
                    debug_lines.append(
                        f"[ADD] {op.name} ({op_input.strategy}) | T{op.tool.number} | "
                        f"Coolant={op.params.coolant} | "
                        f"Set RPM={op.params.rpm:.0f} (actual={p_rpm.expression if p_rpm else '?'}) | "
                        f"Set Feed={op.params.feed_cutting_mmpm:.1f} (actual={p_feed.expression if p_feed else '?'})"
                    )
                except Exception as exc:
                    debug_lines.append(f"[ADD] {op.name} post-commit param note: {exc}")

                created_ops.add(created)
                created_pairs.append((op, created))
            else:
                msg = f"{op.name}: setup.operations.add returned None."
                errors.append(msg)
                debug_lines.append(f"[FAIL] {msg}")
                results.append({"op_id": op.op_id, "name": op.name, "status": "failed", "detail": msg})
        except Exception as exc:
            msg = f"{op.name}: add failed ({exc})"
            errors.append(msg)
            debug_lines.append(f"[FAIL] {msg}")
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
                debug_lines.append(f"[GEN-ERR] {exc}")

        if future is not None:
            generation_completed = _wait_for_future(future, timeout_sec=45.0)

        for op, f_op in created_pairs:
            is_valid = bool(getattr(f_op, "isToolpathValid", False))
            has_err = bool(getattr(f_op, "hasError", False))
            err_msg = str(getattr(f_op, "error", "") or "").strip()
            has_warn = bool(getattr(f_op, "hasWarning", False))
            warn_msg = str(getattr(f_op, "warning", "") or "").strip()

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
                detail = warn_msg if has_warn else f"Generated ({op.params.rpm:.0f} RPM · {op.params.feed_cutting_mmpm:.0f} mm/min)"
                debug_lines.append(f"[OK] {op.name}: {detail}")
                results.append(
                    {
                        "op_id": op.op_id,
                        "name": op.name,
                        "status": "warning" if has_warn else "generated",
                        "detail": detail,
                    }
                )
            else:
                detail = err_msg or warn_msg or "Toolpath could not be generated (check Setup stock/model & tool reach)."
                errors.append(f"{op.name}: {detail}")
                debug_lines.append(f"[ERR] {op.name}: {detail}")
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
                    "detail": "Created (auto-generate unchecked)",
                }
            )

    _write_debug_log(debug_lines)

    return {
        "replaced_count": replaced_count,
        "created_count": created_ops.count,
        "generated_count": generated_count,
        "generation_started": auto_generate_toolpaths and created_ops.count > 0,
        "generation_completed": generation_completed,
        "results": results,
        "errors": errors,
    }
