"""Tests for rinexcore.spec.navfields (navigation record fields by name).

- the table agrees with rinexcore.nav: RINEX 4 line lengths with v4_line_fields, spare positions
  with spare_positions, for every version and system; the few places where they differ are
  listed below (KNOWN_*) so that any new difference fails;
- every name is in the vocabulary and every vocabulary name is used; no name twice in a layout;
- the version gates the spec texts give (GLONASS 4 -> 5 lines at 3.05, SBAS IODN at 2.11, ...);
- every table citation points at the cited table in specs/text/;
- on real corpus records (data/corpus/nav, skipped when absent) value() gives plausible values.

Run from the repository root:
    python -m pytest -q -p no:cacheprovider tests/unit/test_navfields_spec.py
"""

import re
import unittest
from decimal import Decimal
from pathlib import Path

from rinexcore import nav
from rinexcore.nav import NavRecord, read_nav, token_value
from rinexcore.rinexfile import first_line, open_container, sniff, split_lines
from rinexcore.spec import navfields as nf

ROOT = Path(__file__).resolve().parents[2]
SPEC_DIR = ROOT / "specs" / "text"
CORPUS = ROOT / "data" / "corpus" / "nav"
SYSTEMS = "GRECJIS"
V23 = [v for v in nf.VERSIONS if v < "4"]
V4 = [v for v in nf.VERSIONS if v >= "4"]

# Record types rinexcore.nav.v4_line_fields does not table (returns None, so their lines are not
# cut): NavIC L1NV ephemerides (rinex_4.02.txt Table A31), NavIC L1NV Klobuchar / NeQuick-N and
# GLONASS CDMA ionosphere records (Tables A38-A40). Reported, not changed (nav.py is not ours).
KNOWN_UNTABLED_IN_NAV = {("EPH", "I", "L1NV", None), ("ION", "I", "L1NV", "KLOB"),
                         ("ION", "I", "L1NV", "NEQN"), ("ION", "R", "LXOC", None)}
# Spare positions that differ from rinexcore.nav.spare_positions: none. RINEX 2.00/2.01 GPS orbit 7
# field 2 is named fit_interval as nav.py carries it (NOTES['gps-2.00'], for the user to confirm).
KNOWN_SPARE_DIFFS = {}


def v4_types():
    """(kind, system, msg, sub) of every RINEX 4 record type the table has (STO/EOP: every system,
    two message types)."""
    out = set()
    for lo, hi, kind, system, msg, sub, *_ in nf.entries():
        if lo < "4":
            continue
        systems = SYSTEMS if system == nf.ANY else system
        msgs = ("LNAV", "CNVX") if msg == nf.ANY else (msg,)
        out.update((kind, s, m, sub) for s in systems for m in msgs)
    return sorted(out, key=str)


def all_types(version):
    if version < "4":
        return [("EPH", s, None, None) for s in SYSTEMS]
    return v4_types()


def spare_set(lines):
    """vals positions of the SPARE fields of layout lines."""
    out, pos = set(), 0
    for k, line in enumerate(lines):
        out.update(pos + j for j, n in enumerate(line) if n == nf.SPARE)
        pos += 3 if k == 0 else 4
    return out


class Vocabulary(unittest.TestCase):
    def test_every_name_is_in_the_vocabulary_and_every_word_is_used(self):
        used = set()
        for lo, hi, kind, system, msg, sub, lines, cites, notes in nf.entries():
            for line in lines:
                used.update(n for n in line if n != nf.SPARE)
        self.assertEqual(sorted(used - set(nf.VOCABULARY)), [])
        self.assertEqual(sorted(set(nf.VOCABULARY) - used), [])
        self.assertNotIn(nf.SPARE, nf.VOCABULARY)
        for name, text in nf.VOCABULARY.items():
            self.assertRegex(name, r"^[A-Za-z][A-Za-z0-9_]*$")
            self.assertTrue(isinstance(text, str) and len(text) > 10, name)

    def test_no_duplicate_names_in_a_layout(self):
        for lo, hi, kind, system, msg, sub, lines, *_ in nf.entries():
            flat = [n for line in lines for n in line if n != nf.SPARE]
            dup = sorted({n for n in flat if flat.count(n) > 1})
            self.assertEqual(dup, [], (lo, hi, kind, system, msg, sub))

    def test_line_widths(self):
        """Line 0 holds at most 3 fields and every other line at most 4; RINEX 2/3 lines hold all
        of them, spares included (rinex211.txt Table A4: 3X,4D19.12; rinex305.txt Table A6:
        4X,4D19.12)."""
        for lo, hi, kind, system, msg, sub, lines, *_ in nf.entries():
            key = (lo, hi, kind, system, msg, sub)
            self.assertLessEqual(len(lines[0]), 3, key)
            self.assertTrue(all(len(line) <= 4 for line in lines[1:]), key)
            if lo < "4":
                self.assertEqual(len(lines[0]), 3, key)
                self.assertTrue(all(len(line) == 4 for line in lines[1:]), key)

    def test_ranges_do_not_overlap(self):
        seen = {}
        for lo, hi, kind, system, msg, sub, *_ in nf.entries():
            self.assertLessEqual(lo, hi)
            self.assertIn(lo, nf.VERSIONS)
            self.assertIn(hi, nf.VERSIONS)
            self.assertEqual(lo < "4", hi < "4")
            for other in seen.get((kind, system, msg, sub), []):
                self.assertTrue(hi < other[0] or lo > other[1], (kind, system, msg, sub, lo, hi))
            seen.setdefault((kind, system, msg, sub), []).append((lo, hi))

    def test_notes_are_used_and_exist(self):
        used = {k for e in nf.entries() for k in e[8]}
        self.assertEqual(sorted(used - set(nf.NOTES)), [])
        self.assertEqual(sorted(set(nf.NOTES) - used), [])


class AgreesWithNav(unittest.TestCase):
    def test_v4_line_lengths_equal_v4_line_fields(self):
        untabled = set()
        for v in V4:
            for kind, system, msg, sub in v4_types():
                lay = nf.layout(v, kind, system, msg, sub)
                self.assertIsNotNone(lay, (v, kind, system, msg, sub))
                mine = tuple(len(line) for line in lay.lines)
                theirs = nav.v4_line_fields(v, kind, system, msg)
                if theirs is None:
                    untabled.add((kind, system, msg, sub))
                    continue
                self.assertEqual(mine, theirs, (v, kind, system, msg, sub))
        self.assertEqual(untabled, KNOWN_UNTABLED_IN_NAV)

    def test_v402_flags_and_klobuchar_line(self):
        for system, msg in nav.V402_FLAGS:
            self.assertEqual(nf.layout("4.02", "EPH", system, msg).lines[-1][-1], "flags")
            self.assertNotIn("flags", nf.names("4.01", "EPH", system, msg))
        for system, msg in nav.KLOBUCHAR_ION:
            self.assertEqual(nf.layout("4.01", "ION", system, msg).lines[2], ("beta3", "region_code"))
            self.assertEqual(nf.layout("4.02", "ION", system, msg).lines[2], ("beta3",))

    def test_spare_positions_equal_nav(self):
        diffs = {}
        for v in nf.VERSIONS:
            for kind, system, msg, sub in all_types(v):
                lay = nf.layout(v, kind, system, msg, sub)
                if lay is None:
                    continue
                mine = spare_set(lay.lines)
                theirs = nav.spare_positions(v, kind, system, msg)
                if mine != theirs:
                    diffs[(v, kind, system, msg)] = (mine, theirs)
        self.assertEqual(diffs, KNOWN_SPARE_DIFFS)

    def test_every_rinex23_system_is_tabled_in_every_read_version(self):
        """All seven systems have a layout in every RINEX 2/3 version rinexcore reads (standard
        or borrowed from the first version that tables the system)."""
        for v in V23:
            for s in SYSTEMS:
                self.assertIsNotNone(nf.layout(v, "EPH", s), (v, s))


class VersionGates(unittest.TestCase):
    def test_glonass_lines(self):
        """GLONASS: 4 record lines up to 3.04, 5 from 3.05 (rinex304.txt Table A10 p.83;
        rinex305.txt Table A10 p.74-75); RINEX 2 4; RINEX 4 FDMA 5."""
        for v in ("2.00", "2.01", "2.10", "2.11", "3.00", "3.01", "3.02", "3.03", "3.04"):
            self.assertEqual(len(nf.layout(v, "EPH", "R").lines), 4, v)
            self.assertEqual(len(nf.names(v, "EPH", "R")), 15, v)
            self.assertIsNone(nf.index(v, "EPH", "R", None, "status_flags"), v)
        self.assertEqual(len(nf.layout("3.05", "EPH", "R").lines), 5)
        self.assertEqual(len(nf.names("3.05", "EPH", "R")), 19)
        self.assertEqual(nf.index("3.05", "EPH", "R", None, "status_flags"), 15)
        self.assertEqual(nf.index("3.05", "EPH", "R", None, "health_flags"), 18)
        for v in V4:
            self.assertEqual(len(nf.layout(v, "EPH", "R", "FDMA").lines), 5, v)

    def test_glonass_frame_time_and_gamma_sign(self):
        for v in ("2.00", "2.01", "2.10", "2.11", "2.12"):
            self.assertEqual(nf.index(v, "EPH", "R", None, "t_k_day"), 2, v)
            self.assertIsNone(nf.index(v, "EPH", "R", None, "t_k_week"), v)
        for v in ("3.00", "3.04", "3.05", "4.00", "4.02"):
            self.assertEqual(nf.index(v, "EPH", "R", "FDMA", "t_k_week"), 2, v)
            self.assertIsNone(nf.index(v, "EPH", "R", "FDMA", "t_k_day"), v)
        self.assertEqual(nf.index("2.00", "EPH", "R", None, "neg_gamma_n"), 1)
        self.assertIsNone(nf.index("2.00", "EPH", "R", None, "gamma_n"))
        for v in ("2.01", "2.10", "3.04", "4.02"):
            self.assertEqual(nf.index(v, "EPH", "R", "FDMA", "gamma_n"), 1, v)
            self.assertIsNone(nf.index(v, "EPH", "R", "FDMA", "neg_gamma_n"), v)
            self.assertEqual(nf.index(v, "EPH", "R", "FDMA", "neg_tau_n"), 0, v)

    def test_sbas(self):
        """SBAS orbit 3 field 4: spare in 2.10, IODN from 2.11 (rinex210.txt Table A16 l.1671;
        rinex211.txt Table A16 l.1976); the frame time is of the day in 2.10 only."""
        self.assertEqual(nf.names("2.10", "EPH", "S")[14], nf.SPARE)
        self.assertEqual(nf.names("2.10", "EPH", "S")[2], "t_tm_day")
        for v in ("2.11", "2.12", "3.00", "3.05"):
            self.assertEqual(nf.names(v, "EPH", "S")[14], "IODN", v)
            self.assertEqual(nf.names(v, "EPH", "S")[2], "t_tm", v)
        self.assertEqual(nf.names("4.02", "EPH", "S", "SBAS")[14], "IODN")

    def test_qzss(self):
        """QZSS orbit 5 field 4 spare in 3.02, the L2P flag from 3.03 (rinex302.txt Table A12
        p.71; rinex303.txt Table A12 p.80); fit interval flag from 3.03; 4.02 LNAV orbit 5
        field 2 'Reserved & Ephemerides Status flags' (rinex_4.02.txt Table A19 p.93)."""
        self.assertEqual(nf.names("3.02", "EPH", "J")[22], nf.SPARE)
        self.assertEqual(nf.names("3.02", "EPH", "J")[28], "fit_interval_or_flag")
        for v in ("3.03", "3.04", "3.05"):
            self.assertEqual(nf.names(v, "EPH", "J")[22], "L2P_flag", v)
            self.assertEqual(nf.names(v, "EPH", "J")[28], "fit_flag", v)
        self.assertEqual(nf.names("4.01", "EPH", "J", "LNAV")[20], "codes_L2")
        self.assertEqual(nf.names("4.02", "EPH", "J", "LNAV")[20], "eph_status")
        self.assertEqual(nf.names("4.02", "EPH", "J", "LNAV")[28], "fit_flag")

    def test_gps_fit_interval(self):
        # 2.00/2.01: carried as a field, as rinexcore.nav does (NOTES['gps-2.00'])
        for v in ("2.00", "2.01", "2.10", "2.11", "2.12", "3.00", "3.01", "3.03", "3.04", "3.05"):
            self.assertEqual(nf.index(v, "EPH", "G", None, "fit_interval"), 28, v)
        self.assertEqual(nf.index("3.02", "EPH", "G", None, "fit_interval_or_flag"), 28)
        self.assertIsNone(nf.index("3.02", "EPH", "G", None, "fit_interval"))
        for v in V4:
            self.assertEqual(nf.index(v, "EPH", "G", "LNAV", "fit_interval"), 28, v)

    def test_bds_age_of_data_and_cnav(self):
        for v in ("3.02", "3.03", "3.05"):
            self.assertEqual(nf.index(v, "EPH", "C", None, "AODE"), 3, v)
            self.assertEqual(nf.index(v, "EPH", "C", None, "AODC"), 28, v)
            self.assertIsNone(nf.index(v, "EPH", "C", None, "IODE"), v)
        for msg in ("CNV1", "CNV2"):
            self.assertEqual(nf.index("4.02", "EPH", "C", msg, "IODE"), 38)
            self.assertEqual(nf.index("4.02", "EPH", "C", msg, "IODC"), 34)
        # GPS/QZSS CNAV and BDS CNAV-3 carry no separate toe (Toe = Toc, Table A10 note 2*)
        self.assertIsNone(nf.index("4.02", "EPH", "G", "CNAV", "toe"))
        self.assertEqual(nf.index("4.02", "EPH", "G", "CNAV", "t_op"), 11)
        self.assertEqual(nf.index("4.02", "EPH", "C", "CNV3", "toe"), 11)

    def test_untabled(self):
        self.assertIsNone(nf.layout("3.04", "EPH", "X"))
        self.assertIsNone(nf.layout("3.04", "STO", "G"))
        self.assertIsNone(nf.layout("4.02", "EPH", "G", "FOO"))
        self.assertIsNone(nf.layout("4.02", "EPH", "G"))                 # no message type
        self.assertIsNone(nf.layout("4.02", "ION", "I", "L1NV"))         # subtype needed
        self.assertIsNone(nf.layout("4.02", "ION", "G", "FDMA"))
        self.assertIsNone(nf.names("4.02", "EPH", "G", "FOO"))
        self.assertIsNone(nf.index("4.02", "EPH", "G", "FOO", "e"))
        self.assertIsNone(nf.standard("4.02", "EPH", "G", "FOO"))


