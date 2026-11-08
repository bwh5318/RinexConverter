"""CDDIS data access (PLAN.md §6, docs/CDDIS.md): listing, partial and whole downloads,
a local cache with a sha256 manifest, checksum verification and two fallbacks.

    python -m rinexcore.cddis selftest [--cache DIR]       # live check of the login and archive
    python -m rinexcore.cddis list data/daily/2026/brdc/
    python -m rinexcore.cddis fetch data/daily/2026/brdc/brdc2740.26n.gz --cache DIR

The only module of rinexcore allowed a package outside the standard library (`requests`, which
Anaconda ships: tests/unit/test_import_purity.py). It runs no outside program.

**The login** (a two-line file: the Earthdata username, then the password) is looked up in
$RINEX_CDDIS_LOGIN, then ../RINEXConvert_Analysis_secrets/cddislogin.txt beside the
repository, then ~/.cddis/cddislogin.txt. It is read only when a request needs it, and sent
only to the exact host urs.earthdata.nasa.gov over https (`EarthdataAuth`). No message, log
line or exception carries its contents.

**HTTPS** (verified on the live archive, 2026-10-30 and 2026-11-07):
- a GET to CDDIS redirects through the login host and back; redirects are followed hop by hop,
  each hop upgraded to https, at most 10;
- a missing file or directory is HTTP 404 with an HTML page (`NotFound`); an HTML page with
  HTTP 200 where data was expected, or a 401, is a login failure (`AuthError`), never retried;
- `<dir>/*?list` gives `name size` lines (files only) and `#` comment lines;
- `Range` requests are honoured through the login (206), so a header is screened from the
  first 24 KB and an interrupted download resumes;
- most directories hold `SHA512SUMS` and `MD5SUMS` (`<hex>  <name>` lines, bare names).

**The cache** mirrors the archive layout under its folder. A file is downloaded once to a
partial file of its source (`<name>.part` from CDDIS, resumed from its length if interrupted;
`<name>.<source>.part` from a fallback, never resumed: one source's bytes are never continued with
another's), verified, then renamed into place, and a line appended to `<cache>/manifest.jsonl`:
the path, size, sha256, source URL, UTC time and how it was verified (`verified`):
- `sha512` or `md5`: the directory's sums file lists the file, and the bytes match;
- `gzip-crc`: the directory has no sums file; the gzip CRC and length checks pass;
- `gzip-crc-unlisted`, `none-unlisted`: the sums file does not list the file (gzip checked, or
  not gzip);
- `gzip-crc-sums-unavailable`: a fallback's copy while CDDIS's sums file could not be read (a
  file that is not gzip is then refused: nothing could verify it; a file CDDIS itself serves is
  refused too when its sums file still cannot be read after the download);
- `gzip-crc-mirror`: a BKG copy whose bytes differ from CDDIS's sums, accepted only with
  `accept_recompressed=True` (BKG compresses some files again: on 2026-11-07 the RINEX inside was
  identical); the entry keeps the checksum expected and the one found, and the decompressed
  size and sha256, so the content can be compared with CDDIS's later;
- `none`: not gzip, in a directory with no sums file; `skipped`: the caller asked for no check.
A malformed sums file is an error (`BadSums`), never taken for a missing one. A file in the cache
whose size and sha256 match its manifest line is never downloaded again, but a cached copy meets
the same rule as a fresh download: one recorded `skipped` or `...-sums-unavailable`, or
`gzip-crc-mirror` for a client without `accept_recompressed`, is verified again when a fetch asks
for verification (a CDDIS copy whose sums still cannot be read is refused and kept; a copy that
fails is removed and downloaded again). One process per cache folder: the manifest is appended,
not locked.

**Fallbacks**, tried in order when CDDIS has no such file or cannot be reached (never after a
login failure, which must be fixed, not routed around):
- the BKG mirror https://igs.bkg.bund.de/root_ftp/IGS/ (no login; IGS stations only), for the
  layouts checked on 2026-11-07: daily station files (`obs/YYYY/DDD/`), merged nav
  (`BRDC/YYYY/DDD/`), 1 Hz files (`highrate/YYYY/DDD/<hour letter a-x>/`) and products
  (`products/WWWW/`);
- anonymous FTPS on gdc.cddis.eosdis.nasa.gov (`/gnss/<path>`), only when an e-mail address is
  given for its password (`ftps_email`, or $RINEX_CDDIS_FTPS_EMAIL). No address is ever taken
  from anywhere else.
The checksums come from CDDIS's sums file whichever source served the file. A transfer that breaks
off (a reset connection, a cut chunk, a read timeout) is a `TransferError`, and the next source is
tried.

At most 4 connections at a time (`fetch_many`), one requests session per thread.
"""

