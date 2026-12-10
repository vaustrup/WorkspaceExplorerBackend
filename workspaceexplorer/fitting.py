"""Patching and fitting pyhf workspaces."""

import numpy as np
import pyhf


class WorkspaceError(ValueError):
    """The workspace cannot be patched or fitted; the message is meant for the user."""


def apply_patch(spec, patchset):
    """The pyhf workspace with the single patch of patchset (e.g. a signal
    point) applied, as a JSON-serialisable dict.

    The patchset checks a digest of the workspace, so spec has to be parsed
    from the original file: re-serialised JSON (e.g. 1.0 written as 1) does
    not match.
    """
    try:
        patches = pyhf.PatchSet(patchset)
        if len(patches.patches) != 1:
            raise WorkspaceError("give exactly one patch")
        # apply checks that the patchset was made for this workspace
        return dict(patches.apply(pyhf.Workspace(spec), patches.patches[0].name))
    except pyhf.exceptions.PatchSetVerificationError as e:
        raise WorkspaceError("the patchset was not made for this workspace") from e
    except WorkspaceError:
        raise
    except Exception as e:
        raise WorkspaceError(f"the patch cannot be applied: {e}") from e


def model_and_data(spec):
    """The pyhf model and data of the workspace's first measurement."""
    try:
        workspace = pyhf.Workspace(spec)
        model = workspace.model()
        return model, workspace.data(model)
    except Exception as e:
        raise WorkspaceError(f"the workspace is not a valid pyhf workspace: {e}") from e


def fit(model, data):
    """Maximum likelihood fit with MINUIT, as cabinetry.fit.fit did before."""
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
