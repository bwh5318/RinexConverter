"""Fetch, once, the reference inputs the user approved, and pin them (URL, version, date, sha256).

    python tools/fetch_reference.py --igs        # files.igs.org: ATX, rcvr_ant.tab, metadata SINEX, site logs
    python tools/fetch_reference.py --icd        # the operator ICDs of D6 (the ICDS table below)
    python tools/fetch_reference.py --verify     # re-hash every pinned file

Decisions D2 and D6 (PLAN.md §5.10, docs/DECISIONS.md 2026-11-06): each file is fetched once
from its source and pinned. The files go to `data/pinned/<group>/` (gitignored: data is never
committed); the pins go to `tools/reference_pins.json` (committed). A pinned file is never
fetched again: `--verify` checks it, and a changed file is an error, not an update. A newer
version is a new pin, made on purpose (a new entry in the tables below).

Site logs: the IGS logs (`pub/station/log/`, `ssssmmccc_YYYYMMDD.log`) of the stations in the
obs corpus (tests/corpus/manifest.json), matched by the 9-character name where the corpus file
has one and by the 4-character ID otherwise; the newest log of each.

Standard library plus requests (CLAUDE.md: requests is allowed in tools/). No login is sent.
"""
import argparse
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
PINS = ROOT / "tools" / "reference_pins.json"
DEST = ROOT / "data" / "pinned"
UA = "rinexconvert-reference-fetch/1.0"
IGS = "https://files.igs.org/pub/station/"

# (group, name, url, version) -- files.igs.org, D2. Versioned names where the IGS publishes them.
IGS_FILES = [
    ("igs", "igs20_2437.atx", IGS + "general/igs20_2437.atx", "igs20 ANTEX, GPS week 2437"),
    ("igs", "igs_satellite_metadata_2441.snx", IGS + "general/igs_satellite_metadata_2441.snx",
     "IGS satellite metadata SINEX, GPS week 2441"),
    ("igs", "rcvr_ant.tab", IGS + "general/rcvr_ant.tab", "rcvr_ant.tab as served on the retrieval date"),
]

# (group, name, url, version) -- the operators' ICDs, D6, each from the operator's own site
# (located 2026-11-07). Not here yet, for the user to decide (docs/DECISIONS.md 2026-11-07):
# IS-QZSS-PNT-006 (qzss.go.jp offers it only after accepting its terms of use) and the GLONASS
# ICDs (russianspacesystems.ru's TLS chain does not verify; glonass-iac.ru has no ICD); also
# IS-GPS-705J (L5 CNAV) and IS-GPS-800J (L1C CNAV-2), which D6 does not name.
_GPS = "https://www.gps.gov/sites/default/files/"
_BDS = "http://en.beidou.gov.cn/SYSTEMS/ICD/"
_ISRO = "https://www.isro.gov.in/media_isro/pdf/SateliteNavigation/"
ICDS = [
    ("icd", "IS-GPS-200N.pdf", _GPS + "2025-07/IS-GPS-200N.pdf", "IS-GPS-200 Rev N (01-AUG-2022)"),
    ("icd", "IRN-IS-200N-003.pdf", _GPS + "2025-07/IRN-IS-200N-003.pdf", "IRN-IS-200N-003 (amends Rev N)"),
    ("icd", "IRN-IS-200N-004.pdf", "https://gps.gov/sites/default/files/2026-09/IRN-IS-200N-004_RFC519_20260616.pdf",
     "IRN-IS-200N-004 (amends Rev N; RFC-519, 2026-06-16)"),
    ("icd", "Galileo_OS_SIS_ICD_v2.1.pdf",
     "https://www.gsc-europa.eu/sites/default/files/sites/all/files/Galileo_OS_SIS_ICD_v2.1.pdf",
     "Galileo OS SIS ICD Issue 2.1"),
    ("icd", "BDS-SIS-ICD-B1I-3.0.pdf", _BDS + "201902/P020190227702348791891.pdf", "BDS SIS ICD open service B1I v3.0 (2019-02-27)"),
    ("icd", "BDS-SIS-ICD-B3I-1.0.pdf", _BDS + "201806/P020180608516798097666.pdf", "BDS SIS ICD open service B3I v1.0 (2018-02-09)"),
    ("icd", "BDS-SIS-ICD-B1C-1.0.pdf", _BDS + "201806/P020180608519640359959.pdf", "BDS SIS ICD open service B1C v1.0 (2017-12-27 listing 2018-06-03)"),
    ("icd", "BDS-SIS-ICD-B2a-1.0.pdf", _BDS + "201806/P020180608518432765621.pdf", "BDS SIS ICD open service B2a v1.0 (2017-12-27)"),
    ("icd", "BDS-SIS-ICD-B2b-1.0.pdf", _BDS + "202008/P020231201537880833625.pdf", "BDS SIS ICD open service B2b v1.0 (2020-08-03)"),
    ("icd", "irnss_sps_icd_version1.1-2017.pdf", _ISRO + "irnss_sps_icd_version1.1-2017.pdf",
     "ISRO-IRNSS-ICD-SPS-1.1 (L5, S; August 2017)"),
    ("icd", "NavIC_SPS_ICD_L1_final.pdf", _ISRO + "NavIC_SPS_ICD_L1_final.pdf", "ISRO-NAVIC-ICD-SPS-L1-1.0 (August 2023)"),
]


