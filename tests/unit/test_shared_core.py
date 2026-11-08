"""What milestone Q0b moved from rinexconv into rinexcore, so rinexqc can use it without importing
rinexconv (PLAN.md §3.9): the GLONASS channel lookup (rinexcore/glonass.py), the validator's
data-damage rule set (rinexcore/validate.py DAMAGE_RULES, proposal [P6]) and the version lists
(rinexcore/rinexfile.py). The converter must use the shared objects themselves, not copies, so
the two tools cannot drift apart; that the move changed no output byte is shown by
tools/digest_outputs.py --compare on the corpus (docs/DECISIONS.md)."""

import re
import unittest
from pathlib import Path

from rinexconv import companion, engine, obsconv
from rinexcore import glonass, rinexfile, validate
from rinexcore.errors import CorruptError, InvocationError
from rinexcore.header import HeaderRecord

ROOT = Path(__file__).resolve().parents[2]


class SharedObjects(unittest.TestCase):
    def test_converter_uses_the_core_objects(self):
        self.assertIs(companion.glonass_channels, glonass.glonass_channels)
        self.assertIs(obsconv.parse_glonass_slots, glonass.parse_glonass_slots)
        self.assertIs(obsconv.format_glonass_slots, glonass.format_glonass_slots)
        self.assertIs(engine._DAMAGE_RULES, validate.DAMAGE_RULES)
        self.assertIs(engine.READ_VERSIONS, rinexfile.READ_VERSIONS)
        self.assertIs(engine.WRITE_VERSIONS, rinexfile.WRITE_VERSIONS)

    def test_no_second_definition_left_in_rinexconv(self):
        for p in sorted((ROOT / "rinexconv").glob("*.py")):
            text = p.read_text(encoding="utf-8")
            for name in ("parse_glonass_slots", "format_glonass_slots", "_glonass_channels"):
                self.assertNotRegex(text, rf"\ndef {name}\(", f"{p.name} defines {name} again")
            self.assertNotRegex(text, r"\n_DAMAGE_RULES = ", f"{p.name} defines the damage set again")

    def test_every_damage_rule_is_a_validator_rule(self):
        unknown = sorted(r for r in validate.DAMAGE_RULES if r not in validate.RULES)
        self.assertEqual(unknown, [])
        src = (ROOT / "rinexcore" / "validate.py").read_text(encoding="utf-8")
        for rule in sorted(validate.DAMAGE_RULES):
            # named in RULES and in DAMAGE_RULES, and used by the checks themselves at least once
            # (some through a variable, so the name may be split: VAL.OBS.DATA. + "LLI")
            tail = rule.rsplit(".", 1)[1]
            self.assertGreaterEqual(src.count(f'"{rule}"') + src.count(f'.{tail}"'), 3, rule)

    def test_damage_filters_errors_in_order(self):
        f = [validate.Finding("error", "VAL.OBS.DATA.FIELD", "x", 5, 1, "data"),
             validate.Finding("warning", "VAL.OBS.DATA.EXTRA", "x", 6, 1, "data"),
             validate.Finding("error", "VAL.HDR.ORDER", "x", 2, 1, "header"),
             validate.Finding("error", "VAL.OBS.DATA.EXTRA", "x", 7, 1, "data")]
        self.assertEqual([x.line for x in validate.damage(f)], [5, 7])


class Channels(unittest.TestCase):
    def rec(self, content, lineno=9):
        return HeaderRecord("GLONASS SLOT / FRQ #", content, lineno)

    def test_slot_record_round_trip(self):
        fcn = {"R01": 1, "R02": -4, "R03": 5, "R04": 6, "R05": 1, "R06": -4, "R07": 5, "R08": 6, "R09": -2}
        recs = glonass.format_glonass_slots(fcn)
        self.assertEqual(len(recs), 2)
        self.assertEqual(glonass.parse_glonass_slots(recs), fcn)

    def test_slot_entry_off_its_columns_is_refused(self):
        with self.assertRaises(CorruptError) as cm:
            glonass.parse_glonass_slots([self.rec("  2 R01  1 R02-4 ")])
        self.assertEqual(cm.exception.rule, "HDR.GLOSLOT")

    def test_table(self):
        self.assertEqual(glonass.channels_from_table("R01 1\n 2 -4  # comment\n\n"), {"R01": 1, "R02": -4})
        with self.assertRaises(InvocationError):
            glonass.channels_from_table("R01 x\n")

    def test_corpus_glonass_nav(self):
        navs = sorted((ROOT / "data" / "corpus" / "nav").glob("v2.*/*g.*"))
        if not navs:
            self.skipTest("no RINEX 2 GLONASS nav file in data/corpus")
        glonass._CACHE.clear()
        fcn, src = glonass.glonass_channels([str(navs[0])], None)
        self.assertTrue(src.startswith("companion-nav:"), src)
        self.assertTrue(fcn and all(re.fullmatch(r"R\d\d", s) and -7 <= k <= 13 for s, k in fcn.items()), fcn)   # +7..+13 were in use before 2005



