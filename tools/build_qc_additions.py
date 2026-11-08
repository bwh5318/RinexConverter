"""The QC corpus additions of PLAN.md §5.9 (milestone Q0b), from CDDIS.

    python tools/build_qc_additions.py --select     # screen headers, pick, download (verified) into the cache
    python tools/build_qc_additions.py --install    # copy the picks into data/corpus/, add them to the manifest
    python tools/build_qc_additions.py --select-15s # add the 15 s category to the picks (then --install)

What PLAN §5.9 asks for, and how it is picked here:
  highrate   more 1 Hz data (the corpus had 25 files of 15 min, all 2026 day 274): one hour (four
             15-min files) from 8 stations on each of three other days, receivers round-robin;
  hourly     more hourly 30 s files: 10 stations on each of two other days;
  storm      an ionospherically active day: the 10-11 May 2024 storm (Kp 9), days 2024/131 and
             132, daily 30 s files from stations at |latitude| >= 40 deg (the 1 Hz hour of the
             main phase was planned too, but CDDIS keeps about six months of 1 Hz files: none
             is left for 2024);
  doppler    RINEX 2 files with Doppler (D1 in # / TYPES OF OBSERV): 10, from 2026 day 274;
  15s        daily 15 s files, so the 2-15 s cadence class has the >= 10 held-out source files the
             statistical gates need (QC_METRICS §7; it had 8 files in all): 10 stations on each
             of 2026/200 and 2025/180;
  kinematic  files whose MARKER TYPE is a moving-marker keyword (WATER_CRAFT, FLOATING_BUOY, ...):
             every one found among the RINEX 3/4 daily headers screened.
Stations already in the corpus are taken last, so the additions bring new stations to the
station split (docs/QC_METRICS.md §8). Each manifest entry gets "added": "Q0b" and its category,
so the converter's 480-file acceptance (PLAN §4) can still be reproduced on the original set.

Downloads go through rinexcore/cddis.py (checksums, cache in data/cache/cddis/), screening by the
first 24 KB (tools/build_corpus.py's header parser). Standard library plus requests.
"""
import argparse
import hashlib
import json
import math
import re
import shutil
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import build_corpus as bc                      # noqa: E402  (header parser, brands)
from rinexcore import cddis                     # noqa: E402

CACHE = ROOT / "data" / "cache" / "cddis"
PICKS = ROOT / "data" / "out" / "qc_additions.json"
MANIFEST = ROOT / "tests" / "corpus" / "manifest.json"
CORPUS = ROOT / "data" / "corpus"
# MARKER TYPE keywords of a moving marker (rinex305.txt §5.2.3 p.23, Table 8 p.24; rinex_4.02.txt §5.2.3, Table 8 p.24).
# The spec reads any type but GEODETIC and NON_GEODETIC as moving, but real headers put monument
# descriptions there (PILLAR, STEEL PIPE: 27 of the 2026/274 and 2023/180 files), so only the keywords count.
KINEMATIC = {"SPACEBORNE", "AIRBORNE", "WATER_CRAFT", "GROUND_CRAFT", "FLOATING_BUOY", "FLOATING_ICE",
             "GLACIER", "BALLISTIC", "ANIMAL", "HUMAN"}
# CDDIS keeps 1 Hz data for about the last six months (2026-11-07: 2026/150 on present, 2026/100, 2025 and
# 2024 absent), so the storm day has no 1 Hz files left and the 1 Hz days are recent ones.
HR_DAYS = [(2026, 150), (2026, 250), (2026, 300)]
HOURLY_DAYS = [(2026, 100), (2026, 200)]
STORM_DAYS = [(2024, 131), (2024, 132)]


def latitude(x, y, z):
    a, f = 6378137.0, 1 / 298.257222101
    e2 = f * (2 - f)
    p = math.hypot(x, y)
    if p == 0 and z == 0:
        return None
    lat = math.atan2(z, p * (1 - e2))
    for _ in range(5):
        n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        h = p / math.cos(lat) - n
        lat = math.atan2(z, p * (1 - e2 * n / (n + h)))
    return math.degrees(lat)


