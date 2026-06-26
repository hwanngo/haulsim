"""
Litestar API for AMT Cycle Workbench WebApp (served by granian).

Endpoints:
- GET  /api/sites                              - List available sites
- POST /api/export                             - Export model/simulation files for a site
- GET  /api/export/status/<site_name>          - Poll export status
- GET  /api/export/events/<site_name>          - SSE stream of export status
- GET  /api/export/download/<site>/<file_type> - Download an exported file
- POST /api/import                             - Import + parse raw data files (optionally export)
- GET  /api/import/status/<site_name>          - Poll import+export status
- GET  /api/import/events/<site_name>          - SSE stream of import status
- GET  /api/import/download/<site>/<file_type> - Download an imported file
- GET  /api/health                             - Health check
"""

import io
import os
import sys
import json
import gzip
import asyncio
import threading
import time
import zipfile
import shutil
import tempfile
from typing import Annotated, Dict, List, Any, Optional
from queue import Queue, Empty

from litestar import Litestar, Request, Response, get, post
from litestar.config.cors import CORSConfig
from litestar.enums import MediaType
from litestar.params import Parameter
from litestar.response import ServerSentEvent
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
from tqdm import tqdm

# Load environment variables from .env file
load_dotenv()

# Add webapp directory to path for imports
# webapp/backend/app.py -> webapp/
backend_dir = os.path.dirname(os.path.abspath(__file__))
webapp_root = os.path.dirname(backend_dir)
sys.path.insert(0, webapp_root)

from backend.core.db_config import DB_CONFIG, OUTPUT_PATH, EXECUTE_FILE_PATH, REFERENCE_DATA_PATH, TEMP_DIR
import backend.job_store as job_store
import backend.obs as obs
from backend.core.gateway_parser_wrapper import parse_gateway_files
from backend.core.gateway_data_converter import process_parser_output, convert_imported_records_to_telemetry, extract_zones_from_import
from backend.scripts.simulation_generator import (
    get_connection,
    fetch_sites,
    fetch_machines,
    process_site,
    load_machine_templates,
    load_machines_list,
    load_materials,
    validate_material_name,
    DEFAULT_CONFIG,
    DEFAULT_MATERIAL,
)

