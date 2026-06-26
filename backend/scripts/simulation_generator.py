"""
Generate All Simulation Data

Creates both model and simulation files from database telemetry:
1. Model file (nodes, roads, zones) - for road network visualization
2. DES Inputs file - for simulation engine configuration
3. Events Ledger file - for animation playback

Usage:
    python scripts/simulation_generator.py                           # Use config.json
    python scripts/simulation_generator.py --config custom.json      # Use custom config
    python scripts/simulation_generator.py --site "BhpEscondida"     # Override site from CLI
    python scripts/simulation_generator.py --list-sites              # List available sites

Config file (config.json) contains all configurable parameters.
CLI arguments override config file values.
"""

import argparse
import copy
import gzip
import json
import os
import re
import sys

import msgspec
import numpy as np
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Optional, Tuple, Any, Set
from collections import deque, defaultdict
import math

# Add webapp directory to path for imports
# backend/scripts/simulation_generator.py -> backend/ -> webapp/
backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
webapp_root = os.path.dirname(backend_dir)
sys.path.insert(0, webapp_root)

import duckdb

try:
    from tqdm import tqdm
    TQDM_AVAILABLE = True
except ImportError:
    TQDM_AVAILABLE = False
    def tqdm(iterable, desc=None, total=None, disable=False):
        return iterable

from backend.core.db_config import DB_CONFIG, DUCKDB_PATH, OUTPUT_PATH, REFERENCE_DATA_PATH
from backend.simulation_analysis import GPSToEventsConverter

try:
    from openpyxl import Workbook
    OPENPYXL_AVAILABLE = True
except ImportError:
    OPENPYXL_AVAILABLE = False


from backend.scripts.simgen.constants import *  # noqa: F401, F403
from backend.scripts.simgen.loaders import *  # noqa: F401, F403


from backend.scripts.simgen.db import *  # noqa: F401, F403


# =============================================================================
# Model Generation Functions
# =============================================================================

from backend.scripts.simgen.geometry import *  # noqa: F401, F403


from backend.scripts.simgen.roads import *  # noqa: F401, F403


def create_roads_from_trajectories(
    telemetry_data: List[Tuple],
    simplify_epsilon: float = 10.0,
    min_segment_distance: float = 15.0,
    max_node_distance: float = 500.0,
    coordinates_in_meters: bool = False,
) -> Tuple[List[Dict], List[Dict]]:
    """
    Create road network from actual vehicle trajectories.

    This ensures nodes and roads follow the actual path of vehicles,
    maintaining correct sequence order for animation playback.

    Args:
        telemetry_data: Sorted telemetry data (by machine, cycle, segment, interval)
        simplify_epsilon: Douglas-Peucker simplification threshold (meters)
        min_segment_distance: Minimum distance between nodes (meters)
        max_node_distance: Maximum allowed distance between consecutive nodes (meters).
                          Trajectories are split at gaps exceeding this threshold.
        coordinates_in_meters: If True, coordinates are already in meters (for imported data).
                              If False, coordinates are in millimeters (for database data).

    Returns:
        Tuple of (nodes list, roads list)
    """
    if not telemetry_data:
        return [], []

    print(f"    Creating roads from trajectories (epsilon={simplify_epsilon}m)...")

    # Group telemetry by machine
    machine_trajectories = {}
    for row in telemetry_data:
        machine_id = row[0]
        # Convert coordinates based on source
        if coordinates_in_meters:
            # Coordinates already in meters (imported data)
            coord = (
                round(float(row[4]), 3),
                round(float(row[5]), 3),
                round(float(row[6]), 3),
            )
        else:
            # Coordinates in millimeters (database data) - convert to meters
            coord = convert_coordinates(row[4], row[5], row[6])

        if machine_id not in machine_trajectories:
            machine_trajectories[machine_id] = []
        machine_trajectories[machine_id].append(coord)

    # H1 magnitude safety: in "meters" mode, flag implausibly large coordinates
    # (a sign that millimetre data was mislabelled and would be 1000x off).
    if coordinates_in_meters and machine_trajectories:
        max_abs_coord = max(
            max(abs(c[0]), abs(c[1]))
            for traj in machine_trajectories.values()
            for c in traj
        )
        if max_abs_coord > MAX_REASONABLE_COORD_M:
            _warn_coordinate_magnitude(max_abs_coord)

    print(f"    Found {len(machine_trajectories)} machine trajectories")

    # Split trajectories at distance gaps exceeding max_node_distance
    # This prevents connecting unrelated trajectory segments (e.g., different cycles)
    split_trajectories = []
    total_splits = 0
    for machine_id, trajectory in machine_trajectories.items():
        current_segment = [trajectory[0]]
        for i in range(1, len(trajectory)):
            dist = calculate_distance(trajectory[i - 1], trajectory[i])
            if dist > max_node_distance:
                # Gap detected - finish current segment and start new one
                if len(current_segment) >= 2:
                    split_trajectories.append(current_segment)
                total_splits += 1
                current_segment = [trajectory[i]]
            else:
                current_segment.append(trajectory[i])
        if len(current_segment) >= 2:
            split_trajectories.append(current_segment)

    if total_splits > 0:
        print(f"    Split trajectories at {total_splits} gaps > {max_node_distance}m "
              f"({len(machine_trajectories)} machines -> {len(split_trajectories)} segments)")

    # Create unified node map (avoid duplicate nodes at same location)
    all_nodes = []
    node_id = 1
    # Spatial-hash grid (H7): cell key -> list of (x, y, node_id).
    # Cell size == tolerance, so any node within `tolerance` of a point lies in
    # the point's own cell or one of the 8 neighbours. This replaces the old
    # O(points x nodes) linear scan with an O(points) lookup while preserving
    # merge behavior within tolerance.
    node_grid = defaultdict(list)  # (cell_x, cell_y) -> [(x, y, node_id), ...]

    def get_or_create_node(coord: Tuple[float, float, float],
                           tolerance: float = NODE_MERGE_TOLERANCE_M) -> int:
        nonlocal node_id
        x, y, z = coord

        # Check the 9 neighbouring cells for an existing node within tolerance.
        cell_x = round(x / tolerance)
        cell_y = round(y / tolerance)
        tol_sq = tolerance * tolerance
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for (nx, ny, nid) in node_grid[(cell_x + dx, cell_y + dy)]:
                    if (x - nx) ** 2 + (y - ny) ** 2 < tol_sq:
                        return nid

        # Create new node
        new_node = {
            "id": node_id,
            "name": f"Node_{node_id}",
            "coords": [x, y, z],
            "speed_limit": 40.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        }
        all_nodes.append(new_node)
        node_grid[(cell_x, cell_y)].append((x, y, node_id))
        node_id += 1
        return new_node["id"]

    # Create roads from split trajectory segments
    roads_list = []
    road_id = 1

    traj_iter = split_trajectories
    if TQDM_AVAILABLE:
        traj_iter = tqdm(split_trajectories, desc="    Building roads", unit="segment")

    for trajectory in traj_iter:
        if len(trajectory) < 2:
            continue

        # Simplify trajectory using Douglas-Peucker
        simplified = douglas_peucker(trajectory, simplify_epsilon)

        if len(simplified) < 2:
            continue

        # Further filter by minimum segment distance
        filtered_points = [simplified[0]]
        for point in simplified[1:]:
            if calculate_distance(filtered_points[-1], point) >= min_segment_distance:
                filtered_points.append(point)

        # Ensure last point is included
        if len(filtered_points) >= 1 and filtered_points[-1] != simplified[-1]:
            if calculate_distance(filtered_points[-1], simplified[-1]) >= min_segment_distance / 2:
                filtered_points.append(simplified[-1])

        if len(filtered_points) < 2:
            continue

        # Safety net: split at any remaining gaps > max_node_distance after simplification
        road_segments = []
        current_segment_points = [filtered_points[0]]
        for point in filtered_points[1:]:
            if calculate_distance(current_segment_points[-1], point) > max_node_distance:
                if len(current_segment_points) >= 2:
                    road_segments.append(current_segment_points)
                current_segment_points = [point]
            else:
                current_segment_points.append(point)
        if len(current_segment_points) >= 2:
            road_segments.append(current_segment_points)

        # Create roads from each valid segment
        for segment_points in road_segments:
            road_node_ids = []
            for point in segment_points:
                nid = get_or_create_node(point)
                # Avoid consecutive duplicates
                if not road_node_ids or road_node_ids[-1] != nid:
                    road_node_ids.append(nid)

            if len(road_node_ids) >= 2:
                road = {
                    "id": road_id,
                    "name": f"Road_{road_id}",
                    "nodes": road_node_ids,
                    "is_generated": False,
                    "ways_num": 2,
                    "lanes_num": 1,
                    "banking": "",
                    "lane_width": "",
                    "speed_limit": "",
                    "rolling_resistance": "",
                    "traction_coefficient": "",
                    "offset": 0,
                }
                roads_list.append(road)
                road_id += 1

    print(f"    Created {len(all_nodes)} nodes and {len(roads_list)} roads from trajectories")

    # Cleanup: Remove unused nodes (nodes not referenced by any road)
    used_node_ids = set()
    for road in roads_list:
        used_node_ids.update(road["nodes"])

    original_node_count = len(all_nodes)
    all_nodes = [node for node in all_nodes if node["id"] in used_node_ids]

    if len(all_nodes) < original_node_count:
        print(f"    Cleaned up {original_node_count - len(all_nodes)} unused nodes")

    return all_nodes, roads_list


