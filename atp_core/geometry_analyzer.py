"""Geometry & feature analyzer for an active Fusion 360 CAM Setup.

Converts Fusion's internal cm units into mm, transforms geometry into the Setup's
Work Coordinate System (WCS), and extracts:
- Stock vs. model top allowance (facing requirement)
- Overall machining depth & XY footprint
- Horizontal pocket/step floors and minimum concave internal corner fillet radius
- Cylindrical hole groups (via RecognizedHoleGroup when available, plus direct B-Rep fallback)
- Non-planar / sloped 3D surfaces
- Chamfered edges / top deburr candidates
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from .models import HoleGroupFeature, PartFeatures, PocketFeature

try:
    import adsk.cam
    import adsk.core
    import adsk.fusion
    HAS_FUSION = True
except ImportError:
    adsk = None  # type: ignore
    HAS_FUSION = False


CM_TO_MM = 10.0
CM2_TO_MM2 = 100.0


def detect_document_unit_system(app: Any) -> str:
    """Return 'imperial' if the active Fusion document uses inches/feet, else 'metric'."""
    if not HAS_FUSION or app is None:
        return "metric"
    try:
        doc = app.activeDocument
        design = adsk.fusion.Design.cast(doc.products.itemByProductType("DesignProductType"))
        if design and design.unitsManager:
            units = (design.unitsManager.defaultLengthUnits or "mm").lower()
            if units in ("in", "ft", "inch", "inches"):
                return "imperial"
    except Exception:
        pass
    return "metric"


def _get_wcs_inv_matrix(setup: Any) -> Any:
    """Return inverse transform Matrix3D mapping World -> Setup WCS (identity if unavailable)."""
    mat = adsk.core.Matrix3D.create()
    try:
        wcs = getattr(setup, "workCoordinateSystem", None)
        if wcs is not None:
            inv = wcs.copy()
            if inv.invert():
                return inv
    except Exception:
        pass
    return mat


def _to_wcs_point_mm(pt: Any, inv_mat: Any) -> Tuple[float, float, float]:
    p = pt.copy()
    p.transformBy(inv_mat)
    return (p.x * CM_TO_MM, p.y * CM_TO_MM, p.z * CM_TO_MM)


def _to_wcs_vec(vec: Any, inv_mat: Any) -> Tuple[float, float, float]:
    v = vec.copy()
    v.transformBy(inv_mat)
    length = math.sqrt(v.x * v.x + v.y * v.y + v.z * v.z)
    if length < 1e-9:
        return (0.0, 0.0, 1.0)
    return (v.x / length, v.y / length, v.z / length)


def measure_plane_or_face_in_setup(app: Any, setup: Any, entity: Any) -> Tuple[bool, str, Dict[str, Any]]:
    """Measure a selected ConstructionPlane or planar BRepFace in the active Setup WCS.

    Returns (ok, error_or_label, info_dict) containing plane_z_mm, depth_from_stock_top_mm,
    depth_from_model_top_mm, and display label.
    """
    if not HAS_FUSION:
        return False, "Fusion API unavailable.", {}

    inv_mat = _get_wcs_inv_matrix(setup)
    geom = getattr(entity, "geometry", None)
    plane = adsk.core.Plane.cast(geom) if geom is not None else None
    if plane is None:
        return False, "Selected entity is not a Construction Plane or planar face.", {}

    normal_wcs = _to_wcs_vec(plane.normal, inv_mat)
    if abs(normal_wcs[2]) < 0.95:
        return False, "Selected plane/face is not horizontal relative to the Setup Z axis.", {}

    pt = getattr(entity, "pointOnFace", None) or plane.origin
    _, _, plane_z_mm = _to_wcs_point_mm(pt, inv_mat)

    # Determine Setup stock top & model top Z in WCS
    features = analyze_fusion_setup(app, setup)
    if plane_z_mm >= features.stock_top_z_mm - 0.05:
        return (
            False,
            f"Selected plane (Z={plane_z_mm:.2f} mm) is at or above Stock Top (Z={features.stock_top_z_mm:.2f} mm). Pick a plane below the top of the part.",
            {},
        )
    depth_stock = max(0.0, features.stock_top_z_mm - plane_z_mm)
    depth_model = max(0.0, features.model_top_z_mm - plane_z_mm)

    otype = getattr(entity, "objectType", "")
    if otype == adsk.fusion.ConstructionPlane.classType():
        name = getattr(entity, "name", "") or "Construction Plane"
        label = f"Plane: {name}"
    else:
        body_name = ""
        try:
            body_name = entity.body.name
        except Exception:
            pass
        label = f"Face: {body_name}" if body_name else "Planar Face"

    return (
        True,
        label,
        {
            "label": label,
            "plane_z_mm": round(plane_z_mm, 3),
            "depth_from_stock_top_mm": round(depth_stock, 3),
            "depth_from_model_top_mm": round(depth_model, 3),
            "unit_system": features.unit_system,
        },
    )


def _bbox_in_wcs_mm(bbox: Any, inv_mat: Any) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
    mn = bbox.minPoint
    mx = bbox.maxPoint
    corners = [
        adsk.core.Point3D.create(x, y, z)
        for x in (mn.x, mx.x)
        for y in (mn.y, mx.y)
        for z in (mn.z, mx.z)
    ]
    pts = [_to_wcs_point_mm(c, inv_mat) for c in corners]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    zs = [p[2] for p in pts]
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def _collect_setup_bodies(setup: Any) -> List[Any]:
    """Collect BRepBodies targeted by the Setup (models collection, fallback to root bodies)."""
    bodies: List[Any] = []
    seen_tokens = set()

    def _add_entity(ent: Any) -> None:
        if ent is None:
            return
        otype = getattr(ent, "objectType", "")
        if otype == adsk.fusion.BRepBody.classType():
            tok = getattr(ent, "entityToken", id(ent))
            if tok not in seen_tokens:
                seen_tokens.add(tok)
                bodies.append(ent)
        elif otype == adsk.fusion.Occurrence.classType():
            for b in ent.bRepBodies:
                _add_entity(b)
            for child in ent.childOccurrences:
                _add_entity(child)
        elif otype == adsk.fusion.Component.classType():
            for b in ent.bRepBodies:
                _add_entity(b)

    try:
        models = setup.models
        for i in range(models.count):
            _add_entity(models.item(i))
    except Exception:
        pass

    if not bodies:
        try:
            app = adsk.core.Application.get()
            design = adsk.fusion.Design.cast(
                app.activeDocument.products.itemByProductType("DesignProductType")
            )
            if design:
                for b in design.rootComponent.bRepBodies:
                    if b.isVisible:
                        _add_entity(b)
                for occ in design.rootComponent.allOccurrences:
                    if occ.isVisible:
                        for b in occ.bRepBodies:
                            if b.isVisible:
                                _add_entity(b)
        except Exception:
            pass

    return bodies


def _face_normal_at_center(face: Any, inv_mat: Any) -> Tuple[float, float, float]:
    try:
        pt = face.pointOnFace
        ok, normal = face.evaluator.getNormalAtPoint(pt)
        if ok and normal:
            return _to_wcs_vec(normal, inv_mat)
    except Exception:
        pass
    return (0.0, 0.0, 0.0)


def _is_concave_cylinder(face: Any, cyl: Any) -> bool:
    """Return True if the cylindrical face's outward material normal points INWARD toward axis (a hole or internal fillet)."""
    try:
        pt = face.pointOnFace
        ok, normal = face.evaluator.getNormalAtPoint(pt)
        if not ok or normal is None:
            return False
        # Vector from cylinder axis origin to point on face, projected perpendicular to axis
        origin = cyl.origin
        axis = cyl.axis
        axis.normalize()
        vx = pt.x - origin.x
        vy = pt.y - origin.y
        vz = pt.z - origin.z
        proj = vx * axis.x + vy * axis.y + vz * axis.z
        rx = vx - proj * axis.x
        ry = vy - proj * axis.y
        rz = vz - proj * axis.z
        # Dot product of radial vector (axis->surface) with face normal:
        # < 0 means normal points toward the axis -> concave (hole / internal fillet)!
        dot = rx * normal.x + ry * normal.y + rz * normal.z
        return dot < 0.0
    except Exception:
        return False


