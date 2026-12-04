from flask import Blueprint, request, jsonify
from flask_cors import CORS
import numpy as np
import pyhf

from celery import shared_task
from celery.result import AsyncResult

api_bp = Blueprint('api_bp', __name__, url_prefix='/api/v1')
CORS(api_bp)

@api_bp.route('/', methods=['GET'])
def home():
    return "Welcome to the WorkspaceExplorer API!", 200

@api_bp.route('/workspace', methods=['POST'])
def post_workspace():
    payload = request.json
    spec = payload.get("workspace")
    if not spec:
        return "FAILURE", 400
    workspace = pyhf.Workspace(spec)
    result = fit_workspace.delay(workspace.model(), workspace.data(workspace.model()))
    return {"result_id": result.id}


@api_bp.get("/workspace/<id>")
def fit_result(id: str) -> dict[str, object]:
    result = AsyncResult(id)
    return {
        "ready": result.ready(),
        "successful": result.successful(),
        "value": result.result if result.ready() else None,
    }


def fit(model, data):
    # maximum likelihood fit with MINUIT, as cabinetry.fit.fit did before
    pyhf.set_backend("numpy", pyhf.optimize.minuit_optimizer(verbose=0))
    result, correlations, result_obj = pyhf.infer.mle.fit(
        data,
        model,
        return_uncertainties=True,
        return_correlations=True,
        return_result_obj=True,
    )
    # MINUIT reports a non-zero error for fixed parameters, set it to 0
    uncertainty = np.where(result_obj.minuit.fixed, 0.0, result[:, 1])
    return {
        "bestfit": result[:, 0].tolist(),
        "uncertainty": uncertainty.tolist(),
        "correlations": correlations.tolist(),
        "labels": model.config.par_names,
    }


@shared_task(ignore_result=False)
def fit_workspace(model, data):
    try:
        return fit(model, data)
    except Exception as e:
        return repr(e)