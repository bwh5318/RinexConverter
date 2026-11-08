"""Cross-check of two nav-field tables written apart from the spec texts: rinexcore/spec/navfields.py
(for rinexqc, written in Q0b without seeing the other) and tests/independent/navfields.py (the
converter's field-by-name checker). A mistake in one shows as a disagreement, as the round-32
lesson asks (CLAUDE.md "Fields whose meaning changes between versions").

For every record type and version both tables cover (the RINEX 4 ION subtype passed, as the
independent checker's own callers pass it): the same lines and line lengths, the same spare
positions, and the fields rinexqc reads by name (times, orbit size and shape, issue of data,
health, accuracy, fit interval, GLONASS channel) at the same position, checked both ways: where
one table has such a field, the other has the same quantity there.
"""

import sys
import unittest
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from independent import navfields as indep          # noqa: E402
from rinexcore.rinexfile import READ_VERSIONS        # noqa: E402
from rinexcore.spec import navfields as core         # noqa: E402

# core name -> the independent table's names for the same quantity (its names differ in spelling)
KEY = {
    "toe": {"Toe"}, "sqrtA": {"sqrtA", "sqrtA0"}, "e": {"e"}, "i0": {"i0"}, "IODE": {"IODE"},
    "IODC": {"IODC"}, "IODnav": {"IODnav"}, "AODE": {"AODE"}, "AODC": {"AODC"}, "t_tm": {"Ttm"},
    "t_tm_day": {"Ttm"}, "fit_interval": {"FitInterval"}, "fit_flag": {"FitInterval"},
    "fit_interval_or_flag": {"FitInterval"}, "week": {"Week"}, "bdt_week": {"Week"},
    "t_k_day": {"tk"}, "t_k_week": {"tk"}, "freq_num": {"FreqNum"}, "af0": {"af0", "aGf0"},
    "x": {"X"}, "y": {"Y"}, "z": {"Z"}, "neg_tau_n": {"mTauN"}, "gamma_n": {"GammaN"},
    "neg_gamma_n": {"GammaN"},
    # health and accuracy (QC_METRICS §4: healthy-nav completeness and the nav checks)
    "health": {"Health", "SVhealth", "SatH1", "L1SPSHealth", "SignalHealth"},
    "health_flags": {"HealthFlags"}, "ura": {"URA", "SVaccuracy"}, "sisa": {"SISA"},
    # the other issues of data; GLONASS CDMA's ages of ephemeris and clock (EE, ET: rinex_4.02.txt
    # Tables A16-A17 p.89-91), which the independent table calls AODE and AODC
    "IODEC": {"IODEC"}, "IODN": {"IODN"}, "IODNQ": {"IODN"}, "IODK": {"IODK"},
    "E_E": {"AODE"}, "E_T": {"AODC"},
}
REVERSE = defaultdict(set)
for _core, _names in KEY.items():
    for _n in _names:
        REVERSE[_n].add(_core)


def cases():
    for lo, hi, kind, system, msg, sub, lines, cites, notes in core.entries():
        if system == core.ANY:
            continue
        for v in READ_VERSIONS:
            if lo <= v <= hi:
                yield v, kind, system, msg, sub, lines


def compare(where, a, b):
    """The disagreements between a core layout `a` and an independent one `b` (lists of lines)."""
    if [len(x) for x in a] != [len(x) for x in b]:
        return [f"{where}: lines {[len(x) for x in a]} vs {[len(x) for x in b]}"]
    problems = []
    for i, (x, y) in enumerate(zip(sum(map(list, a), []), sum(map(list, b), []))):
        if (x == core.SPARE) != (y == "-"):
            problems.append(f"{where}: position {i} is {x!r} here, {y!r} there (spare)")
        elif x in KEY and y not in KEY[x]:
            problems.append(f"{where}: position {i} is {x!r} here, {y!r} there")
        elif y in REVERSE and x not in REVERSE[y]:
            problems.append(f"{where}: position {i} is {y!r} there, {x!r} here")
    return problems


class Cross(unittest.TestCase):
    def test_tables_agree(self):
        compared, problems = 0, []
        for v, kind, system, msg, sub, lines in cases():
            other = indep.layout_for(v, system, msg or "", kind, sub or "")
            where = f"{v} {kind} {system} {msg or ''} {sub or ''}"
            if other is None:
                problems.append(f"{where}: not in the independent table")
                continue
            compared += 1
            problems += compare(where, lines, other.fields)
        self.assertEqual(problems, [])
        self.assertGreater(compared, 100)

    def test_navic_neqn_is_seven_lines_in_both(self):
        """rinex_4.02.txt Table A39 p.121 (the subtype matters: Klobuchar, Table A38, is 4 lines)."""
        self.assertEqual(len(core.layout("4.02", "ION", "I", "L1NV", "NEQN")[0]), 7)
        self.assertEqual(len(indep.layout_for("4.02", "I", "L1NV", "ION", "NEQN").fields), 7)
        self.assertEqual(len(indep.layout_for("4.02", "I", "L1NV", "ION", "KLOB").fields), 4)

    def test_a_moved_health_field_is_caught(self):
        """The check is not vacuous: health swapped with its neighbour, in either table, fails."""
        lines = [list(x) for x in core.layout("3.05", "EPH", "G")[0]]
        other = [list(x) for x in indep.layout_for("3.05", "G").fields]
        self.assertEqual(compare("GPS 3.05", lines, other), [])
        row = next(r for r in lines if "health" in r)
        k = row.index("health")
        j = k - 1 if k else k + 1
        row[k], row[j] = row[j], row[k]
        self.assertTrue(compare("GPS 3.05", lines, other))
        lines = [list(x) for x in core.layout("3.05", "EPH", "G")[0]]
        row = next(r for r in other if "SVhealth" in r)
        k = row.index("SVhealth")
        row[k], row[k - 1] = row[k - 1], row[k]
        self.assertTrue(compare("GPS 3.05", lines, other))


if __name__ == "__main__":
    unittest.main()