class CompanionReadAsBefore(unittest.TestCase):
    """The nav companion read moved from rinexconv's load_bytes(data, lenient=True) to rinexcore's
    own steps. The corpus digest covers the companions that read cleanly; here damaged companions
    must fail with the same message the old path gave (inside the same InvocationError text), or
    succeed with the same channels."""

    SRC = ROOT / "data" / "corpus" / "nav" / "v3.04" / "ABMF00GLP_R_20262740000_01D_RN.rnx.gz"

    def variants(self, text):
        nl = "\n"
        lines = text.split(nl)
        end = next(k for k, ln in enumerate(lines) if ln[60:73] == "END OF HEADER")
        first_data = end + 1
        yield "as is", text
        yield "unsupported version", "     9.99" + text[9:]
        yield "version 2.12 read", "     2.12" + text[9:]
        yield "no END OF HEADER", nl.join(lines[:end] + lines[end + 1:])
        bad = list(lines)
        bad[first_data + 1] = bad[first_data + 1][:4] + "x.xxxxxxxxxxD+00" + bad[first_data + 1][23:]
        yield "a bad number", nl.join(bad)
        yield "a cut last record", nl.join(lines[:-3])
        yield "header only", nl.join(lines[:first_data])

    def test_a_file_without_a_rinex_first_line_is_a_table(self):
        """As before the move: such a file is read as a channel table, never as RINEX."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            for k, body in enumerate((b"", b"R01 1\nR02 -4\n", b"just text\n")):
                path = str(Path(tmp) / f"t{k}.txt")
                Path(path).write_bytes(body)
                glonass._CACHE.clear()
                try:
                    got = glonass.glonass_channels([path], None)
                except InvocationError as e:
                    got = ("error", str(e))
                try:
                    want = glonass.channels_from_table(body.decode("latin-1")) or None
                    want = (want, f"table:{path}" if want else None)
                except InvocationError as e:
                    want = ("error", str(e))
                self.assertEqual(got, want, body)

    def test_same_outcome_as_load_bytes(self):
        if not self.SRC.is_file():
            self.skipTest("corpus file missing")
        import gzip
        import tempfile
        text = gzip.decompress(self.SRC.read_bytes()).decode("latin-1")
        with tempfile.TemporaryDirectory() as tmp:
            for k, (what, body) in enumerate(self.variants(text)):
                data = body.encode("latin-1")
                path = str(Path(tmp) / f"v{k}.rnx")
                Path(path).write_bytes(data)
                try:
                    old = ("ok", glonass.channels_from_nav(engine.load_bytes(data, lenient=True).model))
                except Exception as e:                 # noqa: BLE001  (whatever the old path raised)
                    old = ("error", type(e).__name__, str(e))
                glonass._CACHE.clear()
                try:
                    fcn, _ = glonass.glonass_channels([path], None)
                    new = ("ok", fcn or {})
                except InvocationError as e:
                    prefix = f"companion file {path} is unreadable: "
                    self.assertTrue(str(e).startswith(prefix), (what, str(e)))
                    new = ("error", "wrapped", str(e)[len(prefix):])
                if old[0] == "ok":
                    self.assertEqual(new, ("ok", old[1]), what)
                else:
                    self.assertEqual(new[0], "error", what)
                    self.assertEqual(new[2], old[2], what)


if __name__ == "__main__":
    unittest.main()
