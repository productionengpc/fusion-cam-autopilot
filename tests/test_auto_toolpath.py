"""End-to-end & unit tests for AutoToolpath (including live Rust Milling Calculator tests)."""

from __future__ import annotations

import json
import os
import sys
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from atp_core.models import HoleGroupFeature, MachineProfile, PartFeatures, PlanningOptions, PocketFeature
from atp_core.planner import build_machining_plan
from atp_core.rust_client import DEFAULT_RUST_EXE, RustCalculatorClient
from atp_core.tool_library import parse_fusion_library_json


SAMPLE_FUSION_LIBRARY_JSON = json.dumps(
    {
        "data": [
            {
                "guid": "t-face-50",
                "type": "face mill",
                "unit": "millimeters",
                "description": "50mm 5FL Carbide Face Mill TiAlN",
                "BMC": "carbide",
                "post-process": {"number": 1},
                "geometry": {"DC": 50.0, "NOF": 5, "LCF": 8.0, "LB": 40.0, "OAL": 60.0},
            },
            {
                "guid": "t-flat-12",
                "type": "flat end mill",
                "unit": "millimeters",
                "description": "12mm 3FL DLC Carbide Rougher",
                "BMC": "carbide",
                "post-process": {"number": 2},
                "geometry": {"DC": 12.0, "NOF": 3, "LCF": 30.0, "LB": 38.0, "OAL": 75.0},
            },
            {
                "guid": "t-flat-6",
                "type": "flat end mill",
                "unit": "millimeters",
                "description": "6mm 4FL AlTiN Carbide Finisher",
                "BMC": "carbide",
                "post-process": {"number": 3},
                "geometry": {"DC": 6.0, "NOF": 4, "LCF": 20.0, "LB": 26.0, "OAL": 57.0},
            },
            {
                "guid": "t-ball-6",
                "type": "ball end mill",
                "unit": "millimeters",
                "description": "6mm 2FL Carbide Ball End Mill",
                "BMC": "carbide",
                "post-process": {"number": 4},
                "geometry": {"DC": 6.0, "NOF": 2, "LCF": 16.0, "LB": 24.0, "OAL": 60.0, "RE": 3.0},
            },
            {
                "guid": "t-spot-10",
                "type": "spot drill",
                "unit": "millimeters",
                "description": "10mm 90deg Spot Drill",
                "BMC": "carbide",
                "post-process": {"number": 5},
                "geometry": {"DC": 10.0, "NOF": 2, "LCF": 15.0, "LB": 25.0, "OAL": 60.0, "SIG": 90.0},
            },
            {
                "guid": "t-drill-5",
                "type": "drill",
                "unit": "millimeters",
                "description": "5.0mm TiN Cobalt Twist Drill",
                "BMC": "cobalt",
                "post-process": {"number": 6},
                "geometry": {"DC": 5.0, "NOF": 2, "LCF": 45.0, "LB": 55.0, "OAL": 86.0, "SIG": 135.0},
            },
            {
                "guid": "t-chamfer-8",
                "type": "chamfer mill",
                "unit": "millimeters",
                "description": "8mm 90deg Chamfer Mill",
                "BMC": "carbide",
                "post-process": {"number": 7},
                "geometry": {"DC": 8.0, "NOF": 4, "LCF": 10.0, "LB": 22.0, "OAL": 60.0, "SIG": 90.0},
            },
            {
                "guid": "t-imp-quarter",
                "type": "flat end mill",
                "unit": "inches",
                "description": "1/4 in 3FL Uncoated Carbide",
                "BMC": "carbide",
                "post-process": {"number": 8},
                "geometry": {"DC": 0.25, "NOF": 3, "LCF": 0.75, "LB": 1.0, "OAL": 2.5},
            },
        ]
    }
)


