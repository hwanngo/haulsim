"""
Task B-1: Tests for build_machine_id_to_hauler_group shared helper.

These tests verify that the helper reproduces the exact filter + ordering rule
from create_model's hauler-build loop (machines.items() order, events filter,
model-name/machine-list filter).
"""
import os
import sys
import unittest

BACKEND_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
for p in (BACKEND_DIR, os.path.normpath(os.path.join(BACKEND_DIR, "..")), os.path.join(BACKEND_DIR, "scripts")):
    sys.path.insert(0, p)

import simulation_generator as sg  # noqa: E402


class TestHaulerGroupHelper(unittest.TestCase):
    def test_orders_and_filters(self):
        machines = {  # insertion order deliberately NOT sorted by id
            30: {"type_name": "CAT 793F CMD"},
            10: {"type_name": "CAT 793F CMD"},
            20: {"type_name": "CAT 793F CMD"},
        }
        mlist = {"793F": 1}  # all map to a known model
        m = sg.build_machine_id_to_hauler_group(machines, machines_with_events={10, 20, 30}, model_name_to_machine_list_id=mlist)
        # incrementing in machines.items() order (NOT sorted): 30->1, 10->2, 20->3
        self.assertEqual(m, {30: 1, 10: 2, 20: 3})

    def test_skips_filtered_machine(self):
        machines = {10: {"type_name": "CAT 793F CMD"}, 20: {"type_name": "CAT 793F CMD"}}
        mlist = {"793F": 1}
        m = sg.build_machine_id_to_hauler_group(machines, machines_with_events={10}, model_name_to_machine_list_id=mlist)
        self.assertEqual(m, {10: 1})  # 20 filtered out (no events), not assigned

    def test_no_events_filter_includes_all(self):
        """When machines_with_events=None, all machines with a known model are included."""
        machines = {5: {"type_name": "CAT 793F CMD"}, 3: {"type_name": "CAT 793F CMD"}}
        mlist = {"793F": 1}
        m = sg.build_machine_id_to_hauler_group(machines, machines_with_events=None, model_name_to_machine_list_id=mlist)
        self.assertEqual(m, {5: 1, 3: 2})

    def test_skips_machine_with_unknown_model(self):
        """A machine whose model_name is not in model_name_to_machine_list_id is skipped."""
        machines = {
            10: {"type_name": "CAT 793F CMD"},
            20: {"type_name": "UNKNOWN TRUCK X9"},
        }
        mlist = {"793F": 1}
        m = sg.build_machine_id_to_hauler_group(machines, machines_with_events={10, 20}, model_name_to_machine_list_id=mlist)
        # Machine 20 has an unrecognised type_name → extract_machine_model returns something
        # not in mlist → skipped; machine 10 gets group 1
        self.assertIn(10, m)
        self.assertNotIn(20, m)
        self.assertEqual(m[10], 1)

    def test_no_model_name_filter_includes_all_with_events(self):
        """When model_name_to_machine_list_id=None, only the events filter applies."""
        machines = {10: {"type_name": "CAT 793F CMD"}, 20: {"type_name": "OTHER MODEL"}}
        m = sg.build_machine_id_to_hauler_group(machines, machines_with_events={10, 20}, model_name_to_machine_list_id=None)
        self.assertEqual(m, {10: 1, 20: 2})

    def test_empty_machines(self):
        m = sg.build_machine_id_to_hauler_group({}, machines_with_events=None, model_name_to_machine_list_id=None)
        self.assertEqual(m, {})


if __name__ == "__main__":
    unittest.main()