# Restrict CORS to the known frontend origin(s) (M1). Override with CORS_ORIGINS
# (comma-separated) for other dev setups; defaults to the React dev server.
_cors_origins = [o.strip() for o in os.getenv(
    "CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()]


# Configuration
# Resolve paths relative to backend directory or use absolute paths
def resolve_path(path_var, default_relative):
    """Resolve path: if relative, make it relative to backend_dir; if absolute, use as-is."""
    if os.path.isabs(path_var):
        return path_var
    return os.path.join(backend_dir, path_var)

OUTPUT_DIR = resolve_path(OUTPUT_PATH, "../output")
EXECUTE_FILE_PATH = resolve_path(EXECUTE_FILE_PATH, "../executables")
REFERENCE_DATA_PATH = resolve_path(REFERENCE_DATA_PATH, "../reference_data")

# Create output directory if it doesn't exist
os.makedirs(OUTPUT_DIR, exist_ok=True)

# Upload directory for import files
UPLOAD_DIR = os.path.join(backend_dir, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

# Maximum upload size. Default 5GB; override with MAX_UPLOAD_MB. Enforced manually
# while streaming the upload to disk (C2) since Litestar does not bound it by default.
MAX_UPLOAD_SIZE = int(os.getenv("MAX_UPLOAD_MB", str(5 * 1024))) * 1024 * 1024
# Cap cumulative DECOMPRESSED bytes from a zip to defuse zip bombs (C2).
MAX_DECOMPRESSED_SIZE = int(os.getenv("MAX_DECOMPRESSED_MB", str(20 * 1024))) * 1024 * 1024

# Machine templates path
MACHINE_TEMPLATES_PATH = os.path.join(
    REFERENCE_DATA_PATH,
    "simulation", "machine_templates.json"
)

# Machines list path (contains machine specs by model name)
MACHINES_LIST_PATH = os.path.join(
    REFERENCE_DATA_PATH,
    "machines.json"
)

# Materials reference data (loaded once; empty dict means validation is skipped)
MATERIALS_PATH = os.path.join(REFERENCE_DATA_PATH, "materials.json")
MATERIALS = load_materials(MATERIALS_PATH)


def _resolve_material(raw):
    """Resolve and validate a requested material before a job starts.

    Returns (material_name, error_response). A falsy/omitted value defaults to
    DEFAULT_MATERIAL (not an error). When the materials catalog is loaded, an
    unknown material yields (None, 400 response); otherwise (name, None).
    """
    material = raw or DEFAULT_MATERIAL
    if MATERIALS:
        try:
            material = validate_material_name(material, MATERIALS)
        except ValueError as e:
            return None, _json({"error": str(e)}, 400)
    return material, None


def _validate_zone_materials(raw):
    """Validate a zone_materials map's VALUES against the materials catalog.

    Returns (zone_materials_or_None, error_response). Keys are coerced to int;
    each value must be a known material name when the catalog is loaded. Unknown
    value -> (None, 400). Keys are NOT checked against detected zones (zones are
    unknown until the job runs) — an unmatched key is handled at runtime as
    warn + site default.
    """
    if not raw:
        return None, None
    if not isinstance(raw, dict):
        return None, _json({"error": "Invalid config: zone_materials must be an object"}, 400)
    resolved = {}
    for k, v in raw.items():
        try:
            zid = int(k)
        except (TypeError, ValueError):
            return None, _json({"error": f"Invalid config: zone_materials key '{k}' must be an integer zone id"}, 400)
        if MATERIALS:
            try:
                v = validate_material_name(v, MATERIALS)
            except ValueError as e:
                return None, _json({"error": str(e)}, 400)
        resolved[zid] = v
    return resolved, None


def _load_zones_summary_from_des_inputs(des_inputs_path):
    """Build the export-complete `load_zones` summary by READING the already
    written des_inputs artifact. This lives ONLY in the API/SSE response layer —
    it is never written back into any serialized artifact (model.json /
    des_inputs.json / ledger.json stay byte-identical).

    Each entry is {id, name, hint}, where hint is the zone's detected_location /
    centroid if present in the artifact, else None. Best-effort: any read/parse
    failure yields [] rather than failing the export.
    """
    if not des_inputs_path or not os.path.exists(des_inputs_path):
        return []
    try:
        if des_inputs_path.endswith(".gz"):
            with gzip.open(des_inputs_path, "rb") as f:
                des_inputs = json.loads(f.read())
        else:
            with open(des_inputs_path, "rb") as f:
                des_inputs = json.loads(f.read())
    except Exception:
        return []
    return [
        {"id": z.get("id"), "name": z.get("name"),
         "hint": z.get("detected_location") or z.get("centroid")}
        for z in des_inputs.get("load_zones", [])
    ]


def _load_zones_summary_from_model(model_path):
    """Build the export-complete `load_zones` summary from model.json.

    model.json load zones carry `detected_location: {x, y, z}` (the centroid),
    so the hint field will be non-null for every zone that has one.

    Shape: [{id, name, hint}] where hint = zone.get("detected_location") or None.
    Best-effort: any read/parse failure yields [] rather than failing the export.
    """
    if not model_path or not os.path.exists(model_path):
        return []
    try:
        with open(model_path, "r") as f:
            model = json.loads(f.read())
    except Exception:
        return []
    return [
        {"id": z.get("id"), "name": z.get("name"),
         "hint": z.get("detected_location") or None}
        for z in model.get("load_zones", [])
    ]


def _pick_load_zones_summary(model_path, des_inputs_path):
    """Choose the richest available source for the load-zones summary.

    Preference: model.json (carries detected_location → non-null hint) when
    present; falls back to des_inputs.json.gz (name only, hint null) when the
    model artifact was not produced (e.g. export_model=False run).
    Both absent → [].
    """
    if model_path and os.path.exists(model_path):
        return _load_zones_summary_from_model(model_path)
    return _load_zones_summary_from_des_inputs(des_inputs_path)


def _validate_export_config(config: dict):
    """Validate numeric export config params that are PRESENT in the request.

    Only params supplied by the caller are checked — omitted params use defaults
    (which are always valid) and are not rejected here.

    Returns (ok: bool, error_response). On success ok=True, error_response=None.
    Mirrors the shape of _resolve_material.
    """
    checks = [
        # (key, condition_fn, description)
        ("limit",             lambda v: isinstance(v, int) and v > 0,       "limit must be an integer > 0"),
        ("sample_interval",   lambda v: isinstance(v, int) and v > 0,       "sample_interval must be an integer > 0"),
        ("simplify_epsilon",  lambda v: isinstance(v, (int, float)) and v > 0,  "simplify_epsilon must be a number > 0"),
        ("max_node_distance", lambda v: isinstance(v, (int, float)) and v > 0,  "max_node_distance must be a number > 0"),
        ("merge_tolerance",   lambda v: isinstance(v, (int, float)) and v >= 0, "merge_tolerance must be a number >= 0"),
        ("zone_grid_size",    lambda v: isinstance(v, (int, float)) and v > 0,  "zone_grid_size must be a number > 0"),
        ("zone_min_stops",    lambda v: isinstance(v, int) and v >= 1,       "zone_min_stops must be an integer >= 1"),
        ("sim_time",          lambda v: isinstance(v, (int, float)) and v > 0,  "sim_time must be a number > 0"),
    ]
    for key, cond, msg in checks:
        if key in config:
            v = config[key]
            # bool is a subclass of int in Python (isinstance(True, int) is True),
            # so reject booleans explicitly before the numeric checks would pass
            # True/False through as 1/0.
            if isinstance(v, bool):
                return False, _json({"error": f"Invalid config: {key} must not be a boolean"}, 400)
            if not cond(v):
                return False, _json({"error": f"Invalid config: {msg}"}, 400)
    return True, None

# Status stores. NOTE: in-memory + single-process only — a multi-worker ASGI
# deployment would not share these. Mutated from daemon threads, so guard with a
# lock and bound the number of retained entries (M3).
import threading as _threading
_status_lock = _threading.Lock()
MAX_STATUS_ENTRIES = 256

# Store export status
export_status = {}

# Store import status (for import + export flow)
import_status = {}

# SSE event queues for real-time updates (site_name -> list of queues)
sse_subscribers: Dict[str, List[Queue]] = {}

# Durable job state: back the in-memory dicts with a DuckDB file so status
# survives restart. Wrapped in try/except so a bad/locked DB degrades gracefully.
try:
    _jobs_path = os.path.join(OUTPUT_DIR, "jobs.duckdb")
    job_store.init_job_store(_jobs_path)
    export_status.update(job_store.load_all("export"))
    import_status.update(job_store.load_all("import"))
except Exception as _jse:
    import logging as _logging
    _logging.getLogger(__name__).warning("[job_store] Startup init failed — in-memory only: %s", _jse)


def _store_status(store: dict, key: str, data: dict):
    """Thread-safe write with simple FIFO eviction to bound memory (M3)."""
    with _status_lock:
        store[key] = data
        if len(store) > MAX_STATUS_ENTRIES:
            for old_key in list(store.keys())[:-MAX_STATUS_ENTRIES]:
                store.pop(old_key, None)


def get_export_status(site_name: str) -> dict:
    """Get export status for a site."""
    with _status_lock:
        return export_status.get(site_name, {
            "status": "idle",
            "progress": 0,
            "message": "",
            "files": {}
        })


def set_export_status(site_name: str, status: str, progress: int = 0, message: str = "", files: dict = None, load_zones: list = None):
    """Set export status for a site and notify SSE subscribers.

    `load_zones` is the export-complete discovery summary ([{id, name, hint}]).
    It rides ONLY on the API/SSE response (status payload + SSE event) and is
    never persisted into the serialized artifacts. Included only when supplied.
    """
    data = {
        "status": status,
        "progress": progress,
        "message": message,
        "files": files or {}
    }
    if load_zones is not None:
        data["load_zones"] = load_zones
    prior_status = export_status.get(site_name, {}).get("status")
    _store_status(export_status, site_name, data)
    if status != prior_status:
        job_store.persist("export", site_name, data)
    # Notify SSE subscribers
    _notify_sse(site_name, "export", data)


def get_import_status(site_name: str) -> dict:
    """Get import+export status for a site."""
    with _status_lock:
        return import_status.get(site_name, {
            "status": "idle",
            "progress": 0,
            "message": "",
            "files": {}
        })


def set_import_status(site_name: str, status: str, progress: int = 0, message: str = "", files: dict = None):
    """Set import+export status for a site and notify SSE subscribers."""
    data = {
        "status": status,
        "progress": progress,
        "message": message,
        "files": files or {}
    }
    prior_status = import_status.get(site_name, {}).get("status")
    _store_status(import_status, site_name, data)
    if status != prior_status:
        job_store.persist("import", site_name, data)
    # Notify SSE subscribers
    _notify_sse(site_name, "import", data)


def _notify_sse(site_name: str, event_type: str, data: dict):
    """Push event to all SSE subscribers for a site."""
    key = f"{event_type}:{site_name}"
    print(f"[SSE] Notifying {key}, status={data.get('status')}, subscribers={len(sse_subscribers.get(key, []))}", flush=True)
    if key in sse_subscribers:
        event_data = json.dumps(data)
        dead_queues = []
        for q in sse_subscribers[key]:
            try:
                q.put_nowait(event_data)
                print(f"[SSE] Event pushed to queue successfully", flush=True)
            except Exception as e:
                print(f"[SSE] Failed to push to queue: {e}", flush=True)
                dead_queues.append(q)
        # Remove dead queues
        for q in dead_queues:
            sse_subscribers[key].remove(q)
    else:
        print(f"[SSE] No subscribers for {key}", flush=True)


def process_import_and_export(
    site_name: str,
    parse_result: Dict[str, Any],
    records: List[Dict[str, Any]],
    config: Dict[str, Any],
    output_base_name: str = None,
    export_model: bool = True,
    export_simulation: bool = True,
    export_routes_excel: bool = False,
):
    """Process import and export in background thread."""
    # Use output_base_name for file naming, fallback to site_name
    file_base_name = output_base_name if output_base_name else site_name

    obs.metrics.incr("import_count")
    obs.log_event("import_start", site=site_name, job="import", stage="start")
    try:
        set_import_status(file_base_name, "processing", 10, "Converting imported data to telemetry format...")

        # Convert imported records to telemetry tuple format
        sample_interval = config.get('sample_interval', DEFAULT_CONFIG['data_fetching']['sample_interval'])
        telemetry_data = convert_imported_records_to_telemetry(
            parse_result,
            records,
            sample_interval=sample_interval
        )

        if not telemetry_data:
            set_import_status(file_base_name, "error", 0, "Failed to convert imported data")
            return

        set_import_status(file_base_name, "processing", 20, "Extracting zones using Reader.py algorithms...")

        # Extract zones using standard Reader.py algorithms (Segment classification + DBSCAN)
        cycles, zones = extract_zones_from_import(parse_result)

        set_import_status(file_base_name, "processing", 30, "Preparing machine information...")

        # Create machine info from telemetry data
        # Note: row[0] is IPAddress in the machines table, not Machine Unique Id
        machines = {}
        unique_ip_addresses = set(row[0] for row in telemetry_data)

        # Batch query to get TypeName and Machine Unique Id from database by IPAddress
        machine_types = {}
        # M5: the import path joins telemetry IPs to their `Machine Unique Id` via the
        # DB. If the DB is unavailable we cannot resolve the join key and would
        # silently fall back to the raw IP as the machine key, producing a model with
        # wrong machine identities. Treat DB-unavailable here as a loud error.
        connection = get_connection()
        if not connection:
            obs.log_event("import_error", site=site_name, job="import",
                          stage="db_connect", error="DB unavailable: cannot resolve machine identities")
            set_import_status(
                file_base_name, "error", 0,
                "Database unavailable: cannot resolve machine identities for import"
            )
            return
        # C1/H3: wrap DB usage in try/finally and use a context-managed cursor so the
        # connection and cursor always close, even when a query raises.
        try:
            with connection.cursor() as cursor:
                if unique_ip_addresses:
                    # Use batch query with IN clause for better performance
                    placeholders = ','.join(['%s'] * len(unique_ip_addresses))
                    ip_list = list(unique_ip_addresses)
                    cursor.execute(
                        f"SELECT `IPAddress`, `Machine Unique Id`, `TypeName`, `Name` FROM machines WHERE `IPAddress` IN ({placeholders})",
                        ip_list
                    )
                    results = cursor.fetchall()
                    for row in results:
                        ip_address, machine_unique_id, type_name, name = row
                        machine_types[ip_address] = {
                            "machine_unique_id": machine_unique_id,
                            "type_name": type_name,
                            "name": name
                        }
                        print(f"[Import] IPAddress {ip_address}: Machine Unique Id = {machine_unique_id}, TypeName = {type_name}, Name = {name}", flush=True)

                    # Log IP addresses not found in database
                    found_ips = set(machine_types.keys())
                    missing_ips = unique_ip_addresses - found_ips
                    for ip in missing_ips:
                        print(f"[Import] IPAddress {ip}: Not found in database", flush=True)
        finally:
            connection.close()

        for ip_address in unique_ip_addresses:
            machine_info = machine_types.get(ip_address, {})
            machines[ip_address] = {
                "machine_unique_id": machine_info.get("machine_unique_id", ip_address),
                "name": machine_info.get("name", f"Machine_{ip_address}"),
                "site_name": site_name,
                "type_name": machine_info.get("type_name", "Unknown")
            }
            print(f"[Import] Created machine entry: {machines[ip_address]}", flush=True)

        # Load machine templates and machines list
        machine_templates = load_machine_templates(MACHINE_TEMPLATES_PATH)
        machines_list = load_machines_list(MACHINES_LIST_PATH)

        # Process site with imported telemetry data and precomputed zones
        set_import_status(file_base_name, "processing", 40, "Processing site data and generating simulation files...")
        obs.log_event("import_process_site_start", site=site_name, job="import",
                      stage="process_site", file_base_name=file_base_name)
        result = process_site(
            cursor=None,  # No database cursor needed for imported data
            site_name=site_name,
            machines=machines,
            output_dir=OUTPUT_DIR,
            limit=config.get('limit', DEFAULT_CONFIG['data_fetching']['limit']),
            sample_interval=sample_interval,
            grid_size=config.get('grid_size', DEFAULT_CONFIG['road_detection']['grid_size']),
            min_density=config.get('min_density', DEFAULT_CONFIG['road_detection']['min_density']),
            simplify_epsilon=config.get('simplify_epsilon', DEFAULT_CONFIG['road_detection']['simplify_epsilon']),
            max_node_distance=config.get('max_node_distance', DEFAULT_CONFIG['road_detection']['max_node_distance']),
            merge_tolerance=config.get('merge_tolerance', DEFAULT_CONFIG['road_detection']['merge_tolerance']),
            zone_grid_size=config.get('zone_grid_size', DEFAULT_CONFIG['zone_detection']['grid_size']),
            zone_min_stops=config.get('zone_min_stops', DEFAULT_CONFIG['zone_detection']['min_stop_count']),
            sim_time=config.get('sim_time', DEFAULT_CONFIG['simulation']['sim_time']),
            machine_templates=machine_templates,
            machines_list=machines_list,
            telemetry_data=telemetry_data,
            coordinates_in_meters=True,  # Import data has coordinates in meters
            precomputed_zones=zones if zones else None,
            output_base_name=file_base_name,  # Use import filename for output naming
            export_model=export_model,
            export_simulation=export_simulation,
            export_routes_excel=export_routes_excel,
            material=config.get('material', DEFAULT_MATERIAL),
        )

        if result:
            # Convert absolute paths to relative filenames
            files = {}
            for key, path in result.items():
                if os.path.exists(path):
                    files[key] = os.path.basename(path)

            obs.metrics.observe("records_processed", len(records))
            obs.log_event("import_complete", site=site_name, job="import",
                          stage="done", files=list(files.keys()))
            set_import_status(
                file_base_name,
                "completed",
                100,
                "Import and export completed successfully",
                files
            )
        else:
            obs.log_event("import_error", site=site_name, job="import",
                          stage="process_site", error="process_site returned None")
            set_import_status(file_base_name, "error", 0, "Failed to generate files")

    except Exception as e:
        import traceback
        obs.log_event("import_error", site=site_name, job="import",
                      stage="exception", error=str(e))
        traceback.print_exc()
        set_import_status(file_base_name, "error", 0, f"Error: {str(e)}")


def process_export(
    site_name: str,
    limit: int,
    sample_interval: int,
    grid_size: float,
    min_density: int,
    simplify_epsilon: float,
    max_node_distance: float,
    merge_tolerance: float,
    zone_grid_size: float,
    zone_min_stops: int,
    sim_time: int,
    export_model: bool = True,
    export_simulation: bool = True,
    export_routes_excel: bool = False,
    material: str = DEFAULT_MATERIAL,
    zone_materials: Optional[Dict[int, str]] = None,
):
    """Process export in background thread."""
    obs.metrics.incr("export_count")
    obs.log_event("export_start", site=site_name, job="export", stage="start")
    _t0 = time.time()
    try:
        set_export_status(site_name, "processing", 0, "Connecting to database...")

        connection = get_connection()
        if not connection:
            set_export_status(site_name, "error", 0, "Failed to connect to database")
            obs.metrics.incr("export_failures")
            obs.log_event("export_error", site=site_name, job="export", stage="db_connect",
                          error="Failed to connect to database")
            return

        try:
            # H3: context-managed cursor so it always closes.
            with connection.cursor() as cursor:
                # Fetch machines
                set_export_status(site_name, "processing", 10, "Fetching machine information...")
                machines = fetch_machines(cursor, site_name)

                if not machines:
                    set_export_status(site_name, "error", 0, f"No machines found for site: {site_name}")
                    obs.metrics.incr("export_failures")
                    obs.log_event("export_error", site=site_name, job="export", stage="fetch_machines",
                                  error="No machines found")
                    return

                # Load machine templates and machines list
                machine_templates = load_machine_templates(MACHINE_TEMPLATES_PATH)
                machines_list = load_machines_list(MACHINES_LIST_PATH)

                # Process site
                set_export_status(site_name, "processing", 20, "Processing site data...")
                result = process_site(
                    cursor=cursor,
                    site_name=site_name,
                    machines=machines,
                    output_dir=OUTPUT_DIR,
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
                    export_model=export_model,
                    export_simulation=export_simulation,
                    export_routes_excel=export_routes_excel,
                    material=material,
                    zone_materials=zone_materials,
                )

                _duration_ms = (time.time() - _t0) * 1000
                obs.metrics.observe("export_duration_last", _duration_ms)

                if result:
                    # Convert absolute paths to relative filenames
                    files = {}
                    for key, path in result.items():
                        if os.path.exists(path):
                            files[key] = os.path.basename(path)

                    # Surface detected load zones to the frontend. Prefer model.json
                    # (carries detected_location → non-null hint); fall back to
                    # des_inputs.json.gz when model was not produced (export_model=False).
                    # Read-only: NOT serialized back into any artifact (G binding).
                    load_zones_summary = _pick_load_zones_summary(
                        result.get("model"),
                        result.get("des_inputs"),
                    )

                    set_export_status(
                        site_name,
                        "completed",
                        100,
                        "Export completed successfully",
                        files,
                        load_zones=load_zones_summary,
                    )
                    obs.log_event("export_complete", site=site_name, job="export",
                                  stage="done", duration_ms=_duration_ms)
                else:
                    set_export_status(site_name, "error", 0, "Failed to generate files")
                    obs.metrics.incr("export_failures")
                    obs.log_event("export_error", site=site_name, job="export",
                                  stage="process_site", error="No result returned",
                                  duration_ms=_duration_ms)

        finally:
            connection.close()

    except Exception as e:
        _duration_ms = (time.time() - _t0) * 1000
        obs.metrics.incr("export_failures")
        obs.metrics.observe("export_duration_last", _duration_ms)
        obs.log_event("export_error", site=site_name, job="export", stage="exception",
                      error=str(e), duration_ms=_duration_ms)
        set_export_status(site_name, "error", 0, f"Error: {str(e)}")


# ---------------------------------------------------------------------------
# Web layer (Litestar)
# ---------------------------------------------------------------------------

class _HttpError(Exception):
    """Carries an HTTP status + JSON body out of the synchronous import worker."""

    def __init__(self, status: int, body: dict):
        super().__init__(body.get("error", "error"))
        self.status = status
        self.body = body


def _json(data: dict, status: int = 200) -> Response:
    """jsonify(data), status -> Litestar Response (serialized via msgspec)."""
    return Response(content=data, media_type=MediaType.JSON, status_code=status)


def _file_response(file_path: str, filename: str) -> Response:
    """Read a file into memory, delete it from disk, and return it as a download."""
    with open(file_path, 'rb') as f:
        file_bytes = f.read()

    # Delete file after reading to optimize disk space
    try:
        os.remove(file_path)
        print(f"[Cleanup] Deleted file after reading: {filename}", flush=True)
    except Exception as e:
        print(f"[Cleanup] Failed to delete file {filename}: {e}", flush=True)

    # Determine mimetype based on file extension
    if filename.endswith('.gz'):
        mimetype = 'application/gzip'
    elif filename.endswith('.xlsx'):
        mimetype = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    else:
        mimetype = 'application/json'

    return Response(
        content=file_bytes,
        media_type=mimetype,
        headers={"content-disposition": f'attachment; filename="{filename}"'},
    )


def _remove_subscriber(key: str, q: Queue):
    if key in sse_subscribers and q in sse_subscribers[key]:
        sse_subscribers[key].remove(q)


@get("/api/materials")
async def get_materials() -> Response:
    """Get list of available materials derived from the module-level MATERIALS catalog."""
    mats = MATERIALS.get("materials", []) if MATERIALS else []
    return _json({"materials": [
        {"name": m["name"], "display_name": m.get("display_name", m["name"])}
        for m in mats
    ]})


@get("/api/sites")
async def get_sites() -> Response:
    """Get list of available sites."""
    try:
        connection = get_connection()
        if not connection:
            return _json({"error": "Failed to connect to database"}, 500)

        try:
            # H3: context-managed cursor so it always closes.
            with connection.cursor() as cursor:
                sites = fetch_sites(cursor)
            return _json({"sites": sites}, 200)
        finally:
            connection.close()
    except Exception as e:
        return _json({"error": str(e)}, 500)


@post("/api/export")
async def export_files(data: Dict[str, Any]) -> Response:
    """Export model/simulation files for a site."""
    try:
        site_name = data.get('site_name')

        if not site_name:
            return _json({"error": "site_name is required"}, 400)

        # Check if export is already in progress
        status = get_export_status(site_name)
        if status["status"] == "processing":
            return _json({
                "error": "Export already in progress",
                "status": status
            }, 409)

        # Get configuration from request or use defaults
        config = data.get('config', {})
        limit = config.get('limit', DEFAULT_CONFIG['data_fetching']['limit'])
        sample_interval = config.get('sample_interval', DEFAULT_CONFIG['data_fetching']['sample_interval'])
        grid_size = config.get('grid_size', DEFAULT_CONFIG['road_detection']['grid_size'])
        min_density = config.get('min_density', DEFAULT_CONFIG['road_detection']['min_density'])
        simplify_epsilon = config.get('simplify_epsilon', DEFAULT_CONFIG['road_detection']['simplify_epsilon'])
        max_node_distance = config.get('max_node_distance', DEFAULT_CONFIG['road_detection']['max_node_distance'])
        merge_tolerance = config.get('merge_tolerance', DEFAULT_CONFIG['road_detection']['merge_tolerance'])
        zone_grid_size = config.get('zone_grid_size', DEFAULT_CONFIG['zone_detection']['grid_size'])
        zone_min_stops = config.get('zone_min_stops', DEFAULT_CONFIG['zone_detection']['min_stop_count'])
        sim_time = config.get('sim_time', DEFAULT_CONFIG['simulation']['sim_time'])

        # Get export file type options (default both to True)
        export_model = data.get('export_model', True)
        export_simulation = data.get('export_simulation', True)
        export_routes_excel = data.get('export_routes_excel', False)

        # At least one type must be selected
        if not export_model and not export_simulation and not export_routes_excel:
            return _json({"error": "At least one export type must be selected"}, 400)

        # Validate material name before starting the background job (Task 4).
        material, material_err = _resolve_material((config or {}).get("material"))
        if material_err:
            return material_err

        # Validate per-zone material VALUES before starting the background job (G).
        # KEYS are not checked here (load zones unknown until detection runs).
        zone_materials, zm_err = _validate_zone_materials((config or {}).get("zone_materials"))
        if zm_err is not None:
            return zm_err

        # Validate numeric config params before starting the background job (C-f2).
        config_ok, config_err = _validate_export_config(config or {})
        if not config_ok:
            return config_err

        # Start export in background thread
        thread = threading.Thread(
            target=process_export,
            args=(
                site_name,
                limit,
                sample_interval,
                grid_size,
                min_density,
                simplify_epsilon,
                max_node_distance,
                merge_tolerance,
                zone_grid_size,
                zone_min_stops,
                sim_time,
                export_model,
                export_simulation,
                export_routes_excel,
                material,
                zone_materials,
            )
        )
        # Set "processing" SYNCHRONOUSLY before returning 202, so a same-site
        # re-export overwrites any stale "completed" status from a prior run.
        # Otherwise the SSE stream's first frame (which yields the current status
        # on connect) would replay the previous run's "completed" + old files,
        # and the frontend would render a false completion for the new job.
        set_export_status(site_name, "processing", 0, "Export queued...")

        thread.daemon = True
        thread.start()

        return _json({
            "message": "Export started",
            "site_name": site_name
        }, 202)

    except Exception as e:
        return _json({"error": str(e)}, 500)


@get("/api/export/status/{site_name:str}")
async def get_export_status_endpoint(site_name: Annotated[str, Parameter()]) -> Response:
    """Get export status for a site."""
    return _json(get_export_status(site_name), 200)


@get("/api/export/events/{site_name:str}")
async def export_events_sse(site_name: Annotated[str, Parameter()]) -> ServerSentEvent:
    """SSE endpoint for real-time export status updates."""
    async def event_stream():
        q = Queue()
        key = f"export:{site_name}"
        sse_subscribers.setdefault(key, []).append(q)

        # Send current status immediately
        current = get_export_status(site_name)
        yield json.dumps(current)

        # If already completed or error, no need to wait for more events
        if current.get("status") in ("completed", "error"):
            _remove_subscriber(key, q)
            return

        try:
            while True:
                # Poll the cross-thread queue without blocking the event loop.
                try:
                    data = await asyncio.to_thread(q.get, True, 1.0)
                except Empty:
                    continue
                yield data
                # Stop if completed or error
                if json.loads(data).get("status") in ("completed", "error"):
                    break
        finally:
            _remove_subscriber(key, q)

    return ServerSentEvent(event_stream())


@get("/api/export/download/{site_name:str}/{file_type:str}")
async def download_file(site_name: Annotated[str, Parameter()], file_type: Annotated[str, Parameter()]) -> Response:
    """Download exported file."""
    try:
        # Validate file type
        valid_types = ['model', 'des_inputs', 'ledger', 'routes_excel']
        if file_type not in valid_types:
            return _json({"error": f"Invalid file type. Must be one of: {valid_types}"}, 400)

        # Get status to find filename
        status = get_export_status(site_name)
        if status["status"] != "completed":
            return _json({"error": "Export not completed"}, 400)

        filename = status["files"].get(file_type)
        if not filename:
            return _json({"error": f"File {file_type} not found"}, 404)

        file_path = os.path.join(OUTPUT_DIR, filename)
        if not os.path.exists(file_path):
            return _json({"error": "File not found on server"}, 404)

        return _file_response(file_path, filename)

    except Exception as e:
        return _json({"error": str(e)}, 500)


def _extract_and_parse(saved_files, temp_upload_dir, site_name, temp_base):
    """Synchronous worker: extract zips (zip-bomb guarded) and run the parser.

    Returns (file_paths, parse_result, records). Raises _HttpError to surface an
    HTTP status + body to the async handler. Runs off the event loop via to_thread.
    """
    file_paths = []
    for file_path, filename in saved_files:
        # Check if it's a zip file
        if filename.lower().endswith('.zip'):
            # Extract zip file - use short directory name to avoid Windows MAX_PATH (260) limit
            extract_dir = os.path.join(temp_upload_dir, f"e{len(file_paths)}")
            os.makedirs(extract_dir, exist_ok=True)

            try:
                with zipfile.ZipFile(file_path, 'r') as zip_ref:
                    # Count valid files for progress bar
                    valid_files = [
                        zi for zi in zip_ref.infolist()
                        if not zi.is_dir() and not zi.filename.lower().endswith('.zip')
                    ]
                    total_files = len(valid_files)
                    print(f"\n[ZIP] Extracting {total_files} files from {filename}")

                    # Extract files one by one with short names to avoid MAX_PATH limit
                    file_idx = 0
                    total_decompressed = 0  # zip-bomb guard (C2)
                    for zip_info in tqdm(valid_files, desc="Extracting", unit="file"):
                        # Get original extension
                        orig_name = os.path.basename(zip_info.filename)
                        _, ext = os.path.splitext(orig_name)

                        # Create short filename: f0.dat, f1.dat, etc.
                        short_name = f"f{file_idx}{ext}"
                        target_path = os.path.join(extract_dir, short_name)

                        # Extract in chunks, counting ACTUAL decompressed bytes so a
                        # zip bomb (lying about file_size) can't exhaust disk (C2).
                        with zip_ref.open(zip_info) as src, open(target_path, 'wb') as dst:
                            while True:
                                chunk = src.read(8 * 1024 * 1024)
                                if not chunk:
                                    break
                                total_decompressed += len(chunk)
                                if total_decompressed > MAX_DECOMPRESSED_SIZE:
                                    raise _HttpError(400, {"error": (
                                        "Decompressed archive exceeds the "
                                        f"{MAX_DECOMPRESSED_SIZE // (1024*1024)} MB limit"
                                    )})
                                dst.write(chunk)

                        file_paths.append(target_path)
                        file_idx += 1
            except zipfile.BadZipFile:
                raise _HttpError(400, {"error": f"Invalid zip file: {filename}"})
        else:
            file_paths.append(file_path)

    if not file_paths:
        raise _HttpError(400, {"error": "No valid files found"})

    # Parse files using gateway parser
    # Pass temp_base to avoid Windows MAX_PATH (260) limit
    parse_result = parse_gateway_files(
        site_name=site_name,
        file_paths=file_paths,
        parser_exe_path=EXECUTE_FILE_PATH,
        temp_base_dir=temp_base
    )

    # Check if parsing was successful
    if "error" in parse_result:
        raise _HttpError(400, {
            "success": False,
            "error": parse_result.get("error"),
            "details": parse_result.get("details", [])
        })

    # Process parser output using same logic as parse_gateway_messages.py
    # Returns list of dicts with database column names
    records = process_parser_output(parse_result)
    return file_paths, parse_result, records


@post("/api/import")
async def import_files(request: Request) -> Response:
    """
    Import and parse raw data files.

    Accepts:
    - Single ZIP file containing raw data files (multipart field "files")

    Form fields:
    - export: If "true", will also export simulation files after import

    Returns parsed JSON data, or starts export process if export=true.
    """
    try:
        form = await request.form()

        # Check if files are in request
        files = form.getall("files", [])
        files = [f for f in files if getattr(f, "filename", None) is not None]
        if not files:
            return _json({"error": "No files provided"}, 400)
        if not files[0].filename:
            return _json({"error": "No files selected"}, 400)

        # Validate: only accept single .zip file
        if len(files) != 1:
            return _json({"error": "Please upload exactly one ZIP file"}, 400)
        if not files[0].filename.lower().endswith('.zip'):
            return _json({"error": "Only ZIP files are allowed"}, 400)

        # Get site_name from form data (optional, default to "DefaultSite")
        site_name = form.get('site_name', 'DefaultSite')

        # Get output_base_name from form data (used for output file naming)
        # This allows naming output files based on input filename (e.g., ABC.zip -> ABC_model.json)
        # M1: this is a user-supplied value that flows into output filenames, so run it
        # through secure_filename at the API boundary to strip traversal sequences and
        # path separators. secure_filename("") -> "", so normalize an empty result back
        # to None to preserve the site_name fallback.
        output_base_name = form.get('output_base_name', None)
        if output_base_name:
            output_base_name = secure_filename(output_base_name) or None

        # Check if export is requested
        export_after_import = str(form.get('export', 'false')).lower() == 'true'

        # Get export configuration from form data (optional)
        config = {}
        export_model = True
        export_simulation = True
        export_routes_excel = False
        if export_after_import:
            config = {
                'limit': int(form.get('limit', DEFAULT_CONFIG['data_fetching']['limit'])),
                'sample_interval': int(form.get('sample_interval', DEFAULT_CONFIG['data_fetching']['sample_interval'])),
                'grid_size': float(form.get('grid_size', DEFAULT_CONFIG['road_detection']['grid_size'])),
                'min_density': int(form.get('min_density', DEFAULT_CONFIG['road_detection']['min_density'])),
                'simplify_epsilon': float(form.get('simplify_epsilon', DEFAULT_CONFIG['road_detection']['simplify_epsilon'])),
                'zone_grid_size': float(form.get('zone_grid_size', DEFAULT_CONFIG['zone_detection']['grid_size'])),
                'zone_min_stops': int(form.get('zone_min_stops', DEFAULT_CONFIG['zone_detection']['min_stop_count'])),
                'sim_time': int(form.get('sim_time', DEFAULT_CONFIG['simulation']['sim_time'])),
            }
            # Get export file type options
            export_model = str(form.get('export_model', 'true')).lower() == 'true'
            export_simulation = str(form.get('export_simulation', 'true')).lower() == 'true'
            export_routes_excel = str(form.get('export_routes_excel', 'false')).lower() == 'true'

            # At least one type must be selected
            if not export_model and not export_simulation and not export_routes_excel:
                return _json({"error": "At least one export type must be selected"}, 400)

            # Validate material name before any file work (Task 4).
            import_material, material_err = _resolve_material(form.get("material"))
            if material_err:
                return material_err
            config["material"] = import_material

        # Validate parser executable
        if not EXECUTE_FILE_PATH or not os.path.exists(EXECUTE_FILE_PATH):
            return _json({
                "error": "Parser executable not found. Please configure EXECUTE_FILE_PATH in .env"
            }, 500)

        # Create temporary directory for uploaded files
        # Use TEMP_DIR from env or system temp to avoid Windows MAX_PATH (260) limit
        temp_base = TEMP_DIR if TEMP_DIR else None
        if temp_base and not os.path.exists(temp_base):
            os.makedirs(temp_base, exist_ok=True)
        temp_upload_dir = tempfile.mkdtemp(prefix='imp_', dir=temp_base)
        saved_files = []

        try:
            # Stream uploaded files to disk, enforcing the upload size cap (C2).
            chunk_size = 64 * 1024 * 1024  # 64MB
            total_uploaded = 0
            for file in files:
                if not file.filename:
                    continue

                filename = secure_filename(file.filename)
                file_path = os.path.join(temp_upload_dir, filename)

                with open(file_path, 'wb') as f:
                    while True:
                        chunk = await file.read(chunk_size)
                        if not chunk:
                            break
                        total_uploaded += len(chunk)
                        if total_uploaded > MAX_UPLOAD_SIZE:
                            return _json({"error": (
                                f"Upload exceeds the {MAX_UPLOAD_SIZE // (1024*1024)} MB limit"
                            )}, 413)
                        f.write(chunk)

                saved_files.append((file_path, filename))

            # Extract + parse (synchronous; the external parser dominates the wall
            # time here). Single-worker PoC, so we accept blocking this request.
            try:
                file_paths, parse_result, records = _extract_and_parse(
                    saved_files, temp_upload_dir, site_name, temp_base
                )
            except _HttpError as he:
                return _json(he.body, he.status)

            if export_after_import:
                # Use output_base_name for SSE key and file naming
                sse_key = output_base_name if output_base_name else site_name

                # Start export in background thread
                thread = threading.Thread(
                    target=process_import_and_export,
                    args=(
                        site_name,
                        parse_result,
                        records,
                        config,
                        output_base_name,  # Pass output_base_name for file naming
                        export_model,
                        export_simulation,
                        export_routes_excel,
                    )
                )
                thread.daemon = True
                thread.start()

                return _json({
                    "success": True,
                    "message": "Import completed, export started",
                    "site_name": site_name,
                    "output_base_name": sse_key,  # Return the key for SSE subscription
                    "files_processed": len(file_paths),
                    "records_count": len(records),
                    "export_status": "processing"
                }, 202)

            # Prepare response matching parse_gateway_messages.py output format
            response_data = {
                "success": True,
                "site_name": site_name,
                "files_processed": len(file_paths),
                "records_count": len(records),
                "records": records
            }

            return _json(response_data, 200)

        finally:
            # Cleanup temporary directory
            try:
                shutil.rmtree(temp_upload_dir, ignore_errors=True)
            except Exception:
                pass

    except Exception as e:
        return _json({"error": str(e)}, 500)


@get("/api/import/status/{site_name:str}")
async def get_import_status_endpoint(site_name: Annotated[str, Parameter()]) -> Response:
    """Get import+export status for a site."""
    return _json(get_import_status(site_name), 200)


@get("/api/import/events/{site_name:str}")
async def import_events_sse(site_name: Annotated[str, Parameter()]) -> ServerSentEvent:
    """SSE endpoint for real-time import status updates."""
    async def event_stream():
        q = Queue()
        key = f"import:{site_name}"
        sse_subscribers.setdefault(key, []).append(q)

        # Send current status immediately
        current = get_import_status(site_name)
        yield json.dumps(current)

        # If already completed or error, no need to wait for more events
        if current.get("status") in ("completed", "error"):
            _remove_subscriber(key, q)
            return

        try:
            while True:
                # Poll the cross-thread queue without blocking the event loop.
                try:
                    data = await asyncio.to_thread(q.get, True, 1.0)
                except Empty:
                    continue
                yield data
                # Stop if completed or error
                if json.loads(data).get("status") in ("completed", "error"):
                    break
        finally:
            _remove_subscriber(key, q)

    return ServerSentEvent(event_stream())


@get("/api/import/download/{site_name:str}/{file_type:str}")
async def download_imported_file(site_name: Annotated[str, Parameter()], file_type: Annotated[str, Parameter()]) -> Response:
    """
    Download exported file from import.

    Args:
        site_name: The output_base_name used during import (e.g., "ABC" for ABC.zip)
        file_type: One of 'model', 'des_inputs', 'ledger', 'routes_excel'
    """
    try:
        # Validate file type
        valid_types = ['model', 'des_inputs', 'ledger', 'routes_excel']
        if file_type not in valid_types:
            return _json({"error": f"Invalid file type. Must be one of: {valid_types}"}, 400)

        # Get status to find filename
        status = get_import_status(site_name)
        if status["status"] != "completed":
            return _json({"error": "Import/export not completed"}, 400)

        filename = status["files"].get(file_type)
        if not filename:
            return _json({"error": f"File {file_type} not found"}, 404)

        file_path = os.path.join(OUTPUT_DIR, filename)
        if not os.path.exists(file_path):
            return _json({"error": "File not found on server"}, 404)

        return _file_response(file_path, filename)

    except Exception as e:
        return _json({"error": str(e)}, 500)


@get("/api/health")
async def health_check() -> Response:
    """Health check endpoint."""
    return _json({"status": "ok"}, 200)


@get("/api/metrics")
async def get_metrics() -> Response:
    """Return a read-only snapshot of in-memory process metrics (JSON)."""
    return _json(obs.metrics.snapshot(), 200)


app = Litestar(
    route_handlers=[
        get_materials,
        get_sites,
        export_files,
        get_export_status_endpoint,
        export_events_sse,
        download_file,
        import_files,
        get_import_status_endpoint,
        import_events_sse,
        download_imported_file,
        health_check,
        get_metrics,
    ],
    cors_config=CORSConfig(allow_origins=_cors_origins),
)


if __name__ == '__main__':
    # Dev entrypoint: serve the ASGI app with granian. Bind to localhost by default;
    # override HOST/PORT via env. Production uses `granian` on the CLI (see Dockerfile).
    from granian import Granian
    from granian.constants import Interfaces

    host = os.environ.get('HOST', '127.0.0.1')
    port = int(os.environ.get('PORT', 5001))
    Granian(
        "app:app",
        address=host,
        port=port,
        interface=Interfaces.ASGI,
    ).serve()