class NonStandard(unittest.TestCase):
    def test_borrowed_layouts(self):
        cases = [(("2.11", "EPH", "E"), ("3.00", "EPH", "E")),
                 (("2.11", "EPH", "C"), ("3.02", "EPH", "C")),
                 (("2.11", "EPH", "J"), ("3.02", "EPH", "J")),
                 (("2.10", "EPH", "I"), ("3.03", "EPH", "I")),
                 (("3.01", "EPH", "C"), ("3.02", "EPH", "C")),
                 (("3.02", "EPH", "I"), ("3.03", "EPH", "I")),
                 (("2.00", "EPH", "S"), ("2.10", "EPH", "S")),
                 (("4.01", "EPH", "R", "L1OC"), ("4.02", "EPH", "R", "L1OC")),
                 (("4.00", "ION", "I", "L1NV", "KLOB"), ("4.02", "ION", "I", "L1NV", "KLOB"))]
        for asked, first in cases:
            lay, ref = nf.layout(*asked), nf.layout(*first)
            self.assertEqual(lay.lines, ref.lines, asked)
            self.assertFalse(lay.standard, asked)
            self.assertFalse(nf.standard(*asked), asked)
            self.assertTrue(ref.standard, first)
            self.assertTrue(lay.cite.startswith("non-standard"), asked)
        self.assertTrue(nf.standard("2.11", "EPH", "G"))
        self.assertTrue(nf.standard("2.12", "EPH", "R"))

    def test_unpacks_as_a_pair(self):
        lines, cite = nf.layout("3.04", "EPH", "G")
        self.assertEqual(len(lines), 8)
        self.assertEqual(cite, "rinex304.txt Table A6 p.77-78")
        lines, cite = nf.layout("3.03", "EPH", "C")
        self.assertEqual(cite, "rinex303.txt Table A14 p.82-83; rinex303_update1.txt Table A14 p.82-83")
        self.assertIn("rinex303.txt section 1 p.14", nf.layout("3.02", "EPH", "G").cite)