def load_pins():
    if PINS.is_file():
        return json.loads(PINS.read_text(encoding="utf-8"))
    return {"_doc": "Reference inputs fetched once and pinned (tools/fetch_reference.py; D2, D6). "
                    "Files in data/pinned/ (gitignored).", "files": {}}


def save_pins(pins):
    pins["files"] = dict(sorted(pins["files"].items()))
    PINS.write_text(json.dumps(pins, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(session, group, name, url, version, pins):
    key = f"{group}/{name}"
    path = DEST / group / name
    if key in pins["files"]:
        p = pins["files"][key]
        if path.is_file() and sha256(path) == p["sha256"]:
            return "pinned"
        if path.is_file():
            raise SystemExit(f"{key}: the file differs from its pin ({p['sha256'][:12]}...): not replaced")
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    with session.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        if "text/html" in r.headers.get("Content-Type", "") and not name.endswith((".htm", ".html")):
            raise SystemExit(f"{key}: an HTML page instead of the file ({url})")
        with open(part, "wb") as fh:
            for chunk in r.raw.stream(1 << 16, decode_content=False):
                fh.write(chunk)
        length = r.headers.get("Content-Length")
        if length is not None and part.stat().st_size != int(length):
            got = part.stat().st_size
            part.unlink()
            raise SystemExit(f"{key}: the download stopped at {got} of {length} bytes: not kept")
    part.replace(path)
    digest = sha256(path)
    if key in pins["files"] and pins["files"][key]["sha256"] != digest:
        path.unlink()
        raise SystemExit(f"{key}: the source now serves other bytes than the pin: not kept")
    pins["files"][key] = {"url": url, "version": version, "bytes": path.stat().st_size, "sha256": digest,
                          "retrieved": datetime.date.today().isoformat()}
    return "fetched"


def corpus_stations():
    m = json.loads((ROOT / "tests" / "corpus" / "manifest.json").read_text(encoding="utf-8"))
    long_names, short = set(), set()
    for f in m["files"]:
        if f["kind"] != "obs":
            continue
        base = f["path"].rsplit("/", 1)[-1]
        mm = re.match(r"([A-Z0-9]{4}\d\d[A-Z]{3})_", base)
        (long_names.add(mm.group(1).lower()) if mm else short.add(base[:4].lower()))
    return long_names, short


def site_logs(session):
    r = session.get(IGS + "log/", timeout=120)
    r.raise_for_status()
    names = re.findall(r'href="([a-z0-9]{9}_\d{8}\.log)"', r.text)
    newest = {}
    for n in names:
        sta = n[:9]
        if sta not in newest or n > newest[sta]:
            newest[sta] = n
    long_names, short = corpus_stations()
    want = {s: n for s, n in newest.items() if s in long_names or s[:4] in short}
    missing = sorted(long_names - set(want)) + sorted(s for s in short if not any(k[:4] == s for k in want))
    return [("igs-log", n, IGS + "log/" + n, f"site log {n[:9]} dated {n[10:18]}") for n in sorted(want.values())], missing


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--igs", action="store_true")
    ap.add_argument("--icd", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args(argv)
    pins = load_pins()
    if a.verify:
        bad = 0
        for key, p in pins["files"].items():
            path = DEST / key
            ok = path.is_file() and sha256(path) == p["sha256"]
            bad += not ok
            if not ok:
                print(f"BAD   {key}")
        print(f"{len(pins['files']) - bad} of {len(pins['files'])} pinned files verified")
        return 1 if bad else 0
    s = requests.Session()
    s.headers["User-Agent"] = UA
    s.headers["Accept-Encoding"] = "identity"
    todo = []
    if a.igs:
        todo += IGS_FILES
        logs, missing = site_logs(s)
        todo += logs
        print(f"{len(logs)} site logs for corpus stations; no IGS log for {len(missing)}: {' '.join(missing)}")
        pins["site_logs_missing"] = {"checked": datetime.date.today().isoformat(), "stations": missing,
                                     "_doc": "corpus obs stations (9-character name, else 4-character ID) "
                                             "with no log in files.igs.org pub/station/log/ on that date"}
    if a.icd:
        todo += ICDS
    counts = {}
    try:
        for group, name, url, version in todo:
            how = fetch(s, group, name, url, version, pins)
            counts[how] = counts.get(how, 0) + 1
    finally:
        save_pins(pins)
    print(", ".join(f"{v} {k}" for k, v in counts.items()) or "nothing to do")
    return 0


if __name__ == "__main__":
    sys.exit(main())