import argparse
import ftplib
import hashlib
import json
import os
import re
import ssl
import sys
import tempfile
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from requests.packages.urllib3.exceptions import HTTPError as _TransportError  # requests' own urllib3

BASE = "https://cddis.nasa.gov/archive/gnss/"
LOGIN_HOST = "urs.earthdata.nasa.gov"
BKG_BASE = "https://igs.bkg.bund.de/root_ftp/IGS/"
FTPS_HOST = "gdc.cddis.eosdis.nasa.gov"
USER_AGENT = "rinexcore-cddis/1.0"
HEAD_BYTES = 24 * 1024
MAX_CONNECTIONS = 4
MAX_HOPS = 10
CHUNK = 1 << 16
SUMS_FILES = (("SHA512SUMS", "sha512", 128), ("MD5SUMS", "md5", 32))
_REDIRECTS = (301, 302, 303, 307, 308)
_ROOT = Path(__file__).resolve().parent.parent


class CddisError(Exception):
    """A download that failed: the archive, the network or the cache."""


class AuthError(CddisError):
    """The Earthdata login is missing or was rejected. Never retried."""


class NotFound(CddisError):
    """The archive has no such file or directory (HTTP 404)."""


class ChecksumError(CddisError):
    """A downloaded file does not match its directory's checksum, or cannot be verified."""


class BadSums(ChecksumError):
    """A directory's sums file that cannot be parsed: never taken for 'no sums file'."""


class TransferError(CddisError):
    """A transfer that broke off part-way (a reset connection, a cut chunk, a read timeout)."""


# ----------------------------------------------------------------------------------------------
# The login
# ----------------------------------------------------------------------------------------------


def credential_paths():
    return [p for p in (
        os.environ.get("RINEX_CDDIS_LOGIN"),
        str(_ROOT.parent / "RINEXConvert_Analysis_secrets" / "cddislogin.txt"),
        str(Path.home() / ".cddis" / "cddislogin.txt"),
    ) if p]


def load_credentials(path=None):
    """(username, password) from the first login file found. Messages name the path only."""
    paths = [str(path)] if path else credential_paths()
    for p in paths:
        if os.path.isfile(p):
            with open(p, "rb") as fh:
                lines = fh.read().decode("utf-8-sig").strip().splitlines()
            if len(lines) < 2 or not lines[0].strip() or not lines[1].strip():
                raise AuthError(f"the login file {p} needs two lines: the Earthdata username, "
                                "then the password")
            return lines[0].strip(), lines[1].strip()
    raise AuthError("no Earthdata login file; looked in: " + ", ".join(paths))


class EarthdataAuth(requests.auth.AuthBase):
    """Basic auth for the exact host urs.earthdata.nasa.gov over https, and nothing else: a
    redirect to a look-alike host or to plain http never gets the password."""

    def __init__(self, username, password):
        self._basic = requests.auth.HTTPBasicAuth(username, password)

    def __call__(self, r):
        u = urlparse(r.url)
        if u.scheme == "https" and u.hostname == LOGIN_HOST:
            return self._basic(r)
        return r

    def __repr__(self):
        return "EarthdataAuth(<hidden>)"


# ----------------------------------------------------------------------------------------------
# Parsers (pure functions, tested offline)
# ----------------------------------------------------------------------------------------------


def parse_listing(text):
    """[(name, size)] from a `*?list` reply. Any line that is neither `name size` nor a `#`
    comment fails closed: the reply is not the listing format this code knows."""
    out = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        if len(parts) != 2 or not parts[1].isdigit():
            raise CddisError(f"unexpected line in a directory listing: {s[:80]!r}")
        out.append((parts[0], int(parts[1])))
    return out


def parse_sums(data, algo, hexlen):
    """{name: (algo, hex)} from a SHA512SUMS or MD5SUMS file (`<hex>  <name>`, or `<hex> *<name>`)."""
    out = {}
    pat = re.compile(rb"^([0-9A-Fa-f]{%d})[ \t]+\*?(\S+)[ \t]*$" % hexlen)
    for ln in data.splitlines():
        if not ln.strip():
            continue
        m = pat.match(ln.strip())
        if not m:
            raise BadSums(f"unexpected line in {algo.upper()}SUMS: {ln[:80]!r}")
        out[m.group(2).decode("latin-1")] = (algo, m.group(1).decode("ascii").lower())
    return out