class Api(unittest.TestCase):
    def test_names_pad_to_vals_positions(self):
        nm = nf.names("4.02", "STO", "G", "LNAV")
        self.assertEqual(nm, ("-", "-", "-", "t_tm", "A0", "A1", "A2"))
        nm = nf.names("4.02", "EPH", "E", "INAV")
        self.assertEqual(len(nm), 31)
        self.assertEqual(nm[22], nf.SPARE)      # orbit 5 holds 3 fields
        self.assertEqual(nm[27], "t_tm")
        self.assertEqual(nm[28:], ("-",) * 3)   # orbit 7 holds 1
        for v in nf.VERSIONS:
            for kind, system, msg, sub in all_types(v):
                lay = nf.layout(v, kind, system, msg, sub)
                if lay is not None:
                    self.assertEqual(len(nf.names(v, kind, system, msg, sub)),
                                     3 + 4 * (len(lay.lines) - 1))

    def test_index_and_value(self):
        vals = ["1"] * 31
        vals[8], vals[10], vals[28], vals[29] = "1.0D-02", "5.153D+03", "", "0.0"
        rec = NavRecord("EPH", "G05", None, "", (2026, 1, 1, 0, 0, Decimal(0)), vals)
        self.assertEqual(nf.value(rec, "3.04", "e"), "1.0D-02")
        self.assertEqual(nf.value(rec, "3.04", "sqrtA"), "5.153D+03")
        self.assertIsNone(nf.value(rec, "3.04", "fit_interval"))        # blank
        self.assertIsNone(nf.value(rec, "3.04", "IODnav"))              # not a GPS field
        self.assertIsNone(nf.value(rec, "2.00", "fit_interval"))        # no field before 2.10
        short = NavRecord("EPH", "G05", None, "", rec.time, vals[:27])
        self.assertIsNone(nf.value(short, "3.04", "t_tm"))              # record too short
        sto = NavRecord("STO", "G  ", "LNAV", "", rec.time, ["", "", "", "1", "2", "3", ""], "GPUT")
        self.assertEqual(nf.value(sto, "4.02", "A0"), "2")
        self.assertIsNone(nf.value(sto, "4.02", "A2"))
        ion = NavRecord("ION", "I  ", "L1NV", "KLOB", rec.time, ["7", "", ""] + ["0"] * 12)
        self.assertEqual(nf.value(ion, "4.02", "IODK"), "7")
        self.assertEqual(nf.index("4.02", "ION", "I", "L1NV", "lat_max", "KLOB"), 14)

    def test_bad_arguments_raise(self):
        for bad in ("sqrt_a", "-", "", "SQRTA"):
            with self.assertRaises(ValueError):
                nf.index("3.04", "EPH", "G", None, bad)
        for bad in ("3.4", "3", 3.04, "v3.04", "3.040"):
            with self.assertRaises(ValueError):
                nf.layout(bad, "EPH", "G")

    def test_file_version(self):
        self.assertEqual(nf.file_version("rinex210.txt"), "2.10")
        self.assertEqual(nf.file_version("rinex303_update1.txt"), "3.03")
        self.assertEqual(nf.file_version("rinex_4.02.txt"), "4.02")


_LINES = {}
_PAGES = {}


def spec_lines(name):
    if name not in _LINES:
        _LINES[name] = (SPEC_DIR / name).read_bytes().decode("utf-8", errors="replace").splitlines()
        pages, p = [], None
        for line in _LINES[name]:
            m = re.match(r"\s*===== page (\d+) =====", line)
            if m:
                p = int(m.group(1))
            pages.append(p)
        _PAGES[name] = pages
    return _LINES[name], _PAGES[name]


@unittest.skipUnless(SPEC_DIR.is_dir(), "specs/text not present")
class Citations(unittest.TestCase):
    def test_tables_are_where_cited(self):
        """Every 'Table Ann' citation: the table heading is printed on the first cited page (or
        within the cited lines), and the cited range exists in the file."""
        for lo, hi, kind, system, msg, sub, lines, cites, notes in nf.entries():
            for fname, ref, where in cites:
                text, pages = spec_lines(fname)
                m = re.fullmatch(r"(p|l)\.(\d+)(?:-(\d+))?", where)
                self.assertIsNotNone(m, (fname, ref, where))
                a, b = int(m[2]), int(m[3] or m[2])
                self.assertLessEqual(a, b, (fname, where))
                if m[1] == "l":
                    self.assertLessEqual(b, len(text), (fname, where))
                    span = range(a - 1, b)
                else:
                    self.assertIn(b, pages, (fname, where))
                    span = [i for i, p in enumerate(pages) if p == a]
                if not ref.startswith("Table "):
                    continue
                num = ref.split()[1][1:]
                pat = re.compile(rf"\bTABLE\s+A\s?{num}\b", re.I)
                self.assertTrue(any(pat.search(text[i]) for i in span), (fname, ref, where))


def load(path):
    c = open_container(path.read_bytes())
    info = sniff(first_line(c.payload))
    lines, eol = split_lines(c.payload)
    return info.version, read_nav(lines, info, eol)