class TestAutoToolpath(unittest.TestCase):
    rust_client: RustCalculatorClient

    @classmethod
    def setUpClass(cls) -> None:
        cls.rust_client = RustCalculatorClient(
            exe_path=DEFAULT_RUST_EXE,
            host="127.0.0.1",
            preferred_ports=[18089, 18090],
            auto_start=True,
            timeout_sec=4.0,
        )
        ok, msg = cls.rust_client.ensure_connected()
        if not ok:
            raise unittest.SkipTest(f"Rust calculator unavailable: {msg}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.rust_client.shutdown()

    def test_01_parse_metric_and_imperial_fusion_tools(self) -> None:
        tools = parse_fusion_library_json(SAMPLE_FUSION_LIBRARY_JSON, library_name="ShopLib")
        self.assertEqual(len(tools), 8)

        by_id = {t.tool_id: t for t in tools}
        self.assertEqual(by_id["t-face-50"].tool_type, "face_mill")
        self.assertEqual(by_id["t-face-50"].coating, "tialn")
        self.assertEqual(by_id["t-flat-12"].coating, "dlc")
        self.assertEqual(by_id["t-flat-6"].coating, "altin")
        self.assertEqual(by_id["t-drill-5"].tool_material, "cobalt")
        self.assertEqual(by_id["t-drill-5"].coating, "tin")
        # 1/4 inch converted to 6.35 mm
        self.assertAlmostEqual(by_id["t-imp-quarter"].diameter_mm, 6.35, places=3)

    def test_02_rust_materials_loaded_live(self) -> None:
        mats = self.rust_client.get_materials()
        keys = {m["key"] for m in mats}
        self.assertIn("alu", keys)
        self.assertIn("mildSteel", keys)
        self.assertIn("stainless", keys)
        self.assertIn("titanium", keys)

    def test_03_full_automated_plan_aluminum_3axis_part(self) -> None:
        tools = parse_fusion_library_json(SAMPLE_FUSION_LIBRARY_JSON, library_name="ShopLib")
        features = PartFeatures(
            setup_name="Setup1",
            unit_system="metric",
            stock_size_mm=[120.0, 90.0, 26.5],
            part_size_mm=[116.0, 86.0, 25.0],
            stock_top_z_mm=1.5,
            model_top_z_mm=0.0,
            model_bottom_z_mm=-25.0,
            stock_top_allowance_mm=1.5,
            max_machining_depth_mm=26.5,
            has_flat_floors=True,
            flat_floor_count=3,
            has_vertical_walls=True,
            has_3d_surfaces=True,
            surface_3d_face_count=4,
            has_chamfers=True,
            chamfer_count=8,
            min_internal_corner_radius_mm=3.5,  # Requires <= 6.72mm tool for rest/finish!
            pockets=[
                PocketFeature(
                    pocket_id="P1",
                    floor_z_mm=-12.0,
                    depth_mm=12.0,
                    area_mm2=1400.0,
                    width_estimate_mm=24.0,
                    min_corner_radius_mm=3.5,
                )
            ],
            hole_groups=[
                # Exact match for 5.0mm drill
                HoleGroupFeature(
                    group_id="H1_D5.00",
                    diameter_mm=5.0,
                    depth_mm=20.0,
                    top_z_mm=0.0,
                    bottom_z_mm=-20.0,
                    is_through=False,
                    count=4,
                ),
                # No 10mm drill in library -> must automatically choose Helical Bore with 6mm end mill!
                HoleGroupFeature(
                    group_id="H2_D10.00",
                    diameter_mm=10.0,
                    depth_mm=15.0,
                    top_z_mm=0.0,
                    bottom_z_mm=-15.0,
                    is_through=True,
                    count=2,
                ),
            ],
        )

        options = PlanningOptions(
            material="alu",
            aggressiveness_pct=55.0,
            machine=MachineProfile(max_rpm=10000.0, spindle_hp=3.0, max_feed_xy_mmpm=7620.0),
        )

        plan = build_machining_plan(features, tools, options, self.rust_client)
        roles = [op.role for op in plan.operations]

        self.assertIn("facing", roles)
        self.assertIn("roughing", roles)
        self.assertIn("rest_roughing", roles)
        self.assertIn("flat_finishing", roles)
        self.assertIn("wall_finishing", roles)
        self.assertIn("surface_finishing", roles)
        self.assertIn("spot_drilling", roles)
        self.assertIn("drilling", roles)
        self.assertIn("helical_boring", roles)
        self.assertIn("chamfering", roles)

        # Verify specific tool choices & Rust physics outputs
        by_role = {op.role: op for op in plan.operations}
        self.assertEqual(by_role["facing"].tool.tool_id, "t-face-50")
        self.assertEqual(by_role["roughing"].tool.tool_id, "t-flat-12")
        # Rest rougher must be smaller than 12mm and fit R3.5 corner
        self.assertLessEqual(by_role["rest_roughing"].tool.diameter_mm, 7.0)
        self.assertEqual(by_role["surface_finishing"].tool.tool_id, "t-ball-6")
        self.assertEqual(by_role["drilling"].tool.tool_id, "t-drill-5")
        self.assertEqual(by_role["drilling"].params.cycle_type, "G73")  # 20mm / 5mm = 4xD -> G73!
        # 1/4" (6.35mm) 3-flute carbide is ideal for helical-boring a 10mm hole in Aluminum (63.5% ratio + 3FL chip clearance)
        self.assertEqual(by_role["helical_boring"].tool.tool_id, "t-imp-quarter")
        self.assertEqual(by_role["chamfering"].tool.tool_id, "t-chamfer-8")

        # All operations must have valid Rust-calculated RPM & feed
        for op in plan.operations:
            self.assertGreater(op.params.rpm, 100.0, op.name)
            self.assertGreater(op.params.feed_cutting_mmpm, 20.0, op.name)
            self.assertLessEqual(op.params.rpm, 10000.0, op.name)
            self.assertIn("rust_api:", op.params.calculator_source)

        # Ensure full plan serializes cleanly for the Fusion HTML palette
        serialized = json.dumps(plan.to_public_dict())
        self.assertGreater(len(serialized), 500)

    def test_04_physics_auto_tuning_on_stainless_steel_small_machine(self) -> None:
        tools = parse_fusion_library_json(SAMPLE_FUSION_LIBRARY_JSON)
        rougher = next(t for t in tools if t.tool_id == "t-flat-12")
        # Small 1.5 HP spindle + aggressive request in stainless steel should trigger auto-tuning
        small_machine = MachineProfile(
            name="Small Mill",
            max_rpm=8000.0,
            spindle_hp=1.5,
            max_feed_xy_mmpm=4000.0,
            max_spindle_load_pct=80.0,
            max_rough_deflection_um=15.0,
        )
        params = self.rust_client.compute_safe_milling_params(
            material="stainless",
            role="roughing",
            tool=rougher,
            machine=small_machine,
            aggressiveness_pct=85.0,
            max_doc_limit_mm=20.0,
            enforce_tool9_ref=False,
        )
        self.assertTrue(params.auto_tuned)
        self.assertLessEqual(params.load_pct, 85)
        self.assertLessEqual(params.deflection_um, 16.0)

    def test_05_tool9_reference_enforcement(self) -> None:
        from atp_core.models import ToolSpec

        tool9 = ToolSpec(
            tool_id="tool-9",
            number=9,
            description="Tool #9: 9.48mm 4FL Carbide",
            tool_type="flat_end_mill",
            raw_type="flat end mill",
            diameter_mm=9.48,
            flutes=4,
            flute_length_mm=22.0,
            body_length_mm=32.0,
            overall_length_mm=62.0,
            tool_material="carbide",
            coating="uncoated",
        )
        machine = MachineProfile(max_rpm=10000.0, spindle_hp=3.0, max_feed_xy_mmpm=7620.0)

        # Aluminum Cutting (50% WOC -> no chip thinning): exact 3,000 RPM, 840 mm/min
        alu_cut = self.rust_client.compute_safe_milling_params(
            material="alu",
            role="flat_finishing",
            tool=tool9,
            machine=machine,
            aggressiveness_pct=55.0,
            override_woc_pct=0.50,
            enforce_tool9_ref=True,
        )
        self.assertEqual(alu_cut.ref_tag, "Tool #9 Ref")
        self.assertAlmostEqual(alu_cut.rpm, 3000.0, delta=5.0)
        self.assertAlmostEqual(alu_cut.feed_cutting_mmpm, 840.0, delta=15.0)

        # Aluminum Contouring: exact 2,200 RPM
        alu_cont = self.rust_client.compute_safe_milling_params(
            material="alu",
            role="wall_finishing",
            tool=tool9,
            machine=machine,
            aggressiveness_pct=55.0,
            enforce_tool9_ref=True,
        )
        self.assertAlmostEqual(alu_cont.rpm, 2200.0, delta=5.0)

        # Mild Steel Contouring: exact 1,300 RPM
        steel_cont = self.rust_client.compute_safe_milling_params(
            material="mildSteel",
            role="wall_finishing",
            tool=tool9,
            machine=machine,
            aggressiveness_pct=55.0,
            enforce_tool9_ref=True,
        )
        self.assertAlmostEqual(steel_cont.rpm, 1300.0, delta=5.0)

    def test_06_flood_only_coolant_and_fixture_depth_limit(self) -> None:
        tools = parse_fusion_library_json(SAMPLE_FUSION_LIBRARY_JSON, library_name="ShopLib")
        features = PartFeatures(
            setup_name="ViseSetup",
            unit_system="metric",
            stock_size_mm=[100.0, 80.0, 26.0],
            part_size_mm=[96.0, 76.0, 25.0],
            stock_top_z_mm=1.0,
            model_top_z_mm=0.0,
            model_bottom_z_mm=-25.0,
            stock_top_allowance_mm=1.0,
            max_machining_depth_mm=26.0,
            has_flat_floors=True,
            flat_floor_count=2,
            has_vertical_walls=True,
            hole_groups=[
                HoleGroupFeature(
                    group_id="H_THRU",
                    diameter_mm=5.0,
                    depth_mm=25.0,
                    top_z_mm=0.0,
                    bottom_z_mm=-25.0,
                    is_through=True,
                    count=2,
                )
            ],
        )
        options = PlanningOptions(
            material="alu",
            enforce_tool9_ref=True,
            max_cut_depth_mm=12.0,
            depth_limit_ref="stock_top",
            machine=MachineProfile(coolant_mode="flood_only"),
        )
        plan = build_machining_plan(features, tools, options, self.rust_client)

        # Tormach 1100MX flood_only: NO operation may ever request mist
        for op in plan.operations:
            self.assertEqual(op.params.coolant, "flood", f"{op.name} had coolant {op.params.coolant}")

        # Fixture Z limit: stock_top (1.0) - 12.0 = -11.0 mm -> hole from 0.0 must clamp to 11.0 mm and NOT break through!
        self.assertEqual(plan.max_cut_depth_mm, 12.0)
        drill_op = next(op for op in plan.operations if op.role == "drilling")
        self.assertIsNotNone(drill_op.target_hole_group)
        self.assertAlmostEqual(drill_op.target_hole_group.depth_mm, 11.0, delta=0.1)
        self.assertFalse(drill_op.target_hole_group.is_through)

    def test_07_broken_tool_filter_and_taper_half_angle(self) -> None:
        raw = json.dumps(
            {
                "data": [
                    {
                        "guid": "broken-1",
                        "type": "flat end mill",
                        "unit": "millimeters",
                        "description": "9.48 broken flute",
                        "BMC": "carbide",
                        "post-process": {"number": 53},
                        "geometry": {"DC": 9.48, "NOF": 4, "LCF": 29.0, "LB": 32.0, "OAL": 62.0},
                    },
                    {
                        "guid": "boring-bar-1",
                        "type": "boring bar",
                        "unit": "millimeters",
                        "description": "10mm Boring Bar",
                        "BMC": "carbide",
                        "post-process": {"number": 1},
                        "geometry": {"DC": 10.0, "NOF": 1, "LCF": 20.0, "LB": 50.0, "OAL": 80.0},
                    },
                    {
                        "guid": "chamfer-ta45",
                        "type": "chamfer mill",
                        "unit": "millimeters",
                        "description": "6mm x 45 Engraving Tool",
                        "BMC": "carbide",
                        "post-process": {"number": 102},
                        "geometry": {"DC": 6.3, "NOF": 2, "LCF": 9.0, "LB": 28.0, "OAL": 50.0, "TA": 45.0},
                    },
                ]
            }
        )
        tools = parse_fusion_library_json(raw)
        by_id = {t.tool_id: t for t in tools}
        self.assertEqual(by_id["broken-1"].tool_type, "other")
        self.assertEqual(by_id["boring-bar-1"].tool_type, "other")
        self.assertEqual(by_id["chamfer-ta45"].tool_type, "chamfer_mill")
        # TA=45 half-taper angle -> 90 deg included angle
        self.assertAlmostEqual(by_id["chamfer-ta45"].tip_angle_deg, 90.0, places=1)

    def test_08_feature_immutability_and_all_10_materials(self) -> None:
        tools = parse_fusion_library_json(SAMPLE_FUSION_LIBRARY_JSON, library_name="ShopLib")
        orig_features = PartFeatures(
            setup_name="SetupImmut",
            unit_system="metric",
            stock_size_mm=[100.0, 80.0, 26.0],
            part_size_mm=[96.0, 76.0, 25.0],
            stock_top_z_mm=1.0,
            model_top_z_mm=0.0,
            model_bottom_z_mm=-25.0,
            stock_top_allowance_mm=1.0,
            max_machining_depth_mm=26.0,
            has_flat_floors=True,
            flat_floor_count=1,
            has_vertical_walls=True,
        )
        plan = build_machining_plan(
            orig_features,
            tools,
            PlanningOptions(material="alu", max_cut_depth_mm=10.0, depth_limit_ref="stock_top"),
            self.rust_client,
        )
        # Caller's PartFeatures must NOT be mutated
        self.assertAlmostEqual(orig_features.max_machining_depth_mm, 26.0, places=2)
        self.assertAlmostEqual(plan.features.max_machining_depth_mm, 10.0, places=2)

        # Verify all 10 Rust materials produce valid Tool #9 Ref / Scaled plans
        for mat_key in ("alu", "mildSteel", "toolSteel", "stainless", "brass", "delrin", "titanium", "hardenedSteel", "wood", "inconel"):
            p = build_machining_plan(
                orig_features,
                tools,
                PlanningOptions(material=mat_key, enforce_tool9_ref=True, enable_holes=False, enable_chamfer=False),
                self.rust_client,
            )
            self.assertGreaterEqual(len(p.operations), 2, f"Material {mat_key} produced too few ops")
            for op in p.operations:
                self.assertGreater(op.params.rpm, 100.0, f"{mat_key} {op.name}")
                self.assertGreater(op.params.feed_cutting_mmpm, 10.0, f"{mat_key} {op.name}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