def is_html(head, content_type=""):
    """An HTML page where data was expected (the login page, an error page)."""
    if "text/html" in (content_type or "").lower():
        return True
    s = head[:512].lstrip().lower()
    return s.startswith(b"<!doctype html") or s.startswith(b"<html")


def gzip_ok(path):
    """True when the file is one or more complete gzip members, each passing its CRC-32 and
    length check, with nothing after the last one."""
    members, inside = 0, False
    try:
        with open(path, "rb") as fh:
            d = zlib.decompressobj(31)
            for chunk in iter(lambda: fh.read(CHUNK), b""):
                while chunk:
                    inside = True
                    d.decompress(chunk)
                    if not d.eof:
                        break
                    members += 1                   # a member ended: the rest starts the next
                    chunk, inside = d.unused_data, False
                    d = zlib.decompressobj(31)
    except (OSError, zlib.error):
        return False
    return members > 0 and not inside


def _is(pattern, s):
    return re.fullmatch(pattern, s) is not None


def bkg_path(rel):
    """The BKG mirror's path for a CDDIS archive path, or None where the layout is not mapped
    (the layouts checked on the live mirror, 2026-11-07)."""
    p = rel.split("/")
    if len(p) == 5 and p[:2] == ["data", "daily"] and _is(r"\d{4}", p[2]) and p[3] == "brdc":
        doy = _doy_of(p[4])
        return f"BRDC/{p[2]}/{doy}/{p[4]}" if doy else None
    if len(p) == 6 and p[:2] == ["data", "daily"] and _is(r"\d{4}", p[2]) and _is(r"\d{3}", p[3]) \
            and _is(r"\d{2}[a-z]", p[4]):
        return f"obs/{p[2]}/{p[3]}/{p[5]}"
    if len(p) == 7 and p[:2] == ["data", "highrate"] and _is(r"\d{4}", p[2]) and _is(r"\d{3}", p[3]) \
            and _is(r"\d{2}[a-z]", p[4]) and _is(r"\d{2}", p[5]) and int(p[5]) < 24:
        return f"highrate/{p[2]}/{p[3]}/{chr(ord('a') + int(p[5]))}/{p[6]}"
    if len(p) == 3 and p[0] == "products" and _is(r"\d{4}", p[1]):
        return f"products/{p[1]}/{p[2]}"
    return None


def _doy_of(name):
    """Day of year of a merged nav file name: brdcDDD0.YYn.gz or XXXX00XXX_R_YYYYDDD0000_..."""
    m = re.match(r"brdc(\d{3})0\.", name) or re.match(r"[A-Z0-9]{9}_[A-Z]_\d{4}(\d{3})\d{4}_", name)
    return m.group(1) if m else None


def _clean(rel, directory):
    rel = rel.replace("\\", "/").lstrip("/")
    if rel.startswith(BASE):
        rel = rel[len(BASE):]
    parts = [x for x in rel.split("/") if x]
    if any(x in (".", "..") or any(ch in x for ch in ":*?#%") for x in parts):
        raise CddisError(f"not an archive path: {rel!r}")
    out = "/".join(parts)
    if directory:
        return out + "/" if out else ""
    if not out or rel.endswith("/"):
        raise CddisError(f"not a file path: {rel!r}")
    return out


# ----------------------------------------------------------------------------------------------
# The client
# ----------------------------------------------------------------------------------------------