from backend.scripts.simgen.zones import *  # noqa: F401, F403
from backend.scripts.simgen.routes import *  # noqa: F401, F403
from backend.scripts.simgen.operations import *  # noqa: F401, F403
from backend.scripts.simgen.model import *  # noqa: F401, F403
from backend.scripts.simgen.specs import *  # noqa: F401, F403

# =============================================================================
# DES Inputs Generation Functions
# =============================================================================

def _create_des_operations(
    des_routes: List[Dict],
    des_load_zones: List[Dict],
    des_dump_zones: List[Dict],
    haulers: List[Dict] = None,
    model_load_zones: List[Dict] = None,
    model_dump_zones: List[Dict] = None,
    telemetry_data: List[Tuple] = None,
    coordinates_in_meters: bool = False,
    machine_id_to_hauler_group: Dict[int, int] = None,
    model_routes: List[Dict] = None,
    material: str = DEFAULT_MATERIAL,
    density: float = DEFAULT_MATERIAL_DENSITY,
) -> Dict:
    """
    Create operations structure for DES inputs.

    If telemetry_data is provided, analyzes actual hauler trips to determine
    which haulers traveled between which zones.

    Args:
        des_routes: List of DES route dictionaries (with start_zone/end_zone format)
        des_load_zones: List of DES load zone dictionaries
        des_dump_zones: List of DES dump zone dictionaries
        haulers: Optional list of hauler dictionaries
        model_load_zones: Model load zones with detected_location (for trip analysis)
        model_dump_zones: Model dump zones with detected_location (for trip analysis)
        telemetry_data: Optional telemetry data for actual trip analysis
        coordinates_in_meters: Whether telemetry coordinates are in meters
        machine_id_to_hauler_group: Mapping of machine_id to hauler group_id
        model_routes: Model routes for route matching in material schedule

    Returns:
        Operations dictionary with material_schedules
    """
    # Try to analyze actual trips from telemetry data first
    material_data = []

    if telemetry_data and model_load_zones and model_dump_zones:
        trips_by_machine = analyze_hauler_trips_from_telemetry(
            telemetry_data, model_load_zones, model_dump_zones, coordinates_in_meters
        )
        if trips_by_machine:
            material_data = create_material_schedule_from_trips(
                trips_by_machine,
                routes=model_routes,
                haulers=haulers,
                machine_id_to_hauler_group=machine_id_to_hauler_group,
                load_zones=model_load_zones,
                dump_zones=model_dump_zones,
                default_material=material,
                default_density=density,
            )

    # Fallback: generate from DES routes
    if not material_data:
        # Build zone name lookups
        lz_lookup = {z["id"]: z.get("name", f"Load zone {z['id']}") for z in des_load_zones}
        dz_lookup = {z["id"]: z.get("name", f"Dump zone {z['id']}") for z in des_dump_zones}

        # Count haulers per route if available
        haulers_per_route = {}
        if haulers:
            for hauler in haulers:
                route_id = hauler.get("initial_conditions", {}).get("route_id")
                if route_id is not None:
                    haulers_per_route[route_id] = haulers_per_route.get(route_id, 0) + hauler.get("number_of_haulers", 1)

        # Default haulers per route
        total_haulers = sum(haulers_per_route.values()) if haulers_per_route else len(des_routes) * 4
        default_haulers = max(1, total_haulers // len(des_routes)) if des_routes else 4

        for idx, route in enumerate(des_routes, start=1):
            # Extract zone IDs from DES route format
            lz_id = route.get("start_zone", {}).get("id")
            dz_id = route.get("end_zone", {}).get("id")

            lz_name = lz_lookup.get(lz_id, f"Load zone {lz_id}")
            dz_name = dz_lookup.get(dz_id, f"Dump zone {dz_id}")
            route_name = route.get("name", "")

            # Get hauler count for this route
            num_haulers = haulers_per_route.get(route.get("id"), default_haulers)

            item = {
                "id": idx,
                "load_zone": lz_name,
                "dump_zone": dz_name,
                "route": route_name,
                "auto_generate_route": True,
                "material": material,
                "density": density,
                "num_of_hauler": num_haulers,
                "assigned_machine_type": "Hauler",
                "multiple_routes": False,
                "hauler_group_id": 1,
            }
            material_data.append(item)

    return {
        "material_schedules": {
            "selected_material": 1,
            "all_material_schedule": [
                {
                    "id": 1,
                    "name": "Material Schedule 1",
                    "hauler_assignment": {"scheduling_method": "grouped_assignment"},
                    "mixed_fleet_based_initial_assignment": False,
                    "data": material_data,
                }
            ],
        },
        "operational_delays": {
            "haulers": [],
            "trolleys": [],
            "load_zones": [],
            "dump_zones": [],
        },
    }


def create_des_inputs(
    model: Dict,
    machines: Dict[int, Dict],
    site_name: str,
    sim_time: int = 480,
    machines_with_events: Optional[Set[int]] = None,
    machine_templates: Optional[Dict[str, Any]] = None,
    telemetry_data: Optional[List[Tuple]] = None,
    coordinates_in_meters: bool = False,
    material: str = DEFAULT_MATERIAL,
    density: Optional[float] = None,
) -> Dict:
    """
    Create DES Inputs structure from model and machine data.

    Args:
        model: Model dictionary with nodes, roads, zones
        machines: Machine info dictionary
        site_name: Site name
        sim_time: Simulation time in minutes
        machines_with_events: Set of machine IDs that have events data
        machine_templates: Machine templates loaded from JSON file
        telemetry_data: Optional telemetry data for actual trip analysis
        coordinates_in_meters: Whether telemetry coordinates are in meters
        material: Internal material name (e.g. "copper_ore"); must match an entry in materials.json
        density: Material loose density in kg/m³; resolved from materials.json when None

    Returns:
        DES Inputs dictionary
    """
    if density is None:
        density = resolve_material_density(material)
    _catalog_key = material_catalog_key(material, density)

    nodes = model.get("nodes", [])
    roads = model.get("roads", [])
    load_zones = model.get("load_zones", [])
    dump_zones = model.get("dump_zones", [])
    
    # Convert zones to DES format
    des_load_zones = []
    for zone in load_zones:
        des_zone = {
            "id": zone["id"],
            "name": zone["name"],
            "material": [_catalog_key],
            "terminal_zone": False,
            # L2: "spots" is unconditionally overwritten below (zone-road
            # generation) with the correct entry/spotting/exit road ids, so the
            # placeholder set here was dead. Omitted; downstream reads use .get().
        }
        des_load_zones.append(des_zone)
    
    des_dump_zones = []
    for zone in dump_zones:
        des_zone = {
            "id": zone["id"],
            "name": zone["name"],
            "terminal_zone": False,
            # L2: see load-zone note above; "spots" is overwritten downstream.
        }
        des_dump_zones.append(des_zone)
    
    # Create hauler specs and haulers list
    # Group specs by model type (machines with same type_name share one spec)
    hauler_specs = {}
    loader_specs = {}
    haulers = []
    hauler_id = 1
    uid_base = HAULER_UID_BASE
    
    # Track model types to spec IDs mapping
    model_to_spec_id = {}  # type_name -> spec_id
    spec_id = 1
    
    # Load templates from file or use defaults
    templates = machine_templates or {}
    hauler_template = templates.get("hauler_template", {})
    electric_hauler_overrides = templates.get("electric_hauler_overrides", {})
    hauler_entry_template = templates.get("hauler_entry_template", {})
    electric_hauler_entry_overrides = templates.get("electric_hauler_entry_overrides", {})
    loader_template = templates.get("loader_template", {})
    
    # Only process machines that have events data
    for machine_id, machine_info in machines.items():
        # Skip machines without events
        if machines_with_events is not None and machine_id not in machines_with_events:
            continue
        
        machine_name = machine_info.get("name", f"Hauler_{machine_id}")
        machine_type_name = machine_info.get("type_name", "CAT 793F CMD")
        
        # Determine truck type
        is_electric = "BEM" in machine_type_name or "Electric" in machine_type_name or "Battery" in machine_type_name
        
        # Create spec for this model type if not exists
        if machine_type_name not in model_to_spec_id:
            # Create new hauler spec from template
            if hauler_template:
                # Use template from file
                hauler_spec = deep_copy_dict(hauler_template)
                hauler_machine = hauler_spec.get("machine", {}).get("machine", {})
                hauler_machine["ID"] = spec_id
                hauler_machine["Model"] = machine_type_name

                # Update tires ID
                for tire in hauler_spec.get("machine", {}).get("tires", []):
                    tire["ID"] = spec_id

                # Apply electric overrides if needed
                if is_electric and electric_hauler_overrides:
                    hauler_spec = merge_dict(hauler_spec, electric_hauler_overrides)
                    # Re-apply ID after merge
                    if "machine" in hauler_spec:
                        hauler_spec["machine"]["machine"]["ID"] = spec_id
                        hauler_spec["machine"]["machine"]["Model"] = machine_type_name

                hauler_specs[str(spec_id)] = hauler_spec
            else:
                # Fallback to hardcoded defaults
                hauler_specs[str(spec_id)] = _create_default_hauler_spec(
                    spec_id, machine_type_name, is_electric
                )

            model_to_spec_id[machine_type_name] = spec_id
            spec_id += 1
        
        # Get the spec ID for this hauler's model
        hauler_model_id = model_to_spec_id[machine_type_name]
        
        # Create hauler entry from template
        if hauler_entry_template:
            hauler = deep_copy_dict(hauler_entry_template)
            hauler["id"] = hauler_id
            hauler["name"] = machine_name
            hauler["model_id"] = hauler_model_id
            hauler["machine_name"] = machine_type_name
            hauler["uid"] = uid_base + hauler_id
            hauler["initial_conditions"] = {
                "route_id": 1 if roads else None,
                "road_id": roads[0]["id"] if roads else 0,
                "node_id": nodes[0]["id"] if nodes else 0,
            }
            
            # Apply electric overrides if needed
            if is_electric and electric_hauler_entry_overrides:
                hauler = merge_dict(hauler, electric_hauler_entry_overrides)
                # Re-apply IDs after merge
                hauler["id"] = hauler_id
                hauler["name"] = machine_name
                hauler["model_id"] = hauler_model_id
                hauler["machine_name"] = machine_type_name
                hauler["uid"] = uid_base + hauler_id
        else:
            # Fallback to hardcoded defaults
            hauler = {
                "id": hauler_id,
                "name": machine_name,
                "group": "Fleet1",
                "type": "electric" if is_electric else "diesel",
                "model_id": hauler_model_id,
                "machine_name": machine_type_name,
                "hauler_group_id": 1,
                "initial_position": 1,
                "initial_conditions": {
                    "route_id": 1 if roads else None,
                    "road_id": roads[0]["id"] if roads else 0,
                    "node_id": nodes[0]["id"] if nodes else 0,
                },
                "initial_fuel_level_pct": 0.9 if not is_electric else None,
                "initial_charge_level_pct": 0.9 if is_electric else None,
                "battery_state_of_health": 0.9 if is_electric else None,
                "EndOfLifeSOH": 84.7 if is_electric else None,
                "AvgAnnualAmbientTemp": 25,
                "CoolingActivationTemperature": 25 if is_electric else None,
                "RefridgerationActivationTemperature": 25 if is_electric else None,
                "uid": uid_base + hauler_id,
            }
        
        haulers.append(hauler)
        hauler_id += 1
    
    # Add loader spec from template
    if loader_template:
        loader_specs["1"] = deep_copy_dict(loader_template)
    else:
        # Fallback to hardcoded defaults
        loader_specs["1"] = _create_default_loader_spec()
    
    # Create DES nodes
    des_nodes = []
    for node in nodes:
        des_node = {
            "id": node["id"],
            "name": f"Node_{node['id']}",
            "coords": node["coords"],
            "speed_limit": node.get("speed_limit") or 40.0,
            "rolling_resistance": node.get("rolling_resistance") or 2.5,
            "banking": node.get("banking") or 0,
            "curvature": node.get("curvature") or "",
            "lane_width": node.get("lane_width") or 14,
            "traction": node.get("traction") or 0.6,
        }
        des_nodes.append(des_node)
    
    # Create DES roads
    des_roads = []
    for road in roads:
        des_road = {
            "id": road["id"],
            "name": road["name"],
            "nodes": road["nodes"],
            "ways_num": road.get("ways_num", 2),
            "lanes_num": road.get("lanes_num", 1),
            "speed_limit": road.get("speed_limit") or 40.0,
            "rolling_resistance": road.get("rolling_resistance") or 2.5,
            "is_generated": road.get("is_generated", False),
            "lane_width": road.get("lane_width") or 14,
            "traction_coefficient": road.get("traction_coefficient") or 0.6,
        }
        des_roads.append(des_road)
    
    # Generate zone-specific roads (entry, spotting, exit) for each zone
    next_node_id = max([n["id"] for n in des_nodes], default=0) + 1
    next_road_id = max([r["id"] for r in des_roads], default=0) + 1
    zone_road_offset = 20  # Offset for zone node positions (meters)
    uid_counter = 100
    
    # Process load zones - create entry, spotting, exit roads
    for lz in des_load_zones:
        zone_loc = None
        # Get zone location from original load_zones
        for orig_lz in load_zones:
            if orig_lz["id"] == lz["id"]:
                zone_loc = orig_lz.get("detected_location")
                break
        
        if not zone_loc:
            # Use first node as fallback
            if des_nodes:
                zone_loc = {"x": des_nodes[0]["coords"][0], "y": des_nodes[0]["coords"][1], "z": des_nodes[0]["coords"][2]}
            else:
                continue
        
        x, y, z = zone_loc["x"], zone_loc["y"], zone_loc["z"]
        
        # Create 4 nodes for this zone: entry, spot_start, spot_end, exit
        # Spotting road needs 2 nodes (roads must have at least 2 nodes)
        entry_node_id = next_node_id
        spot_start_node_id = next_node_id + 1
        spot_end_node_id = next_node_id + 2
        exit_node_id = next_node_id + 3
        next_node_id += 4
        
        spot_offset = 5.0  # Small offset for spotting segment
        
        des_nodes.append({
            "id": entry_node_id,
            "name": f"LZ{lz['id']}_Entry",
            "coords": [x - zone_road_offset, y, z],
            "speed_limit": 20.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        })
        des_nodes.append({
            "id": spot_start_node_id,
            "name": f"LZ{lz['id']}_SpotStart",
            "coords": [x - spot_offset, y, z],
            "speed_limit": 5.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        })
        des_nodes.append({
            "id": spot_end_node_id,
            "name": f"LZ{lz['id']}_SpotEnd",
            "coords": [x + spot_offset, y, z],
            "speed_limit": 5.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        })
        des_nodes.append({
            "id": exit_node_id,
            "name": f"LZ{lz['id']}_Exit",
            "coords": [x + zone_road_offset, y, z],
            "speed_limit": 20.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        })
        
        # Create 3 roads: entry, spotting (reverse), exit
        entry_road_id = next_road_id
        spotting_road_id = next_road_id + 1
        exit_road_id = next_road_id + 2
        next_road_id += 3
        
        des_roads.append({
            "id": entry_road_id,
            "name": f"LZ{lz['id']}_Entry_Road",
            "nodes": [entry_node_id, spot_start_node_id],
            "ways_num": 1,
            "lanes_num": 1,
            "speed_limit": 20.0,
            "rolling_resistance": 2.5,
            "is_generated": True,
            "lane_width": 14,
            "traction_coefficient": 0.6,
        })
        des_roads.append({
            "id": spotting_road_id,
            "name": f"LZ{lz['id']}_Spotting_Road",
            "nodes": [spot_start_node_id, spot_end_node_id],
            "ways_num": 1,
            "lanes_num": 1,
            "speed_limit": 5.0,
            "rolling_resistance": 2.5,
            "is_generated": True,
            "lane_width": 14,
            "traction_coefficient": 0.6,
        })
        des_roads.append({
            "id": exit_road_id,
            "name": f"LZ{lz['id']}_Exit_Road",
            "nodes": [spot_end_node_id, exit_node_id],
            "ways_num": 1,
            "lanes_num": 1,
            "speed_limit": 20.0,
            "rolling_resistance": 2.5,
            "is_generated": True,
            "lane_width": 14,
            "traction_coefficient": 0.6,
        })
        
        # Update zone spots with the 3 road IDs
        lz["spots"] = [{
            "id": 1,
            "ess_id": None,
            "roads": [[entry_road_id, spotting_road_id, exit_road_id]],
            "uid": uid_counter,
        }]
        lz["uid"] = uid_counter + 1
        uid_counter += 2
    
    # Process dump zones - create entry, spotting, exit roads
    for dz in des_dump_zones:
        zone_loc = None
        # Get zone location from original dump_zones
        for orig_dz in dump_zones:
            if orig_dz["id"] == dz["id"]:
                zone_loc = orig_dz.get("detected_location")
                break
        
        if not zone_loc:
            # Use last node as fallback
            if des_nodes:
                zone_loc = {"x": des_nodes[-1]["coords"][0], "y": des_nodes[-1]["coords"][1], "z": des_nodes[-1]["coords"][2]}
            else:
                continue
        
        x, y, z = zone_loc["x"], zone_loc["y"], zone_loc["z"]
        
        # Create 4 nodes for this zone: entry, spot_start, spot_end, exit
        # Spotting road needs 2 nodes (roads must have at least 2 nodes)
        entry_node_id = next_node_id
        spot_start_node_id = next_node_id + 1
        spot_end_node_id = next_node_id + 2
        exit_node_id = next_node_id + 3
        next_node_id += 4
        
        spot_offset = 5.0  # Small offset for spotting segment
        
        des_nodes.append({
            "id": entry_node_id,
            "name": f"DZ{dz['id']}_Entry",
            "coords": [x - zone_road_offset, y, z],
            "speed_limit": 20.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        })
        des_nodes.append({
            "id": spot_start_node_id,
            "name": f"DZ{dz['id']}_SpotStart",
            "coords": [x - spot_offset, y, z],
            "speed_limit": 5.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        })
        des_nodes.append({
            "id": spot_end_node_id,
            "name": f"DZ{dz['id']}_SpotEnd",
            "coords": [x + spot_offset, y, z],
            "speed_limit": 5.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        })
        des_nodes.append({
            "id": exit_node_id,
            "name": f"DZ{dz['id']}_Exit",
            "coords": [x + zone_road_offset, y, z],
            "speed_limit": 20.0,
            "rolling_resistance": 2.5,
            "banking": 0,
            "curvature": "",
            "lane_width": 14,
            "traction": 0.6,
        })
        
        # Create 3 roads: entry, spotting (reverse), exit
        entry_road_id = next_road_id
        spotting_road_id = next_road_id + 1
        exit_road_id = next_road_id + 2
        next_road_id += 3
        
        des_roads.append({
            "id": entry_road_id,
            "name": f"DZ{dz['id']}_Entry_Road",
            "nodes": [entry_node_id, spot_start_node_id],
            "ways_num": 1,
            "lanes_num": 1,
            "speed_limit": 20.0,
            "rolling_resistance": 2.5,
            "is_generated": True,
            "lane_width": 14,
            "traction_coefficient": 0.6,
        })
        des_roads.append({
            "id": spotting_road_id,
            "name": f"DZ{dz['id']}_Spotting_Road",
            "nodes": [spot_start_node_id, spot_end_node_id],
            "ways_num": 1,
            "lanes_num": 1,
            "speed_limit": 5.0,
            "rolling_resistance": 2.5,
            "is_generated": True,
            "lane_width": 14,
            "traction_coefficient": 0.6,
        })
        des_roads.append({
            "id": exit_road_id,
            "name": f"DZ{dz['id']}_Exit_Road",
            "nodes": [spot_end_node_id, exit_node_id],
            "ways_num": 1,
            "lanes_num": 1,
            "speed_limit": 20.0,
            "rolling_resistance": 2.5,
            "is_generated": True,
            "lane_width": 14,
            "traction_coefficient": 0.6,
        })
        
        # Update zone spots with the 3 road IDs
        dz["spots"] = [{
            "id": 1,
            "roads": [[entry_road_id, spotting_road_id, exit_road_id]],
            "uid": uid_counter,
        }]
        dz["uid"] = uid_counter + 1
        uid_counter += 2

    # Create default loaders: one loader per spot in each load zone
    loaders: List[Dict] = []
    loader_id = 1

    # Determine default loader model and name from loader specs (if available)
    default_loader_model_id = 1 if loader_specs else None
    default_loader_machine_name = "Default_Loader"
    if loader_specs:
        default_spec = loader_specs.get(str(default_loader_model_id)) or next(iter(loader_specs.values()))
        loader_info = default_spec.get("loader", {})
        default_loader_machine_name = (
            loader_info.get("Model")
            or loader_info.get("LoaderName")
            or default_loader_machine_name
        )

    for lz in des_load_zones:
        zone_id = lz.get("id")
        for spot in lz.get("spots", []):
            spot_id = spot.get("id", 1)
            loader_entry = {
                "id": loader_id,
                "name": f"Loader_{zone_id}_{spot_id}",
                "model_id": default_loader_model_id or 1,
                "used_for": "Truck Loading",
                "machine_name": default_loader_machine_name,
                "initial_conditions": {
                    "load_zone_id": zone_id,
                    "spot_id": spot_id,
                },
                "fill_factor_pct": 1.0,
                "powernode_priority": 0,
            }
            loaders.append(loader_entry)
            loader_id += 1

    # Create routes from load zones to dump zones using pathfinding
    # Use model routes as base and add DES-specific fields
    model_routes = model.get("routes", [])
    des_routes = []
    route_uid_counter = 1000

    # Get main road IDs as fallback
    main_road_ids = [road["id"] for road in roads]

    if model_routes:
        # Use routes from model (already computed with proper pathfinding)
        for model_route in model_routes:
            route = {
                "id": model_route["id"],
                "name": model_route["name"],
                "haul": model_route["haul"],
                "return": model_route["return"],
                "start_zone": {
                    "id": model_route["load_zone"],
                    "type": "lz",
                    "uid": route_uid_counter,
                },
                "end_zone": {
                    "id": model_route["dump_zone"],
                    "type": "dz",
                    "uid": route_uid_counter + 1,
                },
                "used_by_current_MMP": True,
                "production": True,
                "uid": route_uid_counter + 2,
            }
            des_routes.append(route)
            route_uid_counter += 3
    else:
        # Fallback: create routes for all load_zone-dump_zone pairs
        route_id = 1
        for lz in des_load_zones:
            lz_id = lz["id"]
            lz_name = lz["name"]

            for dz in des_dump_zones:
                dz_id = dz["id"]
                dz_name = dz["name"]

                route = {
                    "id": route_id,
                    "name": f"{lz_name} to {dz_name}",
                    "haul": list(main_road_ids),
                    "return": list(reversed(main_road_ids)),
                    "start_zone": {
                        "id": lz_id,
                        "type": "lz",
                        "uid": route_uid_counter,
                    },
                    "end_zone": {
                        "id": dz_id,
                        "type": "dz",
                        "uid": route_uid_counter + 1,
                    },
                    "used_by_current_MMP": True,
                    "production": True,
                    "uid": route_uid_counter + 2,
                }
                des_routes.append(route)
                route_id += 1
                route_uid_counter += 3

    # If no routes created (no zones), create a default route using main roads
    if not des_routes and main_road_ids:
        des_routes.append({
            "id": 1,
            "name": "Default Route",
            "haul": main_road_ids,
            "return": list(reversed(main_road_ids)),
            "start_zone": {"id": 1, "type": "lz", "uid": 1000},
            "end_zone": {"id": 1, "type": "dz", "uid": 1001},
            "used_by_current_MMP": True,
            "production": True,
            "uid": 1002,
        })
    
    # Build DES Inputs structure
    des_inputs = {
        "version": "CAT_2.0.2",
        "machine_specs": {
            "hauler_specs": hauler_specs,
            "loader_specs": loader_specs,
        },
        "material_properties": build_material_properties(material, density),
        "map_id": 1,
        "map_translate": {"total_northing": 0, "total_easting": 0, "total_elevation": 0, "total_angle": 0},
        "default_powernode_priorities": {"loaders": 0, "trolleys": 2, "chargers": 1, "crushers": 0},
        "settings": {
            "sim_time": sim_time,
            "random_seed": 1234,
            "intersection_system": "simple",
            "bump_prevention": "physics_based",
            "road_network_logic": True,
            "lane_width": 14.525,
            "distance_between_lanes": 11.4,
            "driving_side": 0,
            "reduce_speed_logic": True,
            "min_foll_dist": 50,
            "verbose": False,
            "braking": True,
            "objective": "simulation",
            "log_level": "record",
            "spd_lim": 65,
            "initial_fuel_level_pct": 0.9,
            "initial_charge_level_pct": 0.9,
            "calculate_BLE": True,
        },
        "zone_defaults": {
            "trolley": {
                "type": "DET",
                "stop_propel": True,
                "queue_at_entry": False,
                "speed_reduction": False,
                "adaptive_speed_reduction_soc_target": 0.7,
                "connect_speed": 20,
                "maximum_speed": 45,
                "line_rail_efficiency": 0.95,
                "rejection_rate": 0,
                "substation_output_power_limit": 12000,
                "power_module_rms_limit": 9000,
                "substation_efficiency": 0.965,
                "rms_moving_time_window": 30,
                "power_factor": 0.9,
                "power_factor_lagging": "Lagging (Inductive)",
                "max_propel_preferred": False,
                "extra_buffer_demand_strategy": 1,
                "power_prioritization": 0,
                "trolley_length": 1,
                "battery_charge_pct": 0.9,
                "max_SOC_logic_for_DET": True,
            },
            "fuel_charge": {
                "connect_time": 3,
                "disconnect_time": 2,
                "ramup_time": 0.8,
                "output_power": 4000,
                "efficiency": 0.945,
                "cable_efficiency": 0.98,
                "power_factor": 0.9,
                "power_factor_lagging": "Lagging (Inductive)",
                "fuel_rate": 500,
                "fuel_connect_time": 3,
                "fuel_disconnect_time": 2,
                "auto_generate": {
                    "speed_limit": 20,
                    "rolling_resistance": 2,
                },
                "fuel_auto_generate": {
                    "speed_limit": 20,
                    "rolling_resistance": 2,
                },
            },
            "load": {
                "auto_generate": {
                    "speed_limit": 20,
                    "rolling_resistance": 2,
                    "reverse_speed_limit": 5,
                },
            },
            "dump": {
                "auto_generate": {
                    "speed_limit": 20,
                    "rolling_resistance": 2,
                    "reverse_speed_limit": 5,
                    "power_factor": 1,
                },
            },
            "service": {
                "auto_generate": {
                    "speed_limit": 20,
                    "rolling_resistance": 2,
                },
            },
        },
        "economic_settings": {},
        "nodes": des_nodes,
        "roads": des_roads,
        "trolleys": [],
        "load_zones": des_load_zones,
        "dump_zones": des_dump_zones,
        "crushers": [],
        "fuel_zones": [],
        "charge_zones": [],
        "service_zones": [],
        "routes": des_routes,
        "loaders": loaders,
        "haulers": haulers,
        "batteries": [],
        "esses": {},
        "electrical_distributions": [],
        "haulers_assignment": [],
        "operations": _create_des_operations(
            des_routes, des_load_zones, des_dump_zones, haulers,
            model_load_zones=load_zones,
            model_dump_zones=dump_zones,
            telemetry_data=telemetry_data,
            coordinates_in_meters=coordinates_in_meters,
            model_routes=model.get("routes", []),
            material=material,
            density=density,
        ),
        "override_parameters": {},
        "intersections": [],
    }
    
    return des_inputs


# =============================================================================
# Main Processing Function
# =============================================================================

def process_site(
    cursor,
    site_name: str,
    machines: Dict[int, Dict],
    output_dir: Optional[str] = None,
    limit: int = 100000,
    sample_interval: int = 5,
    grid_size: float = 5.0,    # DEPRECATED/unused: kept only for caller compatibility (app.py)
    min_density: int = 3,      # DEPRECATED/unused: kept only for caller compatibility (app.py)
    simplify_epsilon: float = 5.0,
    max_node_distance: float = 500.0,
    merge_tolerance: float = 15.0,
    zone_grid_size: float = 10.0,
    zone_min_stops: int = 20,
    sim_time: int = 480,
    machine_templates: Optional[Dict[str, Any]] = None,
    machines_list: Optional[Dict[str, Any]] = None,
    telemetry_data: Optional[List[Tuple]] = None,
    coordinates_in_meters: Optional[bool] = None,
    precomputed_zones: Optional[List] = None,
    output_base_name: Optional[str] = None,
    export_model: bool = True,
    export_simulation: bool = True,
    export_routes_excel: bool = False,
    material: str = DEFAULT_MATERIAL,
) -> Dict[str, str]:
    """
    Process site data and generate all output files.

    Args:
        cursor: Database cursor (can be None if telemetry_data is provided)
        site_name: Site name
        machines: Dictionary of machine information
        output_dir: Output directory path
        limit: Limit for data fetching (ignored if telemetry_data provided)
        sample_interval: Sample interval (ignored if telemetry_data provided)
        grid_size: DEPRECATED, unused. Fed only the removed legacy
                   detect_road_network() path. Retained for caller compatibility.
        min_density: DEPRECATED, unused. See grid_size.
        simplify_epsilon: Simplify epsilon for road detection
        max_node_distance: Maximum allowed distance between consecutive road nodes (meters)
        zone_grid_size: Grid size for zone detection
        zone_min_stops: Minimum stops for zone detection
        sim_time: Simulation time
        machine_templates: Machine templates dictionary
        machines_list: Machine specifications by model name (e.g., "793F" -> spec data)
        telemetry_data: Optional pre-fetched telemetry data (list of tuples)
        coordinates_in_meters: If True, coordinates are in meters (import flow).
                              If False, coordinates are in millimeters (database flow).
                              If None, will be determined based on data source.
        precomputed_zones: Optional list of Reader.Zone objects from parse_cp1_data.
                          If provided, uses these instead of detect_zones().
        output_base_name: Optional base name for output files (e.g., "ABC" -> "ABC_model.json").
                         If not provided, uses site_name.
        export_model: If True, generate model.json file.
        export_simulation: If True, generate des_inputs.json.gz and ledger.json.gz files.
        export_routes_excel: If True, generate routes.xlsx file (Route_Template format).

    Returns:
        Dictionary with paths to generated files
    """
    # Use OUTPUT_PATH from env if output_dir not provided
    if output_dir is None:
        output_dir = resolve_path(OUTPUT_PATH, "../output")
        os.makedirs(output_dir, exist_ok=True)
    
    # Get machine IDs for this site
    machine_ids = [
        m["machine_unique_id"]
        for m in machines.values()
        if m.get("site_name") == site_name
    ]
    
    if not machine_ids and not telemetry_data:
        print(f"  No machines found for site: {site_name}")
        return {}
    
    print(f"\n  Processing site: {site_name} ({len(machine_ids)} machines)")
    
    # Track whether the data was fetched by us from the DB (always millimetres)
    # vs supplied by the caller (unit determined by coordinates_in_meters).
    fetched_from_db = telemetry_data is None

    # Fetch telemetry data or use provided data
    if telemetry_data is not None:
        print("  [1/5] Using provided telemetry data...")
        print(f"    Using {len(telemetry_data):,} records")
        # Extract unique machine IDs from telemetry data. Sort them: the import
        # (provided-telemetry) path inserts these into the machines dict, whose
        # iteration order drives hauler id/group_id assignment. Without sorting,
        # set iteration order would make the import-path export nondeterministic.
        if telemetry_data:
            unique_machine_ids = sorted(set(row[0] for row in telemetry_data))
            machine_ids = list(unique_machine_ids)
            # Create minimal machine info for machines in telemetry data
            for mid in unique_machine_ids:
                if mid not in machines:
                    machines[mid] = {
                        "machine_unique_id": mid,
                        "name": f"Machine_{mid}",
                        "site_name": site_name,
                        "type_name": "Unknown"
                    }
    else:
        print("  [1/5] Fetching telemetry data...")
        telemetry_data = fetch_telemetry_data(
            cursor,
            machine_ids=machine_ids,
            limit=limit,
            sample_interval=sample_interval,
        )
        
        if not telemetry_data:
            print(f"  No telemetry data found for site: {site_name}")
            return {}
        
        print(f"    Fetched {len(telemetry_data):,} records")
    
    # Generate model (nodes and roads) from actual trajectories
    print("  [2/5] Generating road network model from trajectories...")
    # H1: Determine the coordinate unit EXPLICITLY rather than inferring it from
    # "was data passed in". Rules, in priority order:
    #   1. If the caller passed coordinates_in_meters, always honour it
    #      (the live import path passes True and is unaffected).
    #   2. If we fetched the data ourselves from the DB, it is millimetres.
    #   3. If pre-fetched data was passed WITHOUT a unit flag, we cannot know
    #      the unit for certain -> assume millimetres (the DB convention, the
    #      conservative default) and rely on the magnitude safety check in
    #      create_roads_from_trajectories to flag a mis-scale.
    if coordinates_in_meters is None:
        if fetched_from_db:
            coordinates_in_meters = False
        else:
            print(
                "    WARNING: telemetry_data passed without coordinates_in_meters; "
                "assuming millimetres (DB convention). Pass the flag explicitly to "
                "avoid this ambiguity."
            )
            coordinates_in_meters = False
    print(f"    coordinates_in_meters = {coordinates_in_meters}")

    # Resolve material density once for both model and DES builders
    materials = load_materials()
    material = validate_material_name(material, materials) if materials else material
    material_density = resolve_material_density(material, materials)

    nodes, roads = create_roads_from_trajectories(
        telemetry_data,
        simplify_epsilon=simplify_epsilon,
        min_segment_distance=15.0,
        max_node_distance=max_node_distance,
        coordinates_in_meters=coordinates_in_meters,
    )

    if not nodes or not roads:
        print("  Error: Could not generate road network")
        return {}

    # Merge geometrically overlapping roads before splitting
    nodes, roads = merge_overlapping_roads(
        nodes, roads, merge_tolerance=merge_tolerance
    )

    # Split roads at intersections and overlaps
    # This ensures roads only share nodes at endpoints
    roads, road_composition = split_roads_at_intersections(roads)
    print(f"    After splitting: {len(roads)} road segments")

    # Detect zones
    print("  [3/5] Detecting load/dump zones...")
    if precomputed_zones is not None:
        print("    Using precomputed zones from Reader.py (Segment classification + DBSCAN)...")
        load_zones, dump_zones = convert_reader_zones_to_model(
            precomputed_zones, nodes, roads
        )
        print(f"    Reader.py: {len(load_zones)} load zones, {len(dump_zones)} dump zones")

        # Supplement with detect_zones() to catch zones Reader.py missed
        if telemetry_data:
            print("    Running supplementary grid-based zone detection...")
            sup_load, sup_dump = detect_zones(
                telemetry_data, nodes, roads, zone_grid_size, zone_min_stops,
                coordinates_in_meters=coordinates_in_meters
            )
            # Merge non-duplicate zones (skip if within 100m of existing zone)
            merge_dist = 100.0
            for sz in sup_load:
                sl = sz.get("detected_location", {})
                sx, sy = sl.get("x", 0), sl.get("y", 0)
                is_dup = False
                for ez in load_zones:
                    el = ez.get("detected_location", {})
                    dx = sx - el.get("x", 0)
                    dy = sy - el.get("y", 0)
                    if math.sqrt(dx * dx + dy * dy) < merge_dist:
                        is_dup = True
                        break
                if not is_dup:
                    sz["id"] = len(load_zones) + 1
                    sz["name"] = f"Load zone {sz['id']}"
                    load_zones.append(sz)

            for sz in sup_dump:
                sl = sz.get("detected_location", {})
                sx, sy = sl.get("x", 0), sl.get("y", 0)
                is_dup = False
                for ez in dump_zones:
                    el = ez.get("detected_location", {})
                    dx = sx - el.get("x", 0)
                    dy = sy - el.get("y", 0)
                    if math.sqrt(dx * dx + dy * dy) < merge_dist:
                        is_dup = True
                        break
                if not is_dup:
                    sz["id"] = len(dump_zones) + 1
                    sz["name"] = f"Dump zone {sz['id']}"
                    dump_zones.append(sz)

            # L2: removed unused added_load/added_dump computations here.
            if sup_load or sup_dump:
                print(f"    Supplementary: found {len(sup_load)} load, {len(sup_dump)} dump candidates")
    else:
        load_zones, dump_zones = detect_zones(
            telemetry_data, nodes, roads, zone_grid_size, zone_min_stops,
            coordinates_in_meters=coordinates_in_meters
        )
    print(f"    Total: {len(load_zones)} load zones, {len(dump_zones)} dump zones")

    # Create model with machine_list from machines.json
    model = create_model(
        nodes, roads, load_zones, dump_zones,
        machines=machines,
        machines_list=machines_list,
        telemetry_data=telemetry_data,
        coordinates_in_meters=coordinates_in_meters,
        material=material,
        density=material_density,
    )

    # Generate events and DES inputs (only if export_simulation is True)
    all_events = []
    des_inputs = {}
    machines_with_events: Set[int] = set()

    if export_simulation:
        print("  [4/5] Generating simulation events...")
        converter = GPSToEventsConverter(model_data=model)

        machine_data = {}
        for row in telemetry_data:
            mid = row[0]
            if mid not in machine_data:
                machine_data[mid] = []
            machine_data[mid].append(row)

        machine_iterator = machine_data.items()
        if TQDM_AVAILABLE:
            machine_iterator = tqdm(list(machine_iterator), desc="    Machines", unit="machine")

        for machine_id, data in machine_iterator:
            machine_info = machines.get(machine_id, {})
            machine_name = machine_info.get("name", f"Machine_{machine_id}")

            events = converter.convert_raw_telemetry(
                data,
                machine_id=machine_id,
                machine_name=machine_name,
                # Use smaller node spacing and larger search radius
                # so haulers follow more nodes along the road network.
                min_node_distance=5.0,
                max_search_distance=150.0,
                # Pass coordinates_in_meters to ensure consistent unit conversion
                # between road creation and event generation
                coordinates_in_meters=coordinates_in_meters,
            )

            # Only keep machines that actually generated events
            if events:
                machines_with_events.add(machine_id)
                all_events.extend(events)

            converter.reset()

        # Sort events by time and renumber
        all_events.sort(key=lambda e: (e.get("time", 0), e.get("eid", 0)))

        # Normalize time to start from 0 (all times in minutes from simulation start)
        if all_events:
            min_time = min(e.get("time", 0) for e in all_events)
            for event in all_events:
                event["time"] = round(event["time"] - min_time, 4)

        # Renumber events after sorting
        for i, event in enumerate(all_events):
            event["eid"] = i + 1

        print(f"    Generated {len(all_events):,} events")

        # Generate DES Inputs - only include machines that have events
        print("  [5/5] Generating DES inputs...")
        des_inputs = create_des_inputs(
            model, machines, site_name, sim_time, machines_with_events, machine_templates,
            telemetry_data=telemetry_data,
            coordinates_in_meters=coordinates_in_meters,
            material=material,
            density=material_density,
        )
    else:
        print("  [4/5] Skipping simulation events (export_simulation=False)")
        print("  [5/5] Skipping DES inputs (export_simulation=False)")
    
    # Save files based on export options
    # Use output_base_name if provided, otherwise use site_name
    file_base = output_base_name if output_base_name else site_name
    safe_name = file_base.replace(" ", "_").replace("/", "_").replace("\\", "_")
    os.makedirs(output_dir, exist_ok=True)

    result = {}
    print(f"\n  Output files saved to: {output_dir}", flush=True)

    # Save model (if export_model is True)
    if export_model:
        model_path = os.path.join(output_dir, f"{safe_name}_model.json")
        with open(model_path, "wb") as f:
            f.write(json_bytes(model))
        result["model"] = model_path
        print(f"    - Model: {safe_name}_model.json ({len(nodes)} nodes, {len(roads)} roads)", flush=True)

    # Export route data to Excel (Route_Template format) - requires model data
    if export_routes_excel:
        routes = model.get("routes", [])
        route_excel_path = os.path.join(output_dir, f"{safe_name}_routes.xlsx")
        excel_result = export_route_excel(
            nodes, roads, load_zones, dump_zones, routes, route_excel_path
        )
        if excel_result:
            result["routes_excel"] = excel_result
            print(f"    - Routes Excel: {safe_name}_routes.xlsx ({len(routes)} routes)", flush=True)

    # Save simulation files (if export_simulation is True)
    if export_simulation:
        # Save DES inputs (gzip compressed)
        des_inputs_path = os.path.join(output_dir, f"{safe_name}_des_inputs.json.gz")
        with gzip.open(des_inputs_path, "wb") as f:
            f.write(json_bytes(des_inputs, pretty=False))
        result["des_inputs"] = des_inputs_path
        print(f"    - DES Inputs: {safe_name}_des_inputs.json.gz ({len(des_inputs['haulers'])} haulers)", flush=True)

        # Save events ledger
        events_output = {
            "status": True,
            "data": {
                "version": "20250818",
                "events": all_events,
                "summary": {
                    "total_events": len(all_events),
                    "total_haulers": len(machine_data),
                    "simulation_duration_minutes": max((e.get("time", 0) for e in all_events), default=0),
                },
            },
        }
        # Save events ledger (gzip compressed)
        ledger_path = os.path.join(output_dir, f"{safe_name}_ledger.json.gz")
        with gzip.open(ledger_path, "wb") as f:
            f.write(json_bytes(events_output, pretty=False))
        result["ledger"] = ledger_path
        print(f"    - Events Ledger: {safe_name}_ledger.json.gz ({len(all_events)} events)", flush=True)

    print(f"\n  [process_site] Returning result: {list(result.keys())}", flush=True)
    return result


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Generate model and simulation files from AMT telemetry data",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python scripts/simulation_generator.py                        # Use config.json
  python scripts/simulation_generator.py --config custom.json   # Use custom config
  python scripts/simulation_generator.py --site "BhpEscondida"  # Override site
  python scripts/simulation_generator.py --all-sites            # Process ALL sites
  python scripts/simulation_generator.py --list-sites           # List available sites
  python scripts/simulation_generator.py --init-config          # Create default config.json

Config file parameters can be overridden by CLI arguments.
        """
    )
    
    # Config file argument
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to config JSON file (default: scripts/config.json)",
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="Create default config.json and exit",
    )
    
    # Override arguments (all optional, will use config if not provided)
    parser.add_argument(
        "--site",
        type=str,
        default=None,
        help="Site name to process (overrides config)",
    )
    parser.add_argument(
        "--list-sites",
        action="store_true",
        help="List available sites and exit",
    )
    parser.add_argument(
        "--all-sites",
        action="store_true",
        help="Process ALL available sites",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=None,
        help="Output directory (overrides config)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum telemetry records to fetch (overrides config)",
    )
    parser.add_argument(
        "--sample-interval",
        type=int,
        default=None,
        help="Sample every Nth record (overrides config)",
    )
    parser.add_argument(
        "--grid-size",
        type=float,
        default=None,
        help="Grid cell size for road detection in meters (overrides config)",
    )
    parser.add_argument(
        "--min-density",
        type=int,
        default=None,
        help="Minimum point density for road detection (overrides config)",
    )
    parser.add_argument(
        "--sim-time",
        type=int,
        default=None,
        help="Simulation time in minutes (overrides config)",
    )
    
    args = parser.parse_args()
    
    print("=" * 70)
    print("GENERATE ALL SIMULATION DATA")
    print("=" * 70)
    
    # Handle --init-config
    if args.init_config:
        save_default_config(args.config)
        return
    
    # Load configuration
    print("\n[0/3] Loading configuration...")
    config = load_config(args.config)
    
    # Override config with CLI arguments
    site = args.site if args.site is not None else config["site"]
    # Use OUTPUT_PATH from env if not specified
    if args.output_dir is not None:
        output_dir = args.output_dir
    elif "output_dir" in config and config["output_dir"]:
        output_dir = config["output_dir"]
    else:
        output_dir = resolve_path(OUTPUT_PATH, "../output")
    machine_templates_path = config.get("machine_templates_path")  # Path to custom templates
    limit = args.limit if args.limit is not None else config["data_fetching"]["limit"]
    sample_interval = args.sample_interval if args.sample_interval is not None else config["data_fetching"]["sample_interval"]
    grid_size = args.grid_size if args.grid_size is not None else config["road_detection"]["grid_size"]
    min_density = args.min_density if args.min_density is not None else config["road_detection"]["min_density"]
    simplify_epsilon = config["road_detection"]["simplify_epsilon"]
    max_node_distance = config["road_detection"]["max_node_distance"]
    merge_tolerance = config["road_detection"].get("merge_tolerance", 15.0)
    zone_grid_size = config["zone_detection"]["grid_size"]
    zone_min_stops = config["zone_detection"]["min_stop_count"]
    sim_time = args.sim_time if args.sim_time is not None else config["simulation"]["sim_time"]
    
    # Print effective configuration
    print("\n  Effective configuration:")
    print(f"    site: {site}")
    print(f"    output_dir: {output_dir}")
    print(f"    data_fetching.limit: {limit}")
    print(f"    data_fetching.sample_interval: {sample_interval}")
    print(f"    road_detection.grid_size: {grid_size}")
    print(f"    road_detection.min_density: {min_density}")
    print(f"    road_detection.simplify_epsilon: {simplify_epsilon}")
    print(f"    road_detection.max_node_distance: {max_node_distance}")
    print(f"    road_detection.merge_tolerance: {merge_tolerance}")
    print(f"    zone_detection.grid_size: {zone_grid_size}")
    print(f"    zone_detection.min_stop_count: {zone_min_stops}")
    print(f"    simulation.sim_time: {sim_time}")
    
    print(f"\nDatabase (DuckDB): {DB_CONFIG['path']}")
    
    # Connect to database
    print("\n[1/3] Connecting to database...")
    connection = get_connection()
    if not connection:
        print("Failed to connect to database")
        return

    # C2: bind cursor before the try so the finally can guard it. If
    # connection.cursor() raises, cursor stays None and the finally won't throw
    # a NameError that masks the real error.
    cursor = None
    try:
        cursor = connection.cursor()

        # Fetch sites
        print("[2/3] Fetching site information...")
        sites = fetch_sites(cursor)
        print(f"  Found {len(sites)} sites")
        
        if args.list_sites:
            print("\nAvailable sites:")
            print("-" * 40)
            for s in sites:
                short = s["site_short"] or "N/A"
                print(f"  {s['site_name']} ({short})")
            print("-" * 40)
            return
        
        # Determine which sites to process
        site_names = [s["site_name"] for s in sites]
        
        if args.all_sites:
            # Process all sites
            sites_to_process = site_names
            print(f"\n  Processing ALL {len(sites_to_process)} sites...")
        elif site:
            # Process single site
            if site not in site_names:
                print(f"\nError: Site '{site}' not found.")
                print("Available sites:", ", ".join(site_names))
                return
            sites_to_process = [site]
        else:
            print("\nError: Site is required.")
            print("  Set 'site' in config.json, use --site argument, or use --all-sites.")
            print("  Use --list-sites to see available sites.")
            return
        
        # Process each site
        print("[3/3] Processing...")
        all_results = {}
        failed_sites = []
        
        # Load machine templates
        machine_templates = load_machine_templates(machine_templates_path)
        machines_list = load_machines_list()

        for idx, site_name in enumerate(sites_to_process, 1):
            if len(sites_to_process) > 1:
                print(f"\n{'='*70}")
                print(f"  Site {idx}/{len(sites_to_process)}: {site_name}")
                print(f"{'='*70}")

            machines = fetch_machines(cursor, site_name)

            result = process_site(
                cursor,
                site_name,
                machines,
                output_dir,
                limit=limit,
                sample_interval=sample_interval,
                grid_size=grid_size,
                min_density=min_density,
                simplify_epsilon=simplify_epsilon,
                max_node_distance=max_node_distance,
                merge_tolerance=merge_tolerance,
                zone_grid_size=zone_grid_size,
                zone_min_stops=zone_min_stops,
                sim_time=sim_time,
                machine_templates=machine_templates,
                machines_list=machines_list,
            )

            if result:
                all_results[site_name] = result
            else:
                failed_sites.append(site_name)
        
        # Print summary
        print("\n" + "=" * 70)
        print("GENERATION COMPLETE")
        print("=" * 70)
        
        if all_results:
            print(f"\nSuccessfully processed {len(all_results)} site(s):")
            for site_name, result in all_results.items():
                print(f"\n  {site_name}:")
                for key, path in result.items():
                    print(f"    {key}: {path}")
        
        if failed_sites:
            print(f"\nFailed sites ({len(failed_sites)}):")
            for site_name in failed_sites:
                print(f"  - {site_name}")
        
        print("=" * 70)

    except (duckdb.Error, OSError, ValueError, KeyError) as e:
        # M9: narrowed from bare Exception. DB errors, file IO, and data-shape
        # problems are expected here; anything else propagates (the finally
        # below still cleans up the cursor/connection).
        print(f"Error ({type(e).__name__}): {e}")
        import traceback
        traceback.print_exc()
    finally:
        # C2: guard both so a failure creating the cursor doesn't raise
        # NameError here and mask the original error / leak the connection.
        if cursor:
            cursor.close()
        if connection:
            connection.close()
        print("\nDatabase connection closed")


if __name__ == "__main__":
    main()
