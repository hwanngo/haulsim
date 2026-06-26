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

from backend.api.jobs import (
    OUTPUT_DIR, REFERENCE_DATA_PATH, TEMP_DIR, MATERIALS,
    export_status, import_status, sse_subscribers, _status_lock, MAX_STATUS_ENTRIES,
    get_export_status, set_export_status, get_import_status, set_import_status,
    _store_status, _notify_sse, _remove_subscriber,
    json_error, file_response, HttpError,
    resolve_material, validate_zone_materials, validate_export_config,
    load_zones_summary_from_des_inputs, load_zones_summary_from_model, pick_load_zones_summary,
    sse_response, serve_job_file,
)
from backend.api.exports import ExportController
from backend.api.imports import ImportController

# Backward-compatibility aliases for names the test suite references with underscores
_load_zones_summary_from_des_inputs = load_zones_summary_from_des_inputs
_load_zones_summary_from_model = load_zones_summary_from_model
_pick_load_zones_summary = pick_load_zones_summary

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

EXECUTE_FILE_PATH = resolve_path(EXECUTE_FILE_PATH, "../executables")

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


# ---------------------------------------------------------------------------
# Web layer (Litestar)
# ---------------------------------------------------------------------------

# Backward-compat aliases for old underscore names still used in this module
_HttpError = HttpError
_json = json_error
_file_response = file_response
_resolve_material = resolve_material
_validate_zone_materials = validate_zone_materials
_validate_export_config = validate_export_config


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
        ExportController,
        ImportController,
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
