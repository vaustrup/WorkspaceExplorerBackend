"""Loading workspaces from HEPData.

HEPData publishes likelihoods as single JSON files or as archives (.tar.gz,
.zip) that contain several workspaces and patchsets. The frontend cannot
download them itself (HEPData does not allow cross-origin requests for all
files, and archives cannot be unpacked in the browser), so the backend does it.
"""

import io
import json
import re
import tarfile
import threading
import urllib.error
import urllib.request
import zipfile
from collections import OrderedDict

import pyhf

HEPDATA = "https://www.hepdata.net"
# HEPData lets this User-Agent past its Cloudflare bot protection
HEADERS = {"User-Agent": "WorkspaceExplorer"}
TIMEOUT = 120
MAX_DOWNLOAD = 500 * 1024 * 1024
MAX_UNPACKED = 2 * 1024 * 1024 * 1024


class HEPDataError(Exception):
    """A HEPData request failed; the message is meant for the user."""

    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def _get(url):
    request = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            content = response.read(MAX_DOWNLOAD + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise HEPDataError("HEPData has no such record or file", status=404) from e
        raise HEPDataError(f"HEPData answered with status {e.code}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise HEPDataError(f"HEPData could not be reached: {e}") from e
    if len(content) > MAX_DOWNLOAD:
        raise HEPDataError("the file on HEPData is too large to be loaded", status=413)
    return content


# HEPData resource types of likelihoods: pyhf JSON is published as
# "HistFactory" (HS3 files, type "HS3", are not supported yet)
LIKELIHOOD_TYPES = ("HistFactory",)


def record_resources(inspire_id):
    """The likelihood resources of a HEPData record, as [{id, filename}]."""
    data = _get(f"{HEPDATA}/record/ins{inspire_id}?format=json&light=true")
    try:
        analyses = json.loads(data)["record"]["analyses"]
    except (ValueError, KeyError, TypeError) as e:
        raise HEPDataError("HEPData returned an unexpected answer") from e
    resources = []
    for analysis in analyses:
        match = re.search(r"/record/resource/(\d+)", analysis.get("analysis", ""))
        if analysis.get("type") in LIKELIHOOD_TYPES and match:
            resources.append({"id": match.group(1), "filename": analysis.get("filename", "")})
    return resources


def _unpack(data):
    """The JSON files in a downloaded resource, as {path: bytes}."""
    files = {}
    total = 0

    def add(path, content):
        nonlocal total
        total += len(content)
        if total > MAX_UNPACKED:
            raise HEPDataError("the archive on HEPData is too large to be loaded", status=413)
        files[path] = content

    if data[:2] == b"\x1f\x8b" or tarfile.is_tarfile(io.BytesIO(data)):
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            for member in archive:
                if member.isfile() and member.name.endswith(".json"):
                    add(member.name.removeprefix("./"), archive.extractfile(member).read())
    elif zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in archive.namelist():
                if name.endswith(".json"):
                    add(name, archive.read(name))
    else:
        add("", data)
    # macOS adds "._" metadata files to archives
    return {p: c for p, c in files.items() if not p.split("/")[-1].startswith("._")}


class _Cache:
    """The last few downloaded resources, so that choosing patches does not
    download an archive again for every request."""

    def __init__(self, size=3):
        self.size = size
        self.entries = OrderedDict()
        self.lock = threading.Lock()

    def get(self, resource_id):
        with self.lock:
            if resource_id in self.entries:
                self.entries.move_to_end(resource_id)
                return self.entries[resource_id]
        files = _unpack(_get(f"{HEPDATA}/record/resource/{resource_id}?view=true"))
        with self.lock:
            self.entries[resource_id] = files
            while len(self.entries) > self.size:
                self.entries.popitem(last=False)
        return files


_cache = _Cache()


def _kind(spec):
    if not isinstance(spec, dict):
        return None
    if isinstance(spec.get("patches"), list) and isinstance(spec.get("metadata"), dict):
        return "patchset"
    if all(isinstance(spec.get(k), list) for k in ("channels", "observations", "measurements")):
        return "pyhf"
    if isinstance(spec.get("channels"), list):
        return "incomplete"
    return None


def _parse(content, path):
    try:
        return json.loads(content)
    except ValueError as e:
        raise HEPDataError(f'"{path}" is not valid JSON', status=422) from e


def resource_contents(resource_id, filename=""):
    """What a resource contains: its workspaces, incomplete workspaces (with
    channels, but without observations or measurements), and its patchsets.

    Each patchset is matched to the pyhf workspace it was made for by the
    checksum it stores, and lists its patches (names and label values) but
    not the patches themselves, which can be large.
    """
    files = _cache.get(resource_id)
    workspaces, incomplete, patchsets, digests = [], [], [], {}
    for path, content in files.items():
        spec = _parse(content, path or filename)
        kind = _kind(spec)
        path = path or filename
        if kind == "pyhf":
            workspaces.append({"path": path})
            digests[pyhf.utils.digest(spec)] = path
        elif kind == "incomplete":
            incomplete.append({"path": path})
        elif kind == "patchset":
            patchsets.append((path, spec))
    result = []
    for path, spec in patchsets:
        metadata = spec["metadata"]
        digest = (metadata.get("digests") or {}).get("sha256")
        result.append({
            "path": path,
            "description": metadata.get("description", ""),
            "workspace": digests.get(digest),
            "labels": metadata.get("labels", []),
            "patches": [
                {"name": p["metadata"]["name"], "values": p["metadata"].get("values", [])}
                for p in spec["patches"]
            ],
        })
    return {"workspaces": workspaces, "incomplete": incomplete, "patchsets": result}


def _file(files, path):
    key = "" if list(files) == [""] else path
    if key not in files:
        raise HEPDataError(f'the resource contains no file "{path}"', status=404)
    return _parse(files[key], path)


def single_patch(patchset, patch_name):
    """The patchset reduced to one patch, which is all that has to be sent around."""
    patches = [p for p in patchset.get("patches", []) if p.get("metadata", {}).get("name") == patch_name]
    if not patches:
        raise HEPDataError(f'the patchset has no patch "{patch_name}"', status=404)
    return {**patchset, "patches": patches}


def resource_workspace(resource_id, path, patchset_path=None, patch_name=None):
    """A workspace of a resource as (spec, kind, patchset): kind is "pyhf"
    if it is a pyhf workspace, patchset is the patch to apply to it, or None."""
    files = _cache.get(resource_id)
    spec = _file(files, path)
    if patchset_path is None:
        return spec, _kind(spec), None
    return spec, _kind(spec), single_patch(_file(files, patchset_path), patch_name)