def _cylinder_arc_angle_deg(face: Any, cyl: Any) -> float:
    """Estimate angular sweep of a cylindrical face (360 deg for a full hole, ~90 deg for a fillet)."""
    try:
        r_cm = cyl.radius
        if r_cm <= 1e-6:
            return 0.0
        # Height along cylinder axis from bounding box projected on axis
        bbox = face.boundingBox
        mn, mx = bbox.minPoint, bbox.maxPoint
        dx, dy, dz = mx.x - mn.x, mx.y - mn.y, mx.z - mn.z
        axis = cyl.axis
        axis.normalize()
        height_cm = abs(dx * axis.x) + abs(dy * axis.y) + abs(dz * axis.z)
        if height_cm <= 1e-5:
            return 0.0
        # Full cylinder area = 2 * pi * r * h
        full_area = 2.0 * math.pi * r_cm * height_cm
        ratio = face.area / max(full_area, 1e-9)
        return min(360.0, max(0.0, ratio * 360.0))
    except Exception:
        return 0.0


def _try_native_hole_recognition(
    bodies: List[Any],
    inv_mat: Any,
    model_bottom_z_mm: float,
) -> Optional[List[HoleGroupFeature]]:
    """Use Fusion's RecognizedHoleGroup API when available; return None to fall back to B-Rep."""
    if not HAS_FUSION:
        return None
    try:
        rhg_cls = getattr(adsk.cam, "RecognizedHoleGroup", None)
        rhi_cls = getattr(adsk.cam, "RecognizedHolesInput", None)
        if rhg_cls is None or rhi_cls is None or not hasattr(rhg_cls, "recognizeHoleGroupsWithInput"):
            return None

        inp = rhi_cls.create()
        groups = rhg_cls.recognizeHoleGroupsWithInput(bodies, inp)
        if not groups or groups.count == 0:
            return None

        result: List[HoleGroupFeature] = []
        for idx in range(groups.count):
            grp = groups.item(idx)
            if grp.count == 0:
                continue
            sample_hole = grp.item(0)
            axis_wcs = _to_wcs_vec(sample_hole.axis, inv_mat)
            # Only 3-axis vertical holes aligned with Setup Z
            if abs(axis_wcs[2]) < 0.985:
                continue

            top_mm = _to_wcs_point_mm(sample_hole.top, inv_mat)
            bot_mm = _to_wcs_point_mm(sample_hole.bottom, inv_mat)
            top_z = max(top_mm[2], bot_mm[2])
            bot_z = min(top_mm[2], bot_mm[2])
            depth_mm = max(0.5, top_z - bot_z)
            dia_mm = float(sample_hole.topDiameter) * CM_TO_MM
            if dia_mm < 0.8:
                continue

            is_through = bool(getattr(sample_hole, "isThrough", False)) or (
                abs(bot_z - model_bottom_z_mm) < 0.5
            )
            centers: List[List[float]] = []
            face_refs: List[Any] = []
            for h_idx in range(grp.count):
                h = grp.item(h_idx)
                tpt = _to_wcs_point_mm(h.top, inv_mat)
                centers.append([round(tpt[0], 3), round(tpt[1], 3), round(tpt[2], 3)])
                # Collect cylindrical faces from hole segments if exposed
                try:
                    for s_idx in range(h.segmentCount):
                        seg = h.segment(s_idx)
                        faces = getattr(seg, "faces", None)
                        if faces:
                            for f in faces:
                                face_refs.append(f)
                except Exception:
                    pass

            result.append(
                HoleGroupFeature(
                    group_id=f"H{idx + 1}_D{dia_mm:.2f}",
                    diameter_mm=dia_mm,
                    depth_mm=depth_mm,
                    top_z_mm=top_z,
                    bottom_z_mm=bot_z,
                    is_through=is_through,
                    count=grp.count,
                    centers_mm=centers,
                    face_refs=face_refs,
                )
            )
        return result if result else None
    except Exception:
        return None


