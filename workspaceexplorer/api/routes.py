import json

from flask import Blueprint, request
import pyhf
from flask_cors import CORS

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded
from celery.result import AsyncResult

from workspaceexplorer import FIT_TIME_LIMIT, hepdata
from workspaceexplorer.fitting import WorkspaceError, apply_patch, fit, model_and_data

api_bp = Blueprint('api_bp', __name__, url_prefix='/api/v1')
CORS(api_bp)

@api_bp.route('/', methods=['GET'])
def home():
    return "Welcome to the WorkspaceExplorer API!", 200

@api_bp.route('/patch', methods=['POST'])
def patch_workspace():
    """Apply a patchset with a single patch (e.g. a signal point) to a pyhf workspace.

    pyhf checks that the patchset belongs to the workspace with a checksum of
    its exact JSON, which a browser changes (it writes 1.0 as 1), so the
    workspace is given as the original file text in "workspace_json".
    """
    payload = request.json
    if not isinstance(payload, dict) or not isinstance(payload.get("workspace_json"), str):
        return {"error": "no workspace given"}, 400
    if not payload.get("patchset"):
        return {"error": "no patchset given"}, 400
    try:
        spec = json.loads(payload["workspace_json"])
    except ValueError:
        return {"error": "the workspace is not valid JSON"}, 400
    try:
        return {"workspace": apply_patch(spec, payload["patchset"])}
    except WorkspaceError as e:
        return {"error": str(e)}, 400


@api_bp.get('/hepdata/record/<int:inspire_id>')
def hepdata_record(inspire_id: int):
    """The pyhf likelihood resources of a HEPData record."""
    try:
        return {"resources": hepdata.record_resources(inspire_id)}
    except hepdata.HEPDataError as e:
        return {"error": str(e)}, e.status


@api_bp.get('/hepdata/resource/<int:resource_id>')
def hepdata_resource(resource_id: int):
    """The workspaces and patchsets in a HEPData resource (a file or an archive)."""
    try:
        return hepdata.resource_contents(resource_id, request.args.get("filename", ""))
    except hepdata.HEPDataError as e:
        return {"error": str(e)}, e.status


@api_bp.get('/hepdata/resource/<int:resource_id>/workspace')
def hepdata_workspace(resource_id: int):
    """One pyhf workspace of a HEPData resource, optionally with a patch applied.

    Query parameters: path (of the workspace in the resource), and optionally
    patchset (its path) and patch (the name of the patch).
    """
    path = request.args.get("path", "")
    patchset_path = request.args.get("patchset")
    patch = request.args.get("patch")
    if (patchset_path is None) != (patch is None):
        return {"error": "give both patchset and patch, or neither"}, 400
    try:
        spec, kind, patchset = hepdata.resource_workspace(resource_id, path, patchset_path, patch)
        if kind != "pyhf":
            return {"error": f'"{path}" is not a pyhf workspace'}, 400
        return {"workspace": spec if patchset is None else apply_patch(spec, patchset)}
    except hepdata.HEPDataError as e:
        return {"error": str(e)}, e.status
    except WorkspaceError as e:
        return {"error": str(e)}, 400


@api_bp.route('/workspace', methods=['POST'])
def post_workspace():
    payload = request.json
    spec = payload.get("workspace") if isinstance(payload, dict) else None
    if not spec:
        return {"error": "no workspace given"}, 400
    try:
        model, data = model_and_data(spec)
    except WorkspaceError as e:
        return {"error": str(e)}, 400
    result = fit_workspace.delay(model, data)
    return {"result_id": result.id}


@api_bp.get("/workspace/<id>")
def fit_result(id: str) -> dict[str, object]:
    result = AsyncResult(id)
    if result.failed():
        # e.g. the hard time limit killed the fit; the exception cannot be sent as JSON
        return {"ready": True, "successful": False, "value": {"error": f"the fit failed: {result.result!r}"[:500]}}
    return {
        "ready": result.ready(),
        "successful": result.successful(),
        "value": result.result if result.ready() else None,
    }


@shared_task(ignore_result=False)
def fit_workspace(model, data):
    # errors are returned as {"error": ...} for the frontend to show
    try:
        return fit(model, data)
    except SoftTimeLimitExceeded:
        limit = f"{FIT_TIME_LIMIT // 60} minutes" if FIT_TIME_LIMIT % 60 == 0 else f"{FIT_TIME_LIMIT} seconds"
        return {"error": f"the fit took longer than the limit of {limit}"}
    except pyhf.exceptions.FailedMinimization as e:
        return {"error": "the fit did not converge (" + str(e).splitlines()[0] + ")"}
    except Exception as e:
        return {"error": f"the fit failed: {e}"[:500]}