def first_file(version_dir, pattern):
    files = sorted((CORPUS / version_dir).glob(pattern))
    return files[0] if files else None


def num(rec, version, name):
    tok = nf.value(rec, version, name)
    return None if tok is None else token_value(tok)


@unittest.skipUnless(CORPUS.is_dir(), "nav corpus (data/corpus/nav) not present")
class Corpus(unittest.TestCase):
    def check_gps(self, version_dir, pattern, msgs=(None, "LNAV", "CNAV", "CNV2")):
        path = first_file(version_dir, pattern)
        if path is None:
            self.skipTest(f"no {pattern} in {version_dir}")
        version, f = load(path)
        recs = [r for r in f.records if r.kind == "EPH" and r.sat[0] == "G" and r.msg in msgs]
        self.assertTrue(recs, path.name)
        for r in recs:
            e, sqrt_a = num(r, version, "e"), num(r, version, "sqrtA")
            self.assertTrue(e is not None and 0 <= e < Decimal("0.1"), (path.name, r, e))
            self.assertTrue(sqrt_a is not None and abs(sqrt_a - 5153) < 5, (path.name, r, sqrt_a))
            i0 = num(r, version, "i0")
            self.assertTrue(Decimal("0.8") < i0 < Decimal("1.1"), (path.name, r, i0))  # ~55 deg
        return version, recs

    def test_gps_rinex2(self):
        version, recs = self.check_gps("v2.11", "*n.*")
        self.assertEqual(version, "2.11")
        fit = {num(r, version, "fit_interval") for r in recs}
        self.assertTrue(fit <= {Decimal(0), Decimal(4), Decimal(6), Decimal(8), None}, fit)

    def test_gps_rinex200_fit_interval_as_written(self):
        # by the 2.10 change list the field is new in 2.10, but IGS 2.00 brdc files write it
        # (NOTES['gps-2.00']): read as written, a value in most records, blank in the others
        version, recs = self.check_gps("v2.00", "brdc*n.*")
        self.assertEqual(version, "2.00")
        fits = [nf.value(r, version, "fit_interval") for r in recs]
        self.assertTrue(any(f is not None for f in fits))
        self.assertTrue(all(num(r, version, "health") is not None for r in recs))

    def test_gps_rinex3(self):
        self.check_gps("v3.04", "*_GN.rnx*")

    def test_gps_rinex4(self):
        version, recs = self.check_gps("v4.02", "BRD400DLR*")
        cnav = [r for r in recs if r.msg == "CNAV"]
        self.assertTrue(cnav)
        for r in cnav:
            self.assertIsNone(nf.value(r, version, "toe"))
            self.assertIsNotNone(nf.value(r, version, "t_op"))

    def test_glonass(self):
        for version_dir, pattern in (("v2.01", "brdc*g.*"), ("v3.04", "*_RN.rnx*"),
                                     ("v4.02", "BRD400DLR*")):
            path = first_file(version_dir, pattern)
            if path is None:
                continue
            version, f = load(path)
            recs = [r for r in f.records if r.kind == "EPH" and r.sat[0] == "R"]
            self.assertTrue(recs, path.name)
            for r in recs:
                k = num(r, version, "freq_num")
                self.assertTrue(k is not None and -7 <= k <= 13, (path.name, r, k))
                x = num(r, version, "x")
                self.assertTrue(abs(x) < 30000, (path.name, r, x))               # km
                h = num(r, version, "health")
                self.assertTrue(h is not None and 0 <= h <= 7, (path.name, r, h))

    def test_other_systems_rinex4(self):
        path = first_file("v4.02", "BRD400DLR*")
        if path is None:
            self.skipTest("no BRD400DLR 4.02 file")
        version, f = load(path)
        seen = set()
        for r in f.records:
            if r.kind != "EPH" or r.sat[0] not in "ECJI":
                continue
            seen.add(r.sat[0])
            e, sqrt_a = num(r, version, "e"), num(r, version, "sqrtA")
            self.assertTrue(0 <= e < Decimal("0.2"), (r, e))       # Galileo E14/E18: 0.17
            self.assertTrue(5200 < sqrt_a < 6500, (r, sqrt_a))     # MEO to GEO/IGSO
            if r.sat[0] == "C" and r.msg in ("D1", "D2"):
                self.assertTrue(0 <= num(r, version, "AODE") <= 31, r)
        self.assertEqual(seen, set("ECJI"))


if __name__ == "__main__":
    unittest.main()