class Client:
    """Access to the CDDIS archive with a local cache.

    cache_dir        the cache folder (created when first written)
    login            (username, password), else the login file is looked up when first needed
    login_path       an explicit login file
    connections      parallel downloads in fetch_many, at most MAX_CONNECTIONS
    fallbacks        sources tried after CDDIS: 'bkg', 'ftps'
    ftps_email       the anonymous-FTPS password; without it FTPS is never tried
    accept_recompressed  accept a BKG copy whose bytes differ from CDDIS's sums on its gzip CRC
                     (`gzip-crc-mirror`); off by default, since a CRC proves the gzip intact, not
                     the content the same
    session_factory  a callable giving a requests-like session (tests); one per thread
    log              a callable taking one message string
    """

    def __init__(self, cache_dir, *, login=None, login_path=None, base=BASE,
                 connections=MAX_CONNECTIONS, timeout=120, fallbacks=("bkg", "ftps"),
                 ftps_email=None, accept_recompressed=False, session_factory=None, log=None):
        self.cache = Path(cache_dir)
        self.base = base
        self.connections = max(1, min(int(connections), MAX_CONNECTIONS))
        self.timeout = timeout
        self.fallbacks = tuple(fallbacks)
        self.ftps_email = ftps_email if ftps_email is not None else os.environ.get("RINEX_CDDIS_FTPS_EMAIL")
        self.accept_recompressed = bool(accept_recompressed)
        self._login = login
        self._login_path = login_path
        self._factory = session_factory or self._new_session
        self._local = threading.local()
        self._lock = threading.Lock()
        self._sums = {}
        self._manifest = None
        self.log = log or (lambda msg: None)

    # -- HTTP ----------------------------------------------------------------------------------

    def _new_session(self):
        user, password = self._login or load_credentials(self._login_path)
        s = requests.Session()
        s.auth = EarthdataAuth(user, password)
        s.headers["User-Agent"] = USER_AGENT
        s.headers["Accept-Encoding"] = "identity"   # the bytes as stored, never re-encoded
        return s

    def _session(self):
        s = getattr(self._local, "s", None)
        if s is None:
            s = self._factory()
            self._local.s = s
        return s

    def _get(self, url, headers=None, stream=False):
        """The final reply after following redirects hop by hop, every hop over https."""
        if urlparse(url).scheme != "https":
            raise CddisError(f"not an https URL: {url}")
        s = self._session()
        for _ in range(MAX_HOPS):
            r = s.get(url, allow_redirects=False, stream=stream, headers=headers, timeout=self.timeout)
            if r.status_code not in _REDIRECTS:
                break
            loc = r.headers.get("Location")
            r.close()
            if not loc:
                raise CddisError(f"a redirect from {urlparse(url).hostname} without a Location")
            url = urljoin(url, loc)
            if url.startswith("http://"):
                url = "https://" + url[len("http://"):]
            if urlparse(url).scheme != "https":
                raise CddisError(f"a redirect to a non-https URL ({urlparse(url).scheme})")
        else:
            raise CddisError(f"more than {MAX_HOPS} redirects")
        if r.status_code == 401:
            r.close()
            raise AuthError("the Earthdata login was rejected (HTTP 401); check the account at "
                            "https://urs.earthdata.nasa.gov")
        return r

    def _get_small(self, url):
        """The whole body of a small reply (listing, sums file); NotFound on 404."""
        r = self._get(url)
        try:
            if r.status_code == 404:
                raise NotFound(url)
            if r.status_code != 200:
                raise CddisError(f"HTTP {r.status_code} for {url}")
            body = r.content
            if is_html(body, r.headers.get("Content-Type", "")):
                raise AuthError(f"an HTML page instead of data for {url}: the Earthdata login "
                                "failed (check the account at https://urs.earthdata.nasa.gov)")
            return body
        finally:
            r.close()

    # -- listing, headers, checksums -----------------------------------------------------------

    def listdir(self, rel):
        """[(name, size)] of the files in an archive directory; [] when it does not exist."""
        rel = _clean(rel, directory=True)
        try:
            body = self._get_small(self.base + rel + "*?list")
        except NotFound:
            return []
        return parse_listing(body.decode("latin-1"))

    def head(self, rel, nbytes=HEAD_BYTES):
        """The first nbytes of an archive file (a Range request; not cached)."""
        rel = _clean(rel, directory=False)
        url = self.base + rel
        r = self._get(url, headers={"Range": f"bytes=0-{nbytes - 1}"}, stream=True)
        try:
            if r.status_code == 404:
                raise NotFound(url)
            if r.status_code not in (200, 206):
                raise CddisError(f"HTTP {r.status_code} for {url}")
            buf = bytearray()
            for chunk in _chunks(r, 8192):
                buf += chunk
                if len(buf) >= nbytes:
                    break
            data = bytes(buf[:nbytes])
            if is_html(data, r.headers.get("Content-Type", "")):
                raise AuthError(f"an HTML page instead of data for {url}: the Earthdata login failed")
            return data
        finally:
            r.close()

    def checksums(self, dir_rel):
        """{name: (algo, hex)} from the directory's SHA512SUMS, else its MD5SUMS, else {}.
        A malformed sums file raises BadSums."""
        return self._sums_of(dir_rel)[0]

    def _sums_of(self, dir_rel, again=False):
        """({name: (algo, hex)}, whether the directory has a sums file)."""
        dir_rel = _clean(dir_rel, directory=True)
        with self._lock:
            if dir_rel in self._sums and not again:
                return self._sums[dir_rel]
        found = ({}, False)
        for name, algo, hexlen in SUMS_FILES:
            try:
                found = (parse_sums(self._get_small(self.base + dir_rel + name), algo, hexlen), True)
                break
            except NotFound:
                continue
        with self._lock:
            self._sums[dir_rel] = found
        return found

    def _expected(self, directory, name, again=False):
        """(the (algo, hex) the directory's sums file gives for `name`, or None; the sums file's
        state: 'listed', 'unlisted', 'absent' or 'unavailable: <why>'). A login failure or a
        malformed sums file raises."""
        try:
            sums, present = self._sums_of(directory, again=again)
        except (AuthError, BadSums):
            raise
        except (CddisError, requests.RequestException, OSError) as e:
            return None, f"unavailable: {type(e).__name__}"
        if name in sums:
            return sums[name], "listed"
        return None, "unlisted" if present else "absent"

    # -- the cache -----------------------------------------------------------------------------

    def path(self, rel):
        """Where an archive file lives in the cache (whether or not it is there)."""
        return self.cache.joinpath(*_clean(rel, directory=False).split("/"))

    def manifest(self):
        """{path: the newest manifest entry}."""
        with self._lock:
            if self._manifest is None:
                self._manifest = {}
                mf = self.cache / "manifest.jsonl"
                if mf.is_file():
                    with open(mf, "rb") as fh:
                        for ln in fh:
                            try:
                                e = json.loads(ln)
                            except ValueError:
                                continue       # a line cut by an interrupted write
                            if isinstance(e, dict) and "path" in e:
                                self._manifest[e["path"]] = e
            return dict(self._manifest)

    def _record(self, entry):
        line = (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8")
        with self._lock:
            self.cache.mkdir(parents=True, exist_ok=True)
            with open(self.cache / "manifest.jsonl", "ab") as fh:
                fh.write(line)
            if self._manifest is not None:
                self._manifest[entry["path"]] = entry

    def cached(self, rel):
        """The cached file's path if its size and sha256 match the manifest, else None."""
        rel = _clean(rel, directory=False)
        e = self.manifest().get(rel)
        p = self.path(rel)
        if e and p.is_file() and p.stat().st_size == e["size"] and _sha256(p) == e["sha256"]:
            return p
        return None

    # -- downloads -----------------------------------------------------------------------------

    def _sources(self, rel):
        yield "cddis", self.base + rel
        for f in self.fallbacks:
            if f == "bkg":
                b = bkg_path(rel)
                if b:
                    yield "bkg", BKG_BASE + b
            elif f == "ftps" and self.ftps_email:
                yield "ftps", "/gnss/" + rel

    def fetch(self, rel, verify=True):
        """The cached path of an archive file, downloaded once (resumable) and verified.

        verify  check against the directory's SHA512SUMS/MD5SUMS (a mismatch raises
                ChecksumError and leaves nothing in the cache); with no sums file a .gz file
                must pass its gzip CRC check (the module docstring lists every outcome)."""
        rel = _clean(rel, directory=False)
        directory, name = rel.rsplit("/", 1) if "/" in rel else ("", rel)
        hit = self.cached(rel)
        if hit:
            entry = self.manifest()[rel]
            # one acceptance rule for a cached copy and a fresh download: a result this client
            # would not accept today is checked again (or the copy fetched again)
            if not verify or self._acceptable(entry.get("verified", "")) or self._reverify(hit, entry, directory, name):
                return hit
        dest = self.path(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        expected, sums = self._expected(directory, name) if verify else (None, "skipped")
        if sums.startswith("unavailable"):
            self.log(f"the checksums of {directory}/ could not be read ({sums[13:]})")
        for attempt in (1, 2):
            source, url, part = self._download(rel, dest)
            if sums.startswith("unavailable") and source == "cddis":
                # CDDIS served the file, so its sums file should be readable too: once more
                expected, sums = self._expected(directory, name, again=True)
                if sums.startswith("unavailable"):
                    raise ChecksumError(f"{rel}: CDDIS served the file but not the checksums of "
                                        f"{directory}/ ({sums[13:]}); nothing was cached (the "
                                        "download is kept and resumed by the next fetch)")
            try:
                how = self._verify(part, expected, name, verify, source, sums)
            except ChecksumError:
                part.unlink(missing_ok=True)       # bad bytes are never resumed
                raise
            if how is not None:
                break
            part.unlink(missing_ok=True)           # bad bytes: start once more from nothing
            if attempt == 2:
                raise ChecksumError(
                    f"{rel} from {source} does not match its {expected[0].upper()}SUMS entry, twice; "
                    "nothing was kept" + (" (BKG compresses some files again: accept_recompressed=True "
                                          "accepts its copy on its gzip CRC)" if source == "bkg" else ""))
        os.replace(part, dest)
        for other in self._parts(dest):
            other.unlink(missing_ok=True)          # another source's leftover
        self._record({"path": rel, "size": dest.stat().st_size, "sha256": _sha256(dest),
                      "source": source, "url": url, "verified": how[0], **how[1],
                      "fetched": _now()})
        self.log(f"fetched {rel} from {source} ({how[0]})")
        return dest

    def _acceptable(self, verified):
        """Whether a recorded result stands for this client as it is: `skipped` and
        `...-sums-unavailable` never do, `gzip-crc-mirror` only with accept_recompressed."""
        if verified == "gzip-crc-mirror":
            return self.accept_recompressed
        return verified != "skipped" and not verified.endswith("-sums-unavailable")

    def _reverify(self, path, entry, directory, name):
        """A cached file whose recorded result this client does not accept as it is, checked
        under the rules a fresh download meets: True when it passes (the manifest gains the new
        result), False when it fails (the file is removed, to be downloaded again). A CDDIS copy
        whose sums still cannot be read is refused, as a fresh download from CDDIS would be."""
        expected, sums = self._expected(directory, name)
        source = entry.get("source", "cddis")
        if sums.startswith("unavailable") and source == "cddis":
            raise ChecksumError(f"{entry['path']}: the cached copy from CDDIS cannot be verified, since the "
                                f"checksums of {directory}/ cannot be read ({sums[13:]}); it is kept")
        try:
            how = self._verify(path, expected, name, True, source, sums)
        except ChecksumError:
            if sums.startswith("unavailable"):
                # nothing can verify it now, and a new download could not be verified either:
                # the copy is kept with its weak result (Opus, review round 2)
                raise ChecksumError(f"{entry['path']}: the cached copy cannot be verified, since the "
                                    f"checksums of {directory}/ cannot be read ({sums[13:]}) and it is "
                                    "not gzip; it is kept") from None
            how = None
        if how is None or not self._acceptable(how[0]) and not how[0].endswith("-sums-unavailable"):
            self.log(f"{entry['path']}: the cached copy fails verification; downloading it again")
            path.unlink(missing_ok=True)
            return False
        if how[0] != entry.get("verified"):
            self._record({**entry, "verified": how[0], **how[1], "reverified": _now()})
        return True

    def _verify(self, part, expected, name, verify, source, sums):
        """(how the file was verified, extra manifest fields), or None when its bytes do not
        match the sums (fetch retries once). Raises ChecksumError when nothing can vouch for it."""
        if not verify:
            return "skipped", {}
        if expected:
            got = _digest(part, expected[0])
            if got == expected[1]:
                return expected[0], {}
            if source != "bkg" or not self.accept_recompressed:
                return None
            # BKG compresses some files again (merged nav, station nav, SP3 on 2026-11-07: the
            # same RINEX, other gzip bytes): taken only when asked, on its CRC, with the evidence
            if not (name.endswith(".gz") and gzip_ok(part)):
                raise ChecksumError(f"{name}: BKG's copy matches neither CDDIS's sums nor its own gzip CRC")
            size, digest = _decoded(part)
            return "gzip-crc-mirror", {"expected": f"{expected[0]}:{expected[1]}",
                                       "found": f"{expected[0]}:{got}",
                                       "decoded_size": size, "decoded_sha256": digest}
        suffix = {"absent": "", "unlisted": "-unlisted"}.get(sums, "-sums-unavailable")
        if name.endswith(".gz"):
            if not gzip_ok(part):
                raise ChecksumError(f"{name}: the gzip CRC check fails ({_SUMS_STATE.get(sums, sums)})")
            return "gzip-crc" + suffix, {}
        if suffix == "-sums-unavailable":
            raise ChecksumError(f"{name}: the checksums could not be read ({sums[13:]}) and the file is "
                                "not gzip, so nothing verifies it; nothing was kept")
        return "none" + suffix, {}

    def _part(self, dest, source):
        """The partial file of one source: only CDDIS's is resumed, and only from CDDIS (two
        sources may hold other bytes for the same file)."""
        return dest.with_name(dest.name + (".part" if source == "cddis" else f".{source}.part"))

    def _parts(self, dest):
        return [self._part(dest, s) for s in ("cddis", "bkg", "ftps")]

    def _download(self, rel, dest):
        """(source, url, partial file) once the file is complete in that partial file. Tries
        CDDIS, then the fallbacks."""
        errors = []
        for source, url in self._sources(rel):
            part = self._part(dest, source)
            if source != "cddis":
                part.unlink(missing_ok=True)       # one left by a killed process: never resumed
            try:
                if source == "ftps":
                    self._ftps(url, part)
                else:
                    self._http(url, part)
                return source, url, part
            except AuthError:
                raise
            except NotFound:
                errors.append(f"{source}: not found")
                part.unlink(missing_ok=True)
            except (CddisError, requests.RequestException, OSError, ftplib.Error) as e:
                errors.append(f"{source}: {type(e).__name__}: {e}")
                if source != "cddis":
                    part.unlink(missing_ok=True)   # a fallback's partial bytes are not resumed
        if all(e.endswith("not found") for e in errors):
            raise NotFound(f"{rel}: " + "; ".join(errors))
        raise CddisError(f"{rel}: " + "; ".join(errors))

    def _http(self, url, part):
        have = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={have}-"} if have else None
        r = self._get(url, headers=headers, stream=True)
        try:
            if r.status_code == 404:
                raise NotFound(url)
            if r.status_code == 416 and have:      # nothing past what we have: complete
                return
            if r.status_code not in (200, 206):
                raise CddisError(f"HTTP {r.status_code} for {url}")
            mode = "ab"
            if r.status_code == 206:
                m = re.match(r"bytes (\d+)-", r.headers.get("Content-Range", ""))
                if not m or int(m.group(1)) != have:
                    raise CddisError(f"a partial reply that does not start at byte {have}")
            else:
                mode = "wb"                         # the whole file: start again
            if "text/html" in r.headers.get("Content-Type", "").lower():
                raise AuthError(f"an HTML page instead of data for {url}: the Earthdata login failed")
            first = True
            with open(part, mode) as fh:
                for chunk in _chunks(r, CHUNK):
                    if first:
                        if mode == "wb" and is_html(chunk):
                            raise AuthError(f"an HTML page instead of data for {url}: the "
                                            "Earthdata login failed")
                        first = False
                    fh.write(chunk)
            length = r.headers.get("Content-Length")
            if length is not None:
                want = (have if mode == "ab" else 0) + int(length)
                if part.stat().st_size != want:
                    raise CddisError(f"the download stopped at {part.stat().st_size} of {want} bytes")
        finally:
            r.close()

    def _ftps(self, remote, part):
        ctx = ssl.create_default_context()
        with ftplib.FTP_TLS(FTPS_HOST, context=ctx, timeout=self.timeout) as ftp:
            ftp.login("anonymous", self.ftps_email)
            ftp.prot_p()
            have = part.stat().st_size if part.exists() else 0
            with open(part, "ab" if have else "wb") as fh:
                try:
                    ftp.retrbinary(f"RETR {remote}", fh.write, blocksize=CHUNK, rest=have or None)
                except ftplib.error_perm as e:
                    if str(e).startswith("550"):
                        raise NotFound(remote) from None
                    raise

    def fetch_many(self, rels, verify=True):
        """{rel: path or the exception}, with at most `connections` downloads at a time."""
        rels = list(dict.fromkeys(rels))

        def one(rel):
            try:
                return rel, self.fetch(rel, verify=verify)
            except AuthError:
                raise
            except CddisError as e:
                return rel, e

        with ThreadPoolExecutor(max_workers=self.connections) as ex:
            return dict(ex.map(one, rels))


_SUMS_STATE = {"absent": "the directory has no sums file", "unlisted": "its sums file does not list it"}


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _decoded(path):
    """(size, sha256) of a gzip file's decompressed content (every member), read in chunks."""
    h, n = hashlib.sha256(), 0
    d = zlib.decompressobj(31)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            while chunk:
                out = d.decompress(chunk)
                h.update(out)
                n += len(out)
                if d.eof:
                    chunk = d.unused_data
                    d = zlib.decompressobj(31)
                else:
                    chunk = b""
    return n, h.hexdigest()


def _chunks(r, size):
    """The body's bytes as sent: no Content-Encoding decoding, so a .gz file is never
    decompressed on the way (requests' iter_content would)."""
    raw = getattr(r, "raw", None)
    try:
        if raw is not None and hasattr(raw, "stream"):
            yield from raw.stream(size, decode_content=False)
        else:
            yield from r.iter_content(size)
    except _TransportError as e:            # urllib3's own errors, which requests would wrap
        raise TransferError(f"the transfer broke off: {type(e).__name__}: {e}") from None


def _digest(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256(path):
    return _digest(path, "sha256")


# ----------------------------------------------------------------------------------------------
# Command line and selftest
# ----------------------------------------------------------------------------------------------


SELFTEST_DIR = "data/daily/2026/brdc/"
SELFTEST_FILE = "brdc2740.26n.gz"        # 57,830 bytes; GPS merged nav, 2026 day 274


def selftest(cache_dir=None, log=print):
    """A live check of everything the archive must still do as documented: the login, a
    listing, a Range request, a sums file, a whole download verified by SHA-512, the cache's
    second fetch without the network, resuming a cut download, and 404 for a missing file.
    Returns 0 when every step passes. Prints no credentials."""
    tmp = None
    if cache_dir is None:
        tmp = tempfile.TemporaryDirectory(prefix="cddis-selftest-")
        cache_dir = tmp.name
    failures = []

    def step(what, fn):
        try:
            detail = fn()
            log(f"  ok    {what}" + (f": {detail}" if detail else ""))
        except Exception as e:                      # the selftest reports, it does not stop
            failures.append(what)
            log(f"  FAIL  {what}: {type(e).__name__}: {e}")

    c = Client(cache_dir, fallbacks=())
    rel = SELFTEST_DIR + SELFTEST_FILE
    log(f"CDDIS selftest, cache {cache_dir}")
    listing = {}
    step("login and listing", lambda: listing.update(c.listdir(SELFTEST_DIR)) or
         f"{len(listing)} files in {SELFTEST_DIR}")

    def ranged():
        h = c.head(rel, 512)
        if h[:2] != b"\x1f\x8b" or len(h) != 512:
            raise CddisError("the first 512 bytes are not the start of a gzip file")
        return "512 bytes, gzip magic"
    step("Range request", ranged)
    step("SHA512SUMS", lambda: f"{c.checksums(SELFTEST_DIR)[SELFTEST_FILE][0]} entry found")

    def whole():
        p = c.fetch(rel)
        e = c.manifest()[rel]
        if e["verified"] != "sha512" or e["size"] != listing.get(SELFTEST_FILE):
            raise CddisError(f"verified {e['verified']}, size {e['size']} vs listing "
                             f"{listing.get(SELFTEST_FILE)}")
        return f"{p.stat().st_size} bytes, sha512 verified"
    step("download", whole)

    def again():
        c2 = Client(cache_dir, fallbacks=(), session_factory=_no_network)
        c2.fetch(rel)
        return "served from the cache, no request made"
    step("cache", again)

    def resume():
        p = c.path(rel)
        data = p.read_bytes()
        part = p.with_name(p.name + ".part")
        part.write_bytes(data[:len(data) // 3])
        p.unlink()                                 # not in the cache now: fetch must download
        Client(cache_dir, fallbacks=()).fetch(rel)
        if p.read_bytes() != data:
            raise CddisError("the resumed file differs")
        return f"resumed from byte {len(data) // 3}"
    step("resume", resume)

    def missing():
        try:
            c.head(SELFTEST_DIR + "NO_SUCH_FILE.gz", 16)
        except NotFound:
            return "404 -> NotFound"
        raise CddisError("a missing file did not give NotFound")
    step("missing file", missing)
    if tmp is not None:
        tmp.cleanup()
    log("selftest " + ("passed" if not failures else f"FAILED: {', '.join(failures)}"))
    return 0 if not failures else 1


def _no_network():
    class _S:
        def get(self, *a, **k):
            raise CddisError("the network was used")
    return _S()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m rinexcore.cddis", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("selftest", help="check the login and the archive's behaviour, live")
    s.add_argument("--cache", help="keep the selftest's cache here (default: a temporary folder)")
    s = sub.add_parser("list", help="list an archive directory")
    s.add_argument("dir")
    s = sub.add_parser("fetch", help="download archive files into a cache")
    s.add_argument("paths", nargs="+")
    s.add_argument("--cache", required=True)
    s.add_argument("--no-fallback", action="store_true", help="CDDIS only")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "selftest":
            return selftest(a.cache)
        if a.cmd == "list":
            for name, size in Client(tempfile.gettempdir(), fallbacks=()).listdir(a.dir):
                print(f"{name} {size}")
            return 0
        c = Client(a.cache, fallbacks=() if a.no_fallback else ("bkg", "ftps"), log=print)
        bad = 0
        for rel, got in c.fetch_many(a.paths).items():
            if isinstance(got, Exception):
                bad += 1
                print(f"FAILED {rel}: {got}", file=sys.stderr)
        return 1 if bad else 0
    except AuthError as e:
        print(f"login problem: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