def screen(client, rel, name, size, cadence, category):
    try:
        text = bc.unwrap_head(name, client.head(rel + name))
        info = bc.parse_header(text)
    except Exception as e:                       # a screen failure only drops the candidate
        return {"name": name, "error": f"{type(e).__name__}: {e}"}
    if not info:
        return {"name": name, "error": "no header"}
    extra = {}
    for ln in text.splitlines():
        label = ln[60:80].strip()
        if label == "MARKER TYPE":
            extra["marker_type"] = ln[:20].strip().upper()
        elif label == "APPROX POSITION XYZ":
            try:
                extra["lat"] = latitude(*(float(ln[k:k + 14]) for k in (0, 14, 28)))
            except ValueError:
                pass
        elif label == "END OF HEADER":
            break
    return {"name": name, "size": size, "dir": rel, "url": cddis.BASE + rel + name, "cadence": cadence,
            "category": category, **info, **extra, "kind": bc.kind_of(info)}


def station(name):
    return name[:4].upper()


def pick(cands, n, have, key=lambda s: bc.brand(s.get("receiver"))):
    """n candidates, round-robin over receiver brands, new stations first, one per station."""
    groups = defaultdict(list)
    for s in sorted(cands, key=lambda s: (station(s["name"]) in have, s["name"])):
        groups[key(s)].append(s)
    out, used = [], set()
    while len(out) < n and any(groups.values()):
        for b in sorted(groups):
            g = [s for s in groups[b] if station(s["name"]) not in used]
            groups[b] = g
            if g and len(out) < n:
                s = g.pop(0)
                used.add(station(s["name"]))
                out.append(s)
    return out


def select(client):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))["files"]
    have = {station(Path(f["path"]).name) for f in manifest if f["kind"] == "obs"}
    have_names = {Path(f["path"]).name for f in manifest}
    picks = []

    def screened(rel, pattern, cadence, category, limit=400):
        names = [(n, s) for n, s in client.listdir(rel) if re.search(pattern, n) and n not in have_names][:limit]
        with ThreadPoolExecutor(cddis.MAX_CONNECTIONS) as ex:
            got = list(ex.map(lambda ns: screen(client, rel, ns[0], ns[1], cadence, category), names))
        ok = [g for g in got if "error" not in g and g["kind"] == "obs" and g.get("header_complete")]
        print(f"  {rel}: {len(names)} screened, {len(ok)} usable", flush=True)
        return ok

    # highrate: one hour (06 UT) from 8 stations per day; then its other three quarters
    for y, d in HR_DAYS:
        rel = f"data/highrate/{y}/{d:03d}/{y % 100:02d}d/06/"
        first = pick(screened(rel, r"_\d{7}0600_15M_01S_MO\.", "highrate", "highrate"), 8, have)
        listing = {n for n, _ in client.listdir(rel)}
        for s in first:
            for q in ("0600", "0615", "0630", "0645"):
                n = s["name"].replace("0600_15M", f"{q}_15M")
                if n in listing:
                    picks.append({**s, "name": n, "url": cddis.BASE + rel + n})
    # hourly: 10 stations per day, 03 UT
    for y, d in HOURLY_DAYS:
        rel = f"data/hourly/{y}/{d:03d}/03/"
        picks += pick(screened(rel, r"_01H_30S_MO\.", "hourly", "hourly"), 10, have)
    # storm: daily 30 s files at |lat| >= 40 deg, and 1 Hz at 2024/132 00 UT for 4 of them
    storm_stations = []
    for y, d in STORM_DAYS:
        rel = f"data/daily/{y}/{d:03d}/{y % 100:02d}d/"
        c = [s for s in screened(rel, r"_01D_30S_MO\.", "daily", "storm") if abs(s.get("lat") or 0) >= 40]
        got = pick(c, 6, have)
        picks += got
        storm_stations += [station(s["name"]) for s in got]
    rel = "data/highrate/2024/132/24d/00/"
    hr = [s for s in screened(rel, r"_\d{7}0000_15M_01S_MO\.", "highrate", "storm") if abs(s.get("lat") or 0) >= 40]
    hr.sort(key=lambda s: station(s["name"]) not in storm_stations)
    listing = {n for n, _ in client.listdir(rel)}
    for s in pick(hr, 4, have):
        for q in ("0000", "0015", "0030", "0045"):
            n = s["name"].replace("0000_15M", f"{q}_15M")
            if n in listing:
                picks.append({**s, "name": n, "url": cddis.BASE + rel + n})
    # RINEX 2 with Doppler
    rel = "data/daily/2026/274/26d/"
    v2 = [s for s in screened(rel, r"^[a-z0-9]{4}2740\.26d\.", "daily", "doppler")
          if " D1" in " " + s.get("v2_obs_types", "")]
    picks += pick(v2, 10, have)
    # kinematic: every non-static MARKER TYPE among the RINEX 3/4 daily headers screened
    for rel in ("data/daily/2026/274/26d/", "data/daily/2023/180/23d/"):
        k = [s for s in screened(rel, r"_01D_\d\dS_MO\.", "daily", "kinematic", limit=9999)
             if s.get("marker_type", "").split(" ")[0] in KINEMATIC]
        print(f"  kinematic candidates in {rel}: {[(s['name'], s['marker_type']) for s in k]}")
        picks += k
    # one entry per file; download (verified, cached)
    seen, unique = set(), []
    for s in picks:
        if s["name"] not in seen:
            seen.add(s["name"])
            unique.append(s)
    rels = [s["url"][len(cddis.BASE):] for s in unique]
    got = client.fetch_many(rels)
    bad = {r: str(e) for r, e in got.items() if isinstance(e, Exception)}
    for s in unique:
        s["cache"] = str(Path(got[s["url"][len(cddis.BASE):]]).relative_to(ROOT)) if s["url"][len(cddis.BASE):] not in bad else None
    PICKS.write_text(json.dumps({"picks": unique, "failed": bad}, indent=1) + "\n", encoding="utf-8")
    counts = defaultdict(int)
    for s in unique:
        counts[s["category"]] += 1
    print(f"picked {len(unique)} ({dict(counts)}); failed {len(bad)}; written {PICKS.relative_to(ROOT)}")