def analyze_fusion_setup(app: Any, setup: Any) -> PartFeatures:
    """Analyze the active Fusion CAM Setup and return structured PartFeatures."""
    if not HAS_FUSION:
        raise RuntimeError("analyze_fusion_setup requires Autodesk Fusion.")

    unit_system = detect_document_unit_system(app)
    inv_mat = _get_wcs_inv_matrix(setup)
    bodies = _collect_setup_bodies(setup)
    notes: List[str] = []

    if not bodies:
        notes.append("No solid model bodies found in the selected Setup.")
        return PartFeatures(setup_name=setup.name, unit_system=unit_system, notes=notes)

    # 1. Compute combined model bounding box in Setup WCS (mm)
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for body in bodies:
        bmin, bmax = _bbox_in_wcs_mm(body.boundingBox, inv_mat)
        min_x = min(min_x, bmin[0])
        min_y = min(min_y, bmin[1])
        min_z = min(min_z, bmin[2])
        max_x = max(max_x, bmax[0])
        max_y = max(max_y, bmax[1])
        max_z = max(max_z, bmax[2])

    part_size_mm = [max(0.1, max_x - min_x), max(0.1, max_y - min_y), max(0.1, max_z - min_z)]
    model_top_z_mm = max_z
    model_bottom_z_mm = min_z

    # 2. Estimate stock bounding box & top allowance
    stock_size_mm = list(part_size_mm)
    stock_top_z_mm = model_top_z_mm
    try:
        # Read Setup stock parameters if available
        p_sx = setup.parameters.itemByName("job_stockInfoDimensionX")
        p_sy = setup.parameters.itemByName("job_stockInfoDimensionY")
        p_sz = setup.parameters.itemByName("job_stockInfoDimensionZ")
        if p_sx and p_sy and p_sz:
            stock_size_mm = [
                float(p_sx.value.value) * CM_TO_MM,
                float(p_sy.value.value) * CM_TO_MM,
                float(p_sz.value.value) * CM_TO_MM,
            ]
        p_top = setup.parameters.itemByName("job_stockOffsetTop")
        if p_top and hasattr(p_top.value, "value"):
            stock_top_z_mm = model_top_z_mm + max(0.0, float(p_top.value.value) * CM_TO_MM)
        elif stock_size_mm[2] > part_size_mm[2] + 0.05:
            # Split extra Z stock if offset param wasn't present
            stock_top_z_mm = model_top_z_mm + (stock_size_mm[2] - part_size_mm[2]) * 0.5
    except Exception:
        pass

    stock_top_allowance_mm = max(0.0, stock_top_z_mm - model_top_z_mm)
    max_machining_depth_mm = max(0.5, stock_top_z_mm - model_bottom_z_mm)

    # 3. Traverse B-Rep faces to detect flats, pockets, corner fillets, holes, 3D surfaces, chamfers
    top_planar_faces: List[Any] = []
    pocket_floor_faces: List[Any] = []
    pockets: List[PocketFeature] = []
    surface_3d_faces: List[Any] = []
    chamfer_edges: List[Any] = []
    chamfer_count = 0
    has_vertical_walls = False
    internal_fillet_radii: List[float] = []
    brep_holes_raw: List[Dict[str, Any]] = []

    pocket_idx = 0
    for body in bodies:
        for face in body.faces:
            geom = face.geometry
            gtype = geom.objectType
            nx, ny, nz = _face_normal_at_center(face, inv_mat)
            fmin, fmax = _bbox_in_wcs_mm(face.boundingBox, inv_mat)
            area_mm2 = float(face.area) * CM2_TO_MM2

            if gtype == adsk.core.Plane.classType():
                if nz > 0.985:
                    # Upward-facing horizontal plane
                    face_z = (fmin[2] + fmax[2]) * 0.5
                    if abs(face_z - model_top_z_mm) <= 0.15:
                        top_planar_faces.append(face)
                    else:
                        depth = max(0.1, model_top_z_mm - face_z)
                        width_est = min(max(0.5, fmax[0] - fmin[0]), max(0.5, fmax[1] - fmin[1]))
                        if area_mm2 >= 4.0 and depth >= 0.2:
                            pocket_idx += 1
                            pocket_floor_faces.append(face)
                            pockets.append(
                                PocketFeature(
                                    pocket_id=f"P{pocket_idx}",
                                    floor_z_mm=face_z,
                                    depth_mm=depth,
                                    area_mm2=area_mm2,
                                    width_estimate_mm=width_est,
                                    min_corner_radius_mm=0.0,
                                    face_refs=[face],
                                )
                            )
                elif abs(nz) < 0.05:
                    has_vertical_walls = True
                elif 0.55 <= nz <= 0.85:
                    # Potential planar chamfer vs. angled 3D slope
                    dz_mm = fmax[2] - fmin[2]
                    if dz_mm <= 3.5 and area_mm2 < 600.0:
                        chamfer_count += 1
                        try:
                            for e in face.edges:
                                chamfer_edges.append(e)
                        except Exception:
                            pass
                    else:
                        surface_3d_faces.append(face)
                elif nz > 0.05:
                    surface_3d_faces.append(face)

            elif gtype == adsk.core.Cylinder.classType():
                axis_wcs = _to_wcs_vec(geom.axis, inv_mat)
                radius_mm = float(geom.radius) * CM_TO_MM
                if abs(axis_wcs[2]) > 0.985:
                    # Vertical cylinder
                    has_vertical_walls = True
                    if _is_concave_cylinder(face, geom):
                        arc_deg = _cylinder_arc_angle_deg(face, geom)
                        depth_mm = max(0.2, fmax[2] - fmin[2])
                        if arc_deg >= 290.0 and radius_mm * 2.0 <= 60.0:
                            cx = (fmin[0] + fmax[0]) * 0.5
                            cy = (fmin[1] + fmax[1]) * 0.5
                            brep_holes_raw.append(
                                {
                                    "dia": radius_mm * 2.0,
                                    "depth": depth_mm,
                                    "top_z": fmax[2],
                                    "bot_z": fmin[2],
                                    "center": [round(cx, 3), round(cy, 3), round(fmax[2], 3)],
                                    "is_through": abs(fmin[2] - model_bottom_z_mm) < 0.6,
                                    "face": face,
                                }
                            )
                        elif 25.0 <= arc_deg < 290.0 and 0.4 <= radius_mm <= 25.0:
                            internal_fillet_radii.append(radius_mm)
                else:
                    # Non-vertical cylinder (3D fillet / horizontal bore / curved wall)
                    if nz > 0.08:
                        surface_3d_faces.append(face)

            elif gtype == adsk.core.Cone.classType():
                axis_wcs = _to_wcs_vec(geom.axis, inv_mat)
                dz_mm = fmax[2] - fmin[2]
                if abs(axis_wcs[2]) > 0.95 and dz_mm <= 3.5 and nz > 0.4:
                    chamfer_count += 1
                elif nz > 0.08:
                    surface_3d_faces.append(face)

            else:
                # Sphere, Torus, EllipticalCylinder, NurbsSurface -> 3D surface if upward-facing
                if nz > 0.05 or fmax[2] > model_bottom_z_mm + 0.5:
                    if area_mm2 >= 2.0:
                        surface_3d_faces.append(face)

    # 4. Group holes (prefer native Fusion RecognizedHoleGroup, fallback to B-Rep grouped holes)
    hole_groups = _try_native_hole_recognition(bodies, inv_mat, model_bottom_z_mm)
    if hole_groups is None:
        hole_groups = _group_brep_holes(brep_holes_raw)
        if hole_groups:
            notes.append(f"Detected {sum(g.count for g in hole_groups)} vertical hole(s) via B-Rep analysis.")
    else:
        notes.append(f"Detected {sum(g.count for g in hole_groups)} vertical hole(s) via Fusion Hole Recognition.")

    min_corner_r = min(internal_fillet_radii) if internal_fillet_radii else None
    if min_corner_r is not None:
        for p in pockets:
            p.min_corner_radius_mm = min_corner_r
        notes.append(f"Minimum internal vertical corner radius detected: R{min_corner_r:.2f} mm.")

    if stock_top_allowance_mm > 0.05:
        notes.append(f"Stock top allowance: {stock_top_allowance_mm:.2f} mm — facing recommended.")
    if surface_3d_faces:
        notes.append(f"Detected {len(surface_3d_faces)} sloped/3D curved face(s) — 3D surface finishing recommended.")

    return PartFeatures(
        setup_name=setup.name,
        unit_system=unit_system,
        stock_size_mm=stock_size_mm,
        part_size_mm=part_size_mm,
        stock_top_z_mm=stock_top_z_mm,
        model_top_z_mm=model_top_z_mm,
        model_bottom_z_mm=model_bottom_z_mm,
        stock_top_allowance_mm=stock_top_allowance_mm,
        max_machining_depth_mm=max_machining_depth_mm,
        has_flat_floors=bool(pockets or top_planar_faces),
        flat_floor_count=len(pockets) + (1 if top_planar_faces else 0),
        has_vertical_walls=has_vertical_walls,
        has_3d_surfaces=bool(surface_3d_faces),
        surface_3d_face_count=len(surface_3d_faces),
        has_chamfers=chamfer_count > 0,
        chamfer_count=chamfer_count,
        min_internal_corner_radius_mm=min_corner_r,
        pockets=pockets,
        hole_groups=hole_groups,
        top_planar_faces=top_planar_faces,
        pocket_floor_faces=pocket_floor_faces,
        chamfer_edges=chamfer_edges,
        surface_3d_faces=surface_3d_faces,
        notes=notes,
    )


