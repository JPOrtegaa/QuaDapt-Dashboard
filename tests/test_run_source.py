"""
Tests for scripts/run_source.py (CSV / Parquet run reader) and the multi-folder
experiment handling in scripts/generate_results.py.

Run:  python -m unittest tests.test_run_source -v
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import generate_results  # noqa: E402
import run_source  # noqa: E402

CLASSES = ["1", "No Failure", "10"]


def wide_csv(with_t: bool = False) -> str:
    """A small <dataset>_results.csv, laid out the way ovr.py writes it."""
    rng = np.random.default_rng(0)
    cols = ["qnt", "batch_index"] + (["t"] if with_t else [])
    for kind in ("p", "p_normalized", "real"):
        cols += [f"c{c}_{kind}" for c in CLASSES]
    lines = [",".join(cols)]
    for qnt in ("DyS", "DySyn", "ACC_cdt"):
        for b in (2, 0, 1):  # rows not sorted by batch: order must survive
            vals = [qnt, str(b)] + ([f"{b / 10}"] if with_t else [])
            vals += [repr(float(v)) for v in rng.random(3 * len(CLASSES))]
            if qnt == "ACC_cdt" and b == 1:
                vals[-1] = ""  # an empty cell -> NaN either way
            lines.append(",".join(vals))
    return "\n".join(lines) + "\n"


def to_long(wide: pd.DataFrame, classes: list[str]) -> pd.DataFrame:
    """The Parquet `results` table: one row per (CSV row, class), in CSV row
    order, classes in column order; `t` null when the CSV has none."""
    rows = []
    for _, r in wide.iterrows():
        for c in classes:
            rows.append({
                "dataset": "toy",
                "qnt": r["qnt"],
                "batch_index": int(r["batch_index"]),
                "t": r["t"] if "t" in wide.columns else None,
                "class": c,
                "p": r[f"c{c}_p"],
                "p_normalized": r[f"c{c}_p_normalized"],
                "real": r[f"c{c}_real"],
            })
    long = pd.DataFrame(rows)
    long["t"] = long["t"].astype(float)
    return long


def write_parquet_dataset(run_dir: str, name: str, wide: pd.DataFrame) -> None:
    os.makedirs(os.path.join(run_dir, "_manifest"), exist_ok=True)
    os.makedirs(os.path.join(run_dir, "results"), exist_ok=True)
    long = to_long(wide, CLASSES)
    long["dataset"] = name
    long.to_parquet(os.path.join(run_dir, "results", f"{name}.parquet"), index=False)
    manifest = {
        "dataset": name,
        "complete": True,
        "results_classes": CLASSES,
        "class_dtype": "str",
        "headers": {"results": list(wide.columns)},
    }
    with open(os.path.join(run_dir, "_manifest", f"{name}.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f)


def write_csv_dataset(run_dir: str, name: str, text: str) -> None:
    os.makedirs(os.path.join(run_dir, name), exist_ok=True)
    with open(os.path.join(run_dir, name, f"{name}_results.csv"), "w", encoding="utf-8") as f:
        f.write(text)


class TestLongToWide(unittest.TestCase):
    def check_round_trip(self, with_t):
        wide = pd.read_csv(io.StringIO(wide_csv(with_t)))
        back = run_source.results_long_to_wide(to_long(wide, CLASSES), CLASSES)
        assert_frame_equal(back, wide, check_dtype=False)
        self.assertEqual(list(back.columns), list(wide.columns))
        self.assertTrue(np.isnan(back.loc[8, "c10_real"]))  # ACC_cdt, batch 1

    def test_round_trip_without_t(self):
        self.check_round_trip(with_t=False)

    def test_round_trip_with_t(self):
        self.check_round_trip(with_t=True)

    def test_header_order_is_kept(self):
        wide = pd.read_csv(io.StringIO(wide_csv()))
        header = ["batch_index", "qnt"] + [c for c in wide.columns if c.startswith("c")][::-1]
        back = run_source.results_long_to_wide(to_long(wide, CLASSES), CLASSES, header)
        self.assertEqual(list(back.columns), header)

    def test_class_order_mismatch_is_an_error(self):
        wide = pd.read_csv(io.StringIO(wide_csv()))
        with self.assertRaises(ValueError):
            run_source.results_long_to_wide(to_long(wide, CLASSES), CLASSES[::-1])

    def test_row_count_not_multiple_of_classes_is_an_error(self):
        wide = pd.read_csv(io.StringIO(wide_csv()))
        with self.assertRaises(ValueError):
            run_source.results_long_to_wide(to_long(wide, CLASSES).iloc[:-1], CLASSES)

    def test_parquet_run_reads_like_csv_run(self):
        text = wide_csv()
        with tempfile.TemporaryDirectory() as tmp:
            csv_run, pq_run = os.path.join(tmp, "run"), os.path.join(tmp, "run_parquet")
            write_csv_dataset(csv_run, "toy", text)
            write_parquet_dataset(pq_run, "toy", pd.read_csv(io.StringIO(text)))
            self.assertFalse(run_source.is_parquet_run(csv_run))
            self.assertTrue(run_source.is_parquet_run(pq_run))
            from_csv = run_source.read_results(csv_run, "toy")
            from_pq = run_source.read_results(pq_run, "toy")
            assert_frame_equal(from_pq, from_csv, check_dtype=False)
            self.assertEqual(from_pq["batch_index"].dtype, np.int64)
            [ds] = run_source.list_datasets(pq_run)
            self.assertEqual((ds.name, ds.sort_key), ("toy", os.path.join("toy", "toy_results.csv")))


class TestDatasetInTwoFolders(unittest.TestCase):
    def test_same_dataset_in_two_folders_is_an_error(self):
        text = wide_csv()
        with tempfile.TemporaryDirectory() as tmp:
            a, b = os.path.join(tmp, "aedes"), os.path.join(tmp, "sabethes_parquet")
            write_csv_dataset(a, "Iris", text)
            write_parquet_dataset(b, "IRIS", pd.read_csv(io.StringIO(text)))  # same id: "iris"
            with self.assertRaises(generate_results.DuplicateDatasetError) as ctx:
                generate_results.collect_datasets([a, b], "flat")
            self.assertIn("iris", str(ctx.exception))

    def test_disjoint_folders_are_merged_in_order(self):
        text = wide_csv()
        with tempfile.TemporaryDirectory() as tmp:
            a, b = os.path.join(tmp, "aedes_parquet"), os.path.join(tmp, "sabethes_parquet")
            write_parquet_dataset(a, "Wine", pd.read_csv(io.StringIO(text)))
            write_parquet_dataset(b, "Avila", pd.read_csv(io.StringIO(text)))
            write_parquet_dataset(b, "Zoo", pd.read_csv(io.StringIO(text)))
            names = [s.name for s in generate_results.collect_datasets([a, b], "flat")]
            self.assertEqual(names, ["Avila", "Wine", "Zoo"])

    def test_dir_and_dirs_entries(self):
        self.assertEqual(generate_results.experiment_dirs({"dir": "x"}), ["x"])
        self.assertEqual(generate_results.experiment_dirs({"dirs": ["x", "y"]}), ["x", "y"])


def by_dataset_id(general_text: str) -> dict:
    """general.json with its datasets (and the AE matrix columns) in id order:
    a carried-over build keeps the previous order and appends new datasets,
    a full one sorts by raw file name; the UI sorts them either way."""
    g = json.loads(general_text)
    order = sorted(range(len(g["datasets"])), key=lambda i: g["datasets"][i]["id"])
    g["datasets"] = [g["datasets"][i] for i in order]
    ae = g["methodDatasetAE"]
    ae["datasets"] = [ae["datasets"][i] for i in order]
    ae["byMethod"] = {m: [v[i] for i in order] for m, v in ae["byMethod"].items()}
    return g


class TestMissingFolderIsCarriedOver(unittest.TestCase):
    """A split run whose folder is gone keeps that folder's datasets from the
    last build, so a dataset added to the folders still here gives the same
    artifacts a build with every folder would (up to general.json's order)."""

    EXP = {"id": "toy", "name": "Toy", "desc": "", "dirs": ["aedes_parquet", "local_parquet"], "layout": "flat"}

    def build(self, tmp, out, force=False):
        saved = (generate_results.RESULTS_DIR, generate_results.OUT_DIR, generate_results.CACHE_DIR)
        generate_results.RESULTS_DIR = os.path.join(tmp, "results")
        generate_results.OUT_DIR = os.path.join(tmp, out)
        generate_results.CACHE_DIR = os.path.join(tmp, out + "_cache")
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                generate_results.build_experiment(self.EXP, {}, force=force)
        finally:
            generate_results.RESULTS_DIR, generate_results.OUT_DIR, generate_results.CACHE_DIR = saved
        out_dir = os.path.join(tmp, out, "toy")
        files = {}
        for name in os.listdir(out_dir):
            with open(os.path.join(out_dir, name), encoding="utf-8") as f:
                files[name] = f.read()
        return files

    def test_new_dataset_joins_without_the_missing_folder(self):
        wide = pd.read_csv(io.StringIO(wide_csv()))
        with tempfile.TemporaryDirectory() as tmp:
            aedes = os.path.join(tmp, "results", "aedes_parquet")
            local = os.path.join(tmp, "results", "local_parquet")
            write_parquet_dataset(aedes, "Wine", wide)
            write_parquet_dataset(aedes, "Zoo", wide.assign(c1_p_normalized=wide["c1_p_normalized"] / 2))
            write_parquet_dataset(local, "Avila", wide)
            self.build(tmp, "carried")  # the last build, with every folder

            write_parquet_dataset(local, "Subclass", wide.assign(c10_real=wide["c10_real"] / 3))
            full = self.build(tmp, "full")
            shutil.rmtree(aedes)
            carried = self.build(tmp, "carried")

            self.assertEqual(sorted(carried), ["avila.json", "general.json", "manifest.json", "subclass.json", "wine.json", "zoo.json"])
            self.assertEqual(by_dataset_id(carried.pop("general.json")), by_dataset_id(full.pop("general.json")))
            self.assertEqual(carried, full)  # manifest + every <id>.json, byte for byte

    def test_force_drops_the_missing_folder(self):
        wide = pd.read_csv(io.StringIO(wide_csv()))
        with tempfile.TemporaryDirectory() as tmp:
            aedes = os.path.join(tmp, "results", "aedes_parquet")
            write_parquet_dataset(aedes, "Wine", wide)
            write_parquet_dataset(os.path.join(tmp, "results", "local_parquet"), "Avila", wide)
            self.build(tmp, "out")
            shutil.rmtree(aedes)
            self.build(tmp, "out", force=True)
            self.assertEqual(sorted(os.listdir(os.path.join(tmp, "out", "toy"))), ["avila.json", "general.json", "manifest.json"])


if __name__ == "__main__":
    unittest.main()
