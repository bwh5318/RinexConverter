"""The QC station split (docs/QC_METRICS.md §8, PLAN.md §5.9), computed once and frozen.

    python tools/qc_split.py --write     # compute tests/corpus/qc_split.json (refuses to overwrite a frozen one)
    python tools/qc_split.py --check     # recompute the frozen files' split; exit 1 on any difference

Members: every obs file of tests/corpus/manifest.json; met files join their station's half.
Station ID: the first four characters of the file name (short `ssssDDDf.YYt`, high-rate short
`ssssDDDhmm.YYt`, or long
`SSSSMRCCC_...`), upper-cased; a name that parses as neither stops the split.
Strata (each file counted once in each): cadence class of the inferred interval (QC_METRICS §3:
spacings of consecutive distinct data epochs in file order, rounded to 1 ms, the modal one, ties
the smallest), version family, receiver maker,
receiver type, and constellation set (systems with at least one non-missing observation in a
data epoch). Assignment: stations in ascending sha256("qc-split/1:" + ID); each to the half that
gives the smaller sum of |calibration - held-out| over every stratum value plus the totals; a tie
by the parity of the hash's last byte (even: calibration).

Files are read with rinexcore (the lenient reader for a file the default one refuses, so a
damaged file still gets its strata; the JSON says which). Standard library only.

`--check` recomputes everything from the frozen file lists (obs and met), not from the current
manifest, since files added after the freeze join neither half (QC_METRICS §8 rule 7); it fails
(exit 1) when any recorded field differs or a frozen file is no longer in the manifest, and says
whether the manifest itself changed since the freeze.
"""
import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from rinexcore.errors import RinexError                               # noqa: E402
from rinexcore.obs import is_missing_value, read_obs_payload           # noqa: E402
from rinexcore.rinexfile import eol_of, first_line, open_container, read_path, sniff  # noqa: E402

MANIFEST = ROOT / "tests" / "corpus" / "manifest.json"
CORPUS = ROOT / "data" / "corpus"
OUT = ROOT / "tests" / "corpus" / "qc_split.json"
RULE = "qc-split/1"
# short names: daily ssssdddf.yyt (rinex211.txt l.478) and 15-min high-rate ssssdddhmm.yyt (l.506-509)
SHORT = re.compile(r"^([a-z0-9]{4})\d{3}([0-9a-x]|[a-x]\d\d)\.\d\d[a-z](\.|$)", re.I)
LONG = re.compile(r"^([A-Z0-9]{4})\d\d[A-Z]{3}_")


def station_id(name):
    m = LONG.match(name) or SHORT.match(name)
    if not m:
        raise SystemExit(f"the station split stops: {name!r} parses as neither a short nor a long RINEX name")
    return m.group(1).upper()


def version_family(v):
    if v.startswith("2."):
        return "2.x"
    if v.startswith("4."):
        return "4.x"
    return "3.00-3.03" if v <= "3.03" else "3.04-3.05"


def cadence_class(delta):
    if delta is None:
        return "unknown"
    if delta <= 1:
        return "1 s"
    if delta <= 15:
        return "2-15 s"
    return "30 s" if delta == 30 else "other"


def _seconds(t):
    y, mo, d, h, mi, s = t
    import datetime
    return Decimal((datetime.datetime(y, mo, d, h, mi) - datetime.datetime(1980, 1, 6)).total_seconds()) + s


def strata(path):
    """(path, {stratum: value}, how it was read)."""
    data = read_path(str(CORPUS / path))
    c = open_container(data)
    info = sniff(first_line(c.payload))
    how = "default"
    try:
        model = read_obs_payload(c.payload, info, eol_of(c.payload), lenient=False)
        epochs = list(model.iter_epochs())
    except RinexError:
        how = "lenient"
        model = read_obs_payload(c.payload, info, eol_of(c.payload), lenient=True)
        epochs = list(model.iter_epochs())
    receiver = ""
    for r in model.header:
        if r.label == "REC # / TYPE / VERS":
            receiver = " ".join(r.content[20:40].upper().split())
            break
    times, systems = [], set()
    for ep in epochs:
        if ep.flag > 1 or ep.time is None:
            continue
        times.append(_seconds(ep.time))
        for sat, rec in zip(ep.sats or (), ep.data or ()):
            if sat[0] in systems:
                continue
            if any(not is_missing_value(rec[k:k + 14]) for k in range(0, len(rec), 16)):
                systems.add(sat[0])
    # consecutive distinct data epochs, in file order (QC_METRICS §3); checked 2026-11-08: no
    # frozen file has an epoch out of order, so this gives every file the Δ the sorted times gave
    times = [t for k, t in enumerate(times) if k == 0 or t != times[k - 1]]
    spacings = Counter(round(float(b - a), 3) for a, b in zip(times, times[1:]))
    delta = min(k for k, n in spacings.items() if n == max(spacings.values())) if spacings else None
    return path, {"cadence": cadence_class(delta), "version": version_family(info.version),
                  "maker": receiver.split(" ")[0] if receiver else "UNKNOWN",
                  "receiver": receiver or "UNKNOWN", "systems": "".join(sorted(systems)) or "-"}, how, delta


KEYS = ("cadence", "version", "maker", "receiver", "systems")
CHECKED = ("rule", "salt", "totals", "stations", "files", "met_files", "coverage", "in_one_half_only")


def members():
    """(obs paths, met paths) of the manifest as it is now."""
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))["files"]
    return sorted(f["path"] for f in m if f["kind"] == "obs"), sorted(f["path"] for f in m if f["kind"] == "met")