def _group_brep_holes(raw_holes: List[Dict[str, Any]]) -> List[HoleGroupFeature]:
    """Group B-Rep detected cylindrical holes by (diameter, top_z, depth) within tolerance."""
    buckets: List[Dict[str, Any]] = []
    for h in raw_holes:
        matched = None
        for b in buckets:
            if (
                abs(b["dia"] - h["dia"]) <= 0.10
                and abs(b["top_z"] - h["top_z"]) <= 0.25
                and abs(b["depth"] - h["depth"]) <= 0.50
            ):
                matched = b
                break
        if matched is None:
            buckets.append(
                {
                    "dia": h["dia"],
                    "depth": h["depth"],
                    "top_z": h["top_z"],
                    "bot_z": h["bot_z"],
                    "is_through": h["is_through"],
                    "centers": [h["center"]],
                    "faces": [h["face"]],
                }
            )
        else:
            # Avoid duplicate split-cylinder faces at the same XY center
            is_same_hole = any(
                abs(c[0] - h["center"][0]) < 0.15 and abs(c[1] - h["center"][1]) < 0.15
                for c in matched["centers"]
            )
            matched["faces"].append(h["face"])
            if not is_same_hole:
                matched["centers"].append(h["center"])
            matched["depth"] = max(matched["depth"], h["depth"])
            matched["is_through"] = matched["is_through"] or h["is_through"]

    buckets.sort(key=lambda b: b["dia"])
    groups: List[HoleGroupFeature] = []
    for idx, b in enumerate(buckets, start=1):
        groups.append(
            HoleGroupFeature(
                group_id=f"H{idx}_D{b['dia']:.2f}",
                diameter_mm=b["dia"],
                depth_mm=b["depth"],
                top_z_mm=b["top_z"],
                bottom_z_mm=b["bot_z"],
                is_through=b["is_through"],
                count=len(b["centers"]),
                centers_mm=b["centers"],
                face_refs=b["faces"],
            )
        )
    return groups
