"""tools/qc_split.py: the station-split rule of docs/QC_METRICS.md §8 and the check of the frozen
split (tests/corpus/qc_split.json). The frozen file records every file's strata, so the assignment
and the whole document are recomputed here from it without reading the corpus; the corpus read
itself is `python tools/qc_split.py --check`."""

import copy
import hashlib
import json
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import qc_split as q  # noqa: E402

FROZEN = json.loads(q.OUT.read_text(encoding="utf-8"))


def entry(station, **kw):
    e = {"station": station, "cadence": "30 s", "version": "3.04-3.05", "maker": "TRIMBLE",
         "receiver": "TRIMBLE ALLOY", "systems": "GR"}
    e.update(kw)
    return e


def frozen_files():
    """The frozen per-file strata, as compute() hands them to build()."""
    return {p: {k: v for k, v in f.items() if k != "half"} for p, f in FROZEN["files"].items()}


class StationId(unittest.TestCase):
    def test_names(self):
        cases = {"auck2740.26d.gz": "AUCK", "chan274a00.26d.gz": "CHAN", "MIZU00JPN_R_20262900000_01D_01S_MO.rnx": "MIZU",
                 "ABMF01GLP_R_20262740000_01D_30S_MO.crx.gz": "ABMF", "brux2740.26o": "BRUX"}
        for name, sid in cases.items():
            self.assertEqual(q.station_id(name), sid, name)

    def test_a_name_that_does_not_parse_stops_the_split(self):
        for name in ("readme.txt", "AB_R_2026.rnx", "auck274.26d"):
            with self.assertRaises(SystemExit, msg=name):
                q.station_id(name)


class Assign(unittest.TestCase):
    def test_reproduces_the_frozen_assignment(self):
        self.assertEqual(q.assign(frozen_files()), FROZEN["stations"])

    def test_reproduces_the_frozen_document(self):
        split = q.build(frozen_files(), sorted(FROZEN["met_files"]))
        self.assertEqual(q.differences(FROZEN, split), [])

    def test_order_of_the_input_does_not_matter(self):
        items = list(frozen_files().items())
        random.Random(7).shuffle(items)
        self.assertEqual(q.assign(dict(items)), FROZEN["stations"])

    def test_a_tie_goes_by_the_hash_parity(self):
        for sid in ("AAAA", "BBBB", "CCCC", "DDDD"):
            last = int(hashlib.sha256(f"{q.RULE}:{sid}".encode()).hexdigest()[-2:], 16)
            want = "calibration" if last % 2 == 0 else "held-out"
            self.assertEqual(q.assign({"x": entry(sid)}), {sid: want}, sid)

    def test_balanced(self):
        files = {f"f{k}": entry(f"S{k:03d}", cadence=("1 s", "30 s")[k % 2]) for k in range(40)}
        half = q.assign(files)
        for c in ("1 s", "30 s"):
            n = [sum(1 for p, f in files.items() if f["cadence"] == c and half[f["station"]] == h)
                 for h in ("calibration", "held-out")]
            self.assertLessEqual(abs(n[0] - n[1]), 1, c)


class Check(unittest.TestCase):
    def test_differences(self):
        split = q.build(frozen_files(), sorted(FROZEN["met_files"]))
        moved = copy.deepcopy(split)
        sid = next(iter(moved["stations"]))
        moved["stations"][sid] = "held-out" if moved["stations"][sid] == "calibration" else "calibration"
        self.assertTrue(any(d.startswith("stations:") for d in q.differences(FROZEN, moved)))
        met = copy.deepcopy(split)
        met["met_files"][next(iter(met["met_files"]))] = "calibration?"
        self.assertTrue(any(d.startswith("met_files:") for d in q.differences(FROZEN, met)))
        cov = copy.deepcopy(split)
        cov["coverage"]["cadence"]["1 s"]["held-out"]["files"] += 1
        self.assertTrue(any(d.startswith("coverage:") for d in q.differences(FROZEN, cov)))

    def test_check_fails_on_a_difference(self):
        """Exit 1 when the recomputed split differs, 0 when it is reproduced."""
        good = q.build(frozen_files(), sorted(FROZEN["met_files"]))
        bad = copy.deepcopy(good)
        bad["files"][next(iter(bad["files"]))]["cadence"] = "other"
        orig = q.compute
        try:
            for split, code in ((good, 0), (bad, 1)):
                q.compute = lambda jobs, obs=None, met=None, s=split: s
                self.assertEqual(q.check(1), code)
        finally:
            q.compute = orig


if __name__ == "__main__":
    unittest.main()
