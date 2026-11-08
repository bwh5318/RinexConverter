"""GLONASS FDMA frequency channels, shared by rinexconv and rinexqc (PLAN.md §3.9).

A channel number is a physical value, so it is never invented: it comes from a
navigation file (GLONASS record, BROADCAST ORBIT 2 field 4 "frequency number":
rinex211.txt Table A11, rinex305.txt Table A10, rinex_4.02.txt Table A15), from
the GLONASS SLOT / FRQ # header of a RINEX >= 3.02 observation file, or from a
plain table with lines 'R01 1'.

Moved here in milestone Q0b, unchanged, from rinexconv/companion.py (the lookup) and
rinexconv/obsconv.py (the GLONASS SLOT / FRQ # record), because rinexqc may not import
rinexconv. The one rewrite: a nav companion was read with rinexconv's `load_bytes`; it is
read here with the same rinexcore steps in the same order (container, version check,
lines, lenient nav reader), so every result and message is as before (tools/digest_outputs.py
--compare: no output, report or refusal byte changed).
"""

import re
from collections import Counter

from .errors import CorruptError, InvocationError, RinexError
from .header import HeaderRecord, read_header
from .nav import read_nav, token_value
from .obs import header_lines
from .rinexfile import READ_VERSIONS, open_container, read_path, sniff, split_lines

FCN_INDEX = 10


def parse_glonass_slots(records):
    """{'R01': fcn} from GLONASS SLOT / FRQ # records (format I3,1X,8(A1,I2.2,1X,I2,1X):
    rinex305.txt Table A2). Each entry must sit in its columns: an event's record is not
    checked by the validator, and one a column off read 'R02-4' as channel +4 (round 25)."""
    out = {}
    for r in records:
        c = r.content.ljust(60)
        for k in range(8):
            item = c[4 + 7 * k:4 + 7 * k + 7]
            if not item.strip():
                continue
            sat, sep, fr, end = item[0:3], item[3], item[4:6], item[6]
            num = sat[1:3].strip()
            if sat[0] != "R" or not num.isdigit() or sep != " " or end != " " \
                    or not re.fullmatch(r" ?-?\d|-?\d\d", fr):
                raise CorruptError(f"bad GLONASS SLOT / FRQ # entry {item!r} (A1,I2.2,1X,I2,1X)",
                                   line=r.lineno, rule="HDR.GLOSLOT")
            out[f"R{int(num):02d}"] = int(fr)
    return out


def format_glonass_slots(fcn):
    sats = sorted(fcn)
    out = []
    for k in range(0, max(1, len(sats)), 8):
        chunk = sats[k:k + 8]
        head = f"{len(sats):3d} " if k == 0 else " " * 4
        out.append(HeaderRecord("GLONASS SLOT / FRQ #",
                                head + "".join(f"{s} {fcn[s]:2d} " for s in chunk)))
    return out


def channels_from_nav(model):
    """{'R01': k} from a NavFile's GLONASS FDMA records (the most frequent value per satellite)."""
    votes = {}
    for r in model.records:
        if r.kind != "EPH" or r.system != "R" or len(r.vals) <= FCN_INDEX:
            continue
        if r.msg not in (None, "FDMA"):
            continue                       # CDMA (L1OC/L3OC) records carry no FDMA channel
        v = token_value(r.vals[FCN_INDEX])
        if v is None:
            continue
        votes.setdefault(r.sat, Counter())[int(v)] += 1
    return {s: c.most_common(1)[0][0] for s, c in votes.items()}


def channels_from_obs(model):
    """{'R01': k} from an observation file's GLONASS SLOT / FRQ # header records."""
    return parse_glonass_slots([r for r in model.header if r.label == "GLONASS SLOT / FRQ #"])


def channels_from_table(text):
    """{'R01': k} from a plain table: one 'R01 1' (or '1 1') per line, '#' starts a comment."""
    out = {}
    for line in text.splitlines():
        t = line.split("#", 1)[0].split()
        if len(t) < 2:
            continue
        s = t[0].upper()
        if s[0] != "R":
            s = "R" + s
        try:
            out[f"R{int(s[1:]):02d}"] = int(t[1])
        except ValueError:
            raise InvocationError(f"bad GLONASS channel table line {line!r}") from None
    return out


def glonass_channels(nav_paths, glo_fcn_path):
    """({'R01': 1, ...}, description of the source) or (None, None)."""
    key = (tuple(nav_paths or ()), glo_fcn_path)
    if key not in _CACHE:
        _CACHE[key] = _glonass_channels(nav_paths, glo_fcn_path)
    fcn, src = _CACHE[key]
    return (dict(fcn) if fcn else None), src


_CACHE = {}


def _read_nav_lenient(c, lines, eol, info):
    """The nav model of a companion, read as rinexconv's load_bytes(data, lenient=True) did."""
    if info.version not in READ_VERSIONS:
        raise CorruptError(f"RINEX version {info.version} is not supported", line=1, column=1,
                           rule="HDR.VERSION.UNSUPPORTED")
    return read_nav(lines, info, eol, lenient=True)


def _glonass_channels(nav_paths, glo_fcn_path):
    fcn = {}
    srcs = []
    paths = list(nav_paths or [])
    if glo_fcn_path:
        paths.insert(0, glo_fcn_path)      # the user's explicit table takes precedence
    for p in paths:
        data = read_path(p)
        try:
            c = open_container(data)
            lines, eol = split_lines(c.payload)
            is_rinex = lines and lines[0][60:80].strip() == "RINEX VERSION / TYPE"
        except RinexError:
            is_rinex = False
        if not is_rinex:
            got = channels_from_table(data.decode("latin-1"))
            srcs.append(f"table:{p}")
        else:
            try:
                info = sniff(lines)
                if info.kind == "obs":
                    # only the header is needed (GLONASS SLOT / FRQ #): don't parse the data
                    hl, _ = header_lines(c.payload)
                    recs, _ = read_header(hl)
                    got = parse_glonass_slots([r for r in recs if r.label == "GLONASS SLOT / FRQ #"])
                    srcs.append(f"companion-obs:{p}")
                elif info.kind == "nav":
                    got = channels_from_nav(_read_nav_lenient(c, lines, eol, info))
                    srcs.append(f"companion-nav:{p}")
                else:
                    got = {}
            except RinexError as e:
                raise InvocationError(f"companion file {p} is unreadable: {e}") from None
        for k, v in got.items():
            fcn.setdefault(k, v)
    if not fcn:
        return None, None
    return fcn, ";".join(srcs)