def select_15s(client):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))["files"]
    have = {station(Path(f["path"]).name) for f in manifest if f["kind"] == "obs"}
    data = json.loads(PICKS.read_text(encoding="utf-8"))
    names = {s["name"] for s in data["picks"]}
    new = []
    for y, d in ((2026, 200), (2025, 180)):
        rel = f"data/daily/{y}/{d:03d}/{y % 100:02d}d/"
        listing = [(n, s) for n, s in client.listdir(rel) if re.search(r"_01D_15S_MO\.", n) and n not in names]
        with ThreadPoolExecutor(cddis.MAX_CONNECTIONS) as ex:
            got = list(ex.map(lambda ns: screen(client, rel, ns[0], ns[1], "daily", "15s"), listing))
        ok = [g for g in got if "error" not in g and g["kind"] == "obs" and g.get("header_complete")]
        chosen = pick(ok, 10, have | {station(s["name"]) for s in new})
        print(f"  {rel}: {len(listing)} 15 s files, {len(ok)} usable, {len(chosen)} picked", flush=True)
        new += chosen
    got = client.fetch_many([s["url"][len(cddis.BASE):] for s in new])
    for s in new:
        r = got[s["url"][len(cddis.BASE):]]
        s["cache"] = None if isinstance(r, Exception) else str(Path(r).relative_to(ROOT))
    data["picks"] += new
    PICKS.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    print(f"added {len(new)} 15 s picks; {sum(1 for s in new if not s['cache'])} failed")


def install():
    data = json.loads(PICKS.read_text(encoding="utf-8"))
    m = json.loads(MANIFEST.read_text(encoding="utf-8"))
    have = {f["path"] for f in m["files"]}
    keep = ("url", "dir", "cadence", "kind", "version_str", "ftype", "sys", "crx", "marker", "receiver",
            "rec_fw", "antenna", "pgm", "interval", "obs_systems", "v2_obs_types", "header_complete",
            "marker_type", "category")
    added = 0
    for s in data["picks"]:
        if not s.get("cache"):
            continue
        ver = bc.norm_version(s["version_str"])
        rel = f"{s['kind']}/v{ver}/{s['name']}"
        if rel in have:
            continue
        dest = CORPUS / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / s["cache"], dest)
        b = dest.read_bytes()
        m["files"].append({"path": rel, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest(), "version": ver,
                           "added": "Q0b", **{k: s[k] for k in keep if k in s}})
        added += 1
    MANIFEST.write_text(json.dumps(m, indent=1), encoding="utf-8")   # as build_corpus.py writes it
    print(f"installed {added} files; the manifest holds {len(m['files'])}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--select", action="store_true")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--select-15s", action="store_true")
    a = ap.parse_args(argv)
    if a.select:
        select(cddis.Client(CACHE, log=lambda m: None))
    if a.select_15s:
        select_15s(cddis.Client(CACHE, log=lambda m: None))
    if a.install:
        install()
    return 0


if __name__ == "__main__":
    sys.exit(main())
