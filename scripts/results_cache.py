"""
Per-dataset build cache for generate_results.py, so adding a dataset to a run
(or re-running one) recomputes that dataset only.

A dataset's expensive outputs (<id>.json and scores/<id>/ under
results/generated/<experiment>/) depend only on its own raw files, a few
per-dataset settings and the generator code. Each build stores, next to them
but outside the shipped tree (results/cache/<experiment>/<id>.json):

  * a fingerprint of those inputs, and
  * the dataset's small summaries — its manifest.json entry, its general.json
    record and its method variants — which are all the run-wide files
    (manifest.json, general.json, experiments.json) are rebuilt from.

The next build reuses a dataset whose fingerprint still matches and whose
outputs are still on disk, and recomputes the rest. The fingerprint covers:

  * the raw inputs, via run_source's input_stats(): Parquet manifests plus the
    size / mtime of the dataset's Parquet files, or every file of a CSV
    dataset's folder;
  * the resolved id / source / display name, the run's topline / detectors and
    whether the dataset ships every score batch (SCORE_ALL_BATCHES);
  * the code: an AST hash (comments and formatting ignored) of the generator
    scripts plus the numpy / pandas / pyarrow versions. generate_results.py's
    lookup tables (CONFIG_NAMES) are left out of that hash: what they decide
    for a dataset is already in its id / source / name, so a new
    DATASET_SOURCE or NAME_OVERRIDES entry only recomputes the dataset it is
    about.

Anything else that changes the output means the code changed, and that
recomputes every dataset (the safe default). `--force` ignores the cache.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import json
import os
import platform

import numpy as np
import pandas as pd

# Bump to throw every cache entry away (e.g. when the record layout changes).
CACHE_VERSION = 1

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
CODE_FILES = (
    "generate_results.py",
    "run_source.py",
    "score_distributions.py",
    "drift_detectors.py",
    "results_cache.py",
)
# Top-level tables of generate_results.py the fingerprint covers through each
# dataset's resolved id / source / name (or that only feed the run-wide files,
# rebuilt every time) rather than through the code hash.
CONFIG_NAMES = frozenset({
    "EXPERIMENTS",
    "GROUP_SOURCE",
    "DATASET_SOURCE",
    "NAME_OVERRIDES",
    "ID_CROSSWALK",
    "ID_ALIAS_PATTERNS",
    "SCORE_ALL_BATCHES",
})


def _assigned_names(node: ast.stmt) -> set[str]:
    if isinstance(node, ast.Assign):
        return {t.id for t in node.targets if isinstance(t, ast.Name)}
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return {node.target.id}
    return set()


def _module_dump(path: str, skip: frozenset = frozenset()) -> str:
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    tree.body = [node for node in tree.body if not (_assigned_names(node) & skip)]
    return ast.dump(tree)


@functools.lru_cache(maxsize=None)
def code_fingerprint() -> str:
    """Hash of the generator code and the libraries whose output it depends on."""
    h = hashlib.sha256()
    for fn in CODE_FILES:
        skip = CONFIG_NAMES if fn == "generate_results.py" else frozenset()
        h.update(fn.encode())
        h.update(_module_dump(os.path.join(SCRIPTS_DIR, fn), skip).encode())
    try:
        import pyarrow
        arrow = pyarrow.__version__
    except ImportError:
        arrow = None
    versions = [platform.python_version(), np.__version__, pd.__version__, arrow]
    h.update(json.dumps(versions).encode())
    return h.hexdigest()


def dataset_fingerprint(run_dataset, identity: dict, settings: dict) -> str:
    """Hash of everything one dataset's outputs are computed from."""
    payload = {
        "version": CACHE_VERSION,
        "code": code_fingerprint(),
        "identity": identity,
        "settings": settings,
        "inputs": run_dataset.input_stats(),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


class DatasetCache:
    """The cache records of one experiment (results/cache/<experiment>/)."""

    def __init__(self, cache_dir: str):
        self.dir = cache_dir

    def _path(self, dataset_id: str) -> str:
        return os.path.join(self.dir, f"{dataset_id}.json")

    def load(self, dataset_id: str, fingerprint: str) -> dict | None:
        """The stored record if it was built from this fingerprint, else None."""
        try:
            with open(self._path(dataset_id), encoding="utf-8") as f:
                record = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        return record if record.get("fingerprint") == fingerprint else None

    def save(self, dataset_id: str, fingerprint: str, record: dict) -> None:
        os.makedirs(self.dir, exist_ok=True)
        tmp = self._path(dataset_id) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"fingerprint": fingerprint, **record}, f, separators=(",", ":"))
        os.replace(tmp, self._path(dataset_id))

    def prune(self, keep_ids: set[str]) -> None:
        """Drop the records of datasets the run no longer has."""
        if not os.path.isdir(self.dir):
            return
        for fn in os.listdir(self.dir):
            if not fn.endswith(".json") or fn[: -len(".json")] not in keep_ids:
                os.remove(os.path.join(self.dir, fn))
