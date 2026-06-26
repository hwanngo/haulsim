"""Tests for reference-data (materials.json) activation in simulation_generator."""
import os
import sys
import unittest

BACKEND_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND_DIR)
sys.path.insert(0, os.path.normpath(os.path.join(BACKEND_DIR, "..")))
sys.path.insert(0, os.path.join(BACKEND_DIR, "scripts"))

import simulation_generator as sg  # noqa: E402


class TestMaterialsLoader(unittest.TestCase):
    def test_load_materials_returns_five_materials(self):
        materials = sg.load_materials()
        names = {m["name"] for m in materials.get("materials", [])}
        self.assertEqual(
            names,
            {"copper_ore", "iron_ore", "gold_ore", "coal", "overburden"},
        )

    def test_load_materials_missing_file_returns_empty(self):
        result = sg.load_materials("/nonexistent/materials.json")
        self.assertEqual(result, {})


class TestDensityResolution(unittest.TestCase):
    def test_default_material_is_copper_ore(self):
        self.assertEqual(sg.DEFAULT_MATERIAL, "copper_ore")

    def test_copper_ore_loose_density_kg_m3(self):
        # 1.6 t/m3 * 1000 = 1600.0 kg/m3 (NOT 1.6, NOT t/m3)
        self.assertEqual(sg.resolve_material_density("copper_ore"), 1600.0)

    def test_iron_ore_override_density(self):
        self.assertEqual(sg.resolve_material_density("iron_ore"), 2100.0)

    def test_case_insensitive_lookup(self):
        self.assertEqual(sg.resolve_material_density("COPPER_ORE"), 1600.0)

    def test_unknown_material_falls_back_to_default_constant(self):
        self.assertEqual(
            sg.resolve_material_density("unobtainium"),
            sg.DEFAULT_MATERIAL_DENSITY,
        )

    def test_missing_loose_density_field_falls_back(self):
        materials = {"materials": [{"name": "weird"}]}  # no loose_density_tpm3
        self.assertEqual(
            sg.resolve_material_density("weird", materials),
            sg.DEFAULT_MATERIAL_DENSITY,
        )


class TestMaterialValidation(unittest.TestCase):
    def test_known_material_returns_canonical_name(self):
        materials = sg.load_materials()
        self.assertEqual(sg.validate_material_name("copper_ore", materials), "copper_ore")

    def test_unknown_material_raises_with_valid_list(self):
        materials = sg.load_materials()
        with self.assertRaises(ValueError) as ctx:
            sg.validate_material_name("unobtainium", materials)
        self.assertIn("copper_ore", str(ctx.exception))


class TestCatalogHelpers(unittest.TestCase):
    def test_catalog_key_embeds_int_density(self):
        self.assertEqual(sg.material_catalog_key("copper_ore", 1600.0), "copper_ore_1600")

    def test_build_material_properties_single_entry(self):
        catalog = sg.build_material_properties("copper_ore", 1600.0)
        self.assertEqual(list(catalog.keys()), ["copper_ore_1600"])
        entry = catalog["copper_ore_1600"]
        self.assertEqual(entry["material"], "copper_ore")
        self.assertEqual(entry["density"], 1600.0)
        self.assertEqual(entry["id"], 1)


class TestDesInputsCoherence(unittest.TestCase):
    """Referential integrity across material_properties, zone refs, schedule items."""

    def _minimal_model(self):
        return {
            "nodes": [], "roads": [],
            "load_zones": [{"id": 1, "name": "LZ1"}],
            "dump_zones": [{"id": 1, "name": "DZ1"}],
        }

    def test_catalog_single_entry_for_chosen_material(self):
        des = sg.create_des_inputs(
            self._minimal_model(), machines={}, site_name="S",
            material="copper_ore", density=1600.0,
        )
        catalog = des["material_properties"]
        self.assertEqual(list(catalog.keys()), ["copper_ore_1600"])
        self.assertNotIn("Waste_1800", catalog)

    def test_load_zone_refs_resolve_to_catalog_key(self):
        des = sg.create_des_inputs(
            self._minimal_model(), machines={}, site_name="S",
            material="copper_ore", density=1600.0,
        )
        catalog_keys = set(des["material_properties"].keys())
        # locate load zones wherever they live in des_inputs and assert refs valid
        refs = _collect_zone_material_refs(des)
        self.assertTrue(refs, "expected at least one load-zone material ref")
        for ref in refs:
            self.assertIn(ref, catalog_keys)


def _collect_zone_material_refs(des):
    """Walk des_inputs for load-zone 'material' ref lists."""
    found = []
    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("material"), list):
                found.extend(o["material"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(des)
    return found


if __name__ == "__main__":
    unittest.main()