def compute(jobs, obs=None, met=None):
    if obs is None:
        obs, met = members()
    with Pool(jobs) as pool:
        rows = pool.map(strata, obs, chunksize=1)
    files = {p: {"station": station_id(Path(p).name), **s, "read": how, "delta_s": d} for p, s, how, d in rows}
    return build(files, met)


def assign(files):
    """{station: half} by QC_METRICS §8 rule 5, from {path: {"station": ID, <stratum>: value}}."""
    by_station = defaultdict(list)
    for p, f in files.items():
        by_station[f["station"]].append(p)
    order = sorted(by_station, key=lambda s: hashlib.sha256(f"{RULE}:{s}".encode()).hexdigest())
    keys = KEYS
    count = {h: Counter() for h in ("calibration", "held-out")}
    total = Counter()
    half = {}
    for sid in order:
        add = Counter((k, files[p][k]) for p in by_station[sid] for k in keys)
        n = len(by_station[sid])
        cost = {}
        for h, other in (("calibration", "held-out"), ("held-out", "calibration")):
            c = count[h] + add
            cost[h] = sum(abs(c[v] - count[other][v]) for v in set(c) | set(count[other])) \
                + abs(total[h] + n - total[other])
        if cost["calibration"] != cost["held-out"]:
            pick = min(cost, key=cost.get)
        else:
            pick = "calibration" if int(hashlib.sha256(f"{RULE}:{sid}".encode()).hexdigest()[-2:], 16) % 2 == 0 \
                else "held-out"
        half[sid] = pick
        count[pick] += add
        total[pick] += n
    return half


def build(files, met):
    """The split document from the files' strata and the met paths."""
    half = assign(files)
    keys = KEYS
    total = Counter()
    for p, f in files.items():
        total[half[f["station"]]] += 1
    coverage = {}
    for k in keys:
        vals = sorted({files[p][k] for p in files})
        coverage[k] = {v: {h: {"files": sum(1 for p in files if files[p][k] == v and half[files[p]["station"]] == h),
                               "stations": len({files[p]["station"] for p in files
                                                if files[p][k] == v and half[files[p]["station"]] == h})}
                           for h in ("calibration", "held-out")} for v in vals}
    one_half = {k: sorted(v for v, c in cv.items() if min(c[h]["files"] for h in c) == 0) for k, cv in coverage.items()}
    met_half = {}
    for p in met:
        sid = station_id(Path(p).name)
        met_half[p] = half.get(sid, "unassigned (no obs file of this station)")
    return {
        "_doc": "Frozen station split for rinexqc calibration and validation (docs/QC_METRICS.md §8; "
                "tools/qc_split.py). Calibration code reads only calibration files; acceptance numbers come "
                "from the held-out half after the thresholds are frozen; files added to the corpus after the "
                "freeze join neither half.",
        "rule": RULE, "salt": f"{RULE}:", "manifest_sha256": hashlib.sha256(MANIFEST.read_bytes()).hexdigest(),
        "totals": {h: {"files": total[h], "stations": sum(1 for s in half.values() if s == h)}
                   for h in ("calibration", "held-out")},
        "stations": {s: half[s] for s in sorted(half)},
        "files": {p: {"half": half[f["station"]], **{k: f[k] for k in ("station", *keys, "delta_s", "read")}}
                  for p, f in sorted(files.items())},
        "met_files": met_half,
        "coverage": coverage,
        "in_one_half_only": one_half,
    }


def differences(frozen, split):
    """The fields of the frozen split that the recomputed one does not reproduce."""
    out = []
    for k in CHECKED:
        if frozen.get(k) == split.get(k):
            continue
        a, b = frozen.get(k), split.get(k)
        if isinstance(a, dict) and isinstance(b, dict):
            keys = sorted(x for x in set(a) | set(b) if a.get(x) != b.get(x))
            out.append(f"{k}: {len(keys)} entries differ, first {keys[:3]}")
        else:
            out.append(f"{k}: {a!r} vs {b!r}")
    return out


def check(jobs):
    """0 when the frozen split is reproduced from its own files, else 1 (and why)."""
    frozen = json.loads(OUT.read_text(encoding="utf-8"))
    obs, met = sorted(frozen["files"]), sorted(frozen["met_files"])
    now_obs, now_met = members()
    gone = sorted(set(obs) - set(now_obs)) + sorted(set(met) - set(now_met))
    problems = [f"{len(gone)} frozen files are no longer in the manifest, first {gone[:3]}"] if gone else []
    if not gone:
        problems += differences(frozen, compute(jobs, obs, met))
    later = len(set(now_obs) - set(obs)) + len(set(now_met) - set(met))
    same_manifest = frozen["manifest_sha256"] == hashlib.sha256(MANIFEST.read_bytes()).hexdigest()
    print("manifest unchanged since the freeze" if same_manifest else
          f"the manifest changed since the freeze ({later} files added later, in neither half)")
    print("frozen split reproduced" if not problems else "DIFFERS:\n  " + "\n  ".join(problems))
    return 1 if problems else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args(argv)
    if a.check:
        return check(a.jobs)
    split = compute(a.jobs)
    text = json.dumps(split, indent=1, ensure_ascii=False) + "\n"
    if a.write:
        if OUT.exists():
            raise SystemExit(f"{OUT.relative_to(ROOT)} exists: the split is frozen (PLAN §5.9); not overwritten")
        OUT.write_text(text, encoding="utf-8", newline="\n")
    print(json.dumps(split["totals"]), "; in one half only:",
          {k: len(v) for k, v in split["in_one_half_only"].items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
