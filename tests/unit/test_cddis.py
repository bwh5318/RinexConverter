"""rinexcore/cddis.py offline: a fake HTTP session stands in for the archive, so no network
and no login are needed. The live behaviour is checked by `python -m rinexcore.cddis selftest`
(docs/CDDIS.md); these tests pin the rules PLAN §6 sets: credentials to the exact login host
only, redirects hop by hop over https, HTML or 401 as a login failure, listings and sums files
parsed fail-closed, downloads resumed and verified, the cache served without the network, the
BKG fallback and at most 4 connections."""

import gzip
import hashlib
import os
import random
import tempfile
import threading
import time
import unittest
from pathlib import Path

import requests
from requests.packages.urllib3.exceptions import ProtocolError
from requests.structures import CaseInsensitiveDict

from rinexcore import cddis
from rinexcore.cddis import (AuthError, BadSums, ChecksumError, CddisError, Client, EarthdataAuth,
                             NotFound, TransferError, bkg_path, gzip_ok, parse_listing, parse_sums)


class Raw:
    def __init__(self, body, log):
        self.body, self.log = body, log

    def stream(self, size, decode_content=True):
        self.log.append(("decode_content", decode_content))
        for k in range(0, len(self.body), size):
            yield self.body[k:k + size]


class BrokenRaw(Raw):
    """A body cut after `keep` bytes, the way urllib3 reports a reset connection."""

    def __init__(self, body, log, keep):
        super().__init__(body, log)
        self.keep = keep

    def stream(self, size, decode_content=True):
        self.log.append(("decode_content", decode_content))
        yield self.body[:self.keep]
        raise ProtocolError("Connection broken: ConnectionResetError(10054)")


class Resp:
    def __init__(self, status, body=b"", headers=None, log=None):
        self.status_code = status
        self.headers = CaseInsensitiveDict(headers or {})
        self.content = body
        self.raw = Raw(body, log if log is not None else [])
        self.closed = False

    def iter_content(self, size):
        raise AssertionError("iter_content decodes Content-Encoding: downloads must read raw bytes")

    def close(self):
        self.closed = True


class Archive:
    """A fake archive: files by full URL, with optional per-URL overrides."""

    def __init__(self):
        self.files = {}
        self.calls = []
        self.override = {}
        self.log = []
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0

    def add(self, url, body):
        self.files[url] = body

    def session(self):
        return Session(self)


class Session:
    def __init__(self, archive):
        self.a = archive

    def get(self, url, allow_redirects=True, stream=False, headers=None, timeout=None):
        assert allow_redirects is False
        a = self.a
        with a.lock:
            a.calls.append((url, dict(headers or {})))
            a.active += 1
            a.peak = max(a.peak, a.active)
        try:
            time.sleep(0.002)
            if url in a.override:
                r = a.override[url]
                return r(url, headers) if callable(r) else r
            return self._serve(url, headers)
        finally:
            with a.lock:
                a.active -= 1

    def _serve(self, url, headers):
        """The archive's normal reply (404, 416, 206 or 200)."""
        a = self.a
        body = a.files.get(url)
        if body is None:
            return Resp(404, b"<!DOCTYPE html PUBLIC><html>not found</html>",
                        {"Content-Type": "text/html; charset=UTF-8"}, a.log)
        rng = (headers or {}).get("Range")
        if rng:
            start, end = rng[len("bytes="):].split("-")
            start = int(start)
            end = int(end) if end else len(body) - 1
            if start >= len(body):
                return Resp(416, b"", {}, a.log)
            part = body[start:end + 1]
            return Resp(206, part, {"Content-Range": f"bytes {start}-{start + len(part) - 1}/{len(body)}",
                                    "Content-Length": str(len(part))}, a.log)
        return Resp(200, body, {"Content-Length": str(len(body))}, a.log)


B = cddis.BASE
DIR = "data/daily/2026/brdc/"
NAME = "brdc2740.26n.gz"
REL = DIR + NAME


def broken(body, keep):
    """A 200 reply whose body breaks off after `keep` bytes."""
    r = Resp(200, body, {"Content-Length": str(len(body))})
    r.raw = BrokenRaw(body, [], keep)
    return r


def gz(text, mtime=0):
    return gzip.compress(text, mtime=mtime)


def sums(**files):
    return "".join(f"{hashlib.sha512(b).hexdigest()}  {n}\n" for n, b in files.items()).encode()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.a = Archive()
        self.body = gz(b"     2.00           N: GPS NAV DATA" + random.Random(1).randbytes(4000), mtime=1)
        self.assertGreater(len(self.body), 4000)
        self.a.add(B + REL, self.body)
        self.a.add(B + DIR + "SHA512SUMS", sums(**{NAME: self.body}))

    def client(self, **kw):
        kw.setdefault("fallbacks", ())
        return Client(self.tmp.name, session_factory=self.a.session, **kw)


class Auth(unittest.TestCase):
    def apply(self, url):
        r = requests.Request("GET", url).prepare()
        return EarthdataAuth("user", "pw")(r).headers.get("Authorization")

    def test_only_the_exact_login_host_over_https(self):
        self.assertIsNotNone(self.apply("https://urs.earthdata.nasa.gov/oauth/authorize"))
        for url in ("http://urs.earthdata.nasa.gov/oauth", "https://cddis.nasa.gov/archive/gnss/",
                    "https://urs.earthdata.nasa.gov.evil.example/x", "https://evil.example/urs.earthdata.nasa.gov",
                    "https://xurs.earthdata.nasa.gov/", "https://igs.bkg.bund.de/root_ftp/IGS/"):
            self.assertIsNone(self.apply(url), url)

    def test_repr_hides_the_password(self):
        self.assertNotIn("pw", repr(EarthdataAuth("user", "pw")))


class Credentials(unittest.TestCase):
    def test_messages_name_the_path_not_the_contents(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "login.txt"
            p.write_bytes(b"secretuser-only-one-line\n")
            with self.assertRaises(AuthError) as cm:
                cddis.load_credentials(p)
            self.assertIn(str(p), str(cm.exception))
            self.assertNotIn("secretuser", str(cm.exception))
            p.write_bytes(b"\xef\xbb\xbfname\r\npass word \r\n")
            self.assertEqual(cddis.load_credentials(p), ("name", "pass word"))
            with self.assertRaises(AuthError):
                cddis.load_credentials(Path(d) / "absent.txt")


class Redirects(Base):
    def test_hop_by_hop_and_http_upgraded(self):
        login = "https://urs.earthdata.nasa.gov/oauth/authorize?x=1"
        self.a.override[B + REL] = Resp(302, headers={"Location": login.replace("https", "http")})
        self.a.override[login] = Resp(302, headers={"Location": "https://cddis.nasa.gov/back?code=1"})
        self.a.override["https://cddis.nasa.gov/back?code=1"] = Resp(302, headers={"Location": "/file.gz"})
        self.a.add("https://cddis.nasa.gov/file.gz", self.body)
        r = self.client()._get(B + REL)
        self.assertEqual(r.status_code, 200)
        self.assertEqual([u for u, _ in self.a.calls],
                         [B + REL, login, "https://cddis.nasa.gov/back?code=1", "https://cddis.nasa.gov/file.gz"])

    def test_too_many_hops_and_no_location(self):
        self.a.override[B + REL] = Resp(302, headers={"Location": B + REL})
        with self.assertRaises(CddisError):
            self.client()._get(B + REL)
        self.a.override[B + REL] = Resp(302, headers={})
        with self.assertRaises(CddisError):
            self.client()._get(B + REL)

    def test_non_https_refused(self):
        with self.assertRaises(CddisError):
            self.client()._get("http://cddis.nasa.gov/archive/gnss/x")
        self.a.override[B + REL] = Resp(302, headers={"Location": "ftp://elsewhere/x"})
        with self.assertRaises(CddisError):
            self.client()._get(B + REL)


class Replies(Base):
    def test_401_and_html_are_login_failures(self):
        self.a.override[B + DIR + "*?list"] = Resp(401)
        with self.assertRaises(AuthError):
            self.client().listdir(DIR)
        self.a.override[B + DIR + "*?list"] = Resp(200, b"<html><body>Earthdata Login</body></html>",
                                                   {"Content-Type": "text/html"})
        with self.assertRaises(AuthError):
            self.client().listdir(DIR)
        self.a.override[B + REL] = Resp(200, b"\n  <!DOCTYPE html><html>login</html>")
        with self.assertRaises(AuthError):
            self.client().fetch(REL)
        self.assertFalse(any(Path(self.tmp.name).rglob("*.gz")))

    def test_missing_is_not_found(self):
        self.assertEqual(self.client().listdir("data/daily/2026/999/"), [])
        with self.assertRaises(NotFound):
            self.client().head(DIR + "NOPE.gz")
        with self.assertRaises(NotFound):
            self.client().fetch(DIR + "NOPE.gz")

    def test_listing(self):
        self.a.add(B + DIR + "*?list", b"brdc2740.26n.gz 57830\nBRDC00IGS_R_x.rnx.gz 12\n# Total Files 2\n"
                                       b"# Total Size 57842\n")
        self.assertEqual(self.client().listdir(DIR), [("brdc2740.26n.gz", 57830), ("BRDC00IGS_R_x.rnx.gz", 12)])

    def test_a_bad_sums_file_is_badsums(self):
        with self.assertRaises(BadSums):
            parse_sums(b"zz  name\n", "sha512", 128)
        self.assertTrue(issubclass(BadSums, ChecksumError) and issubclass(TransferError, CddisError))

    def test_listing_and_sums_fail_closed(self):
        with self.assertRaises(CddisError):
            parse_listing("a.gz 12\n<tr><td>a.gz</td></tr>\n")
        with self.assertRaises(CddisError):
            parse_sums(b"abc  name\n", "sha512", 128)
        h = "a" * 128
        self.assertEqual(parse_sums(f"{h}  x.gz\n{h.upper()} *y.gz\n\n".encode(), "sha512", 128),
                         {"x.gz": ("sha512", h), "y.gz": ("sha512", h)})

    def test_head_reads_raw_bytes(self):
        h = self.client().head(REL, 100)
        self.assertEqual(h, self.body[:100])
        self.assertEqual(self.a.calls[-1][1]["Range"], "bytes=0-99")
        self.assertIn(("decode_content", False), self.a.log)

    def test_paths_are_archive_paths(self):
        c = self.client()
        for bad in ("../secrets/x", "data/./x", "data/*?list", "c:/x", "data/x#y", "data/"):
            with self.assertRaises(CddisError, msg=bad):
                c.fetch(bad)


class Fetch(Base):
    def entry(self, c, rel=REL):
        return c.manifest()[rel]

    def test_verified_and_recorded(self):
        c = self.client()
        p = c.fetch(REL)
        self.assertEqual(p.read_bytes(), self.body)
        e = self.entry(c)
        self.assertEqual((e["verified"], e["source"], e["size"]), ("sha512", "cddis", len(self.body)))
        self.assertEqual(e["sha256"], hashlib.sha256(self.body).hexdigest())
        self.assertFalse(p.with_name(p.name + ".part").exists())

    def test_second_fetch_uses_no_network(self):
        self.client().fetch(REL)
        c2 = Client(self.tmp.name, fallbacks=(), session_factory=cddis._no_network)
        self.assertEqual(c2.fetch(REL).read_bytes(), self.body)

    def test_a_changed_cached_file_is_downloaded_again(self):
        c = self.client()
        p = c.fetch(REL)
        p.write_bytes(b"x" * len(self.body))       # same size, other bytes
        n = len(self.a.calls)
        self.assertEqual(self.client().fetch(REL).read_bytes(), self.body)
        self.assertGreater(len(self.a.calls), n)

    def test_resume_from_a_part_file(self):
        c = self.client()
        p = c.path(REL)
        p.parent.mkdir(parents=True)
        p.with_name(p.name + ".part").write_bytes(self.body[:700])
        c.fetch(REL)
        self.assertEqual(p.read_bytes(), self.body)
        ranges = [h.get("Range") for u, h in self.a.calls if u == B + REL]
        self.assertEqual(ranges, ["bytes=700-"])

    def test_resume_when_the_server_sends_it_all(self):
        self.a.override[B + REL] = Resp(200, self.body, {"Content-Length": str(len(self.body))})
        c = self.client()
        p = c.path(REL)
        p.parent.mkdir(parents=True)
        p.with_name(p.name + ".part").write_bytes(b"garbage")
        self.assertEqual(c.fetch(REL).read_bytes(), self.body)

    def test_a_complete_part_file(self):
        c = self.client()
        p = c.path(REL)
        p.parent.mkdir(parents=True)
        p.with_name(p.name + ".part").write_bytes(self.body)
        self.assertEqual(c.fetch(REL).read_bytes(), self.body)      # 416, then verified

    def test_a_partial_reply_at_the_wrong_offset(self):
        self.a.override[B + REL] = Resp(206, self.body[5:], {"Content-Range": f"bytes 5-{len(self.body) - 1}/x"})
        c = self.client()
        p = c.path(REL)
        p.parent.mkdir(parents=True)
        p.with_name(p.name + ".part").write_bytes(self.body[:700])
        with self.assertRaises(CddisError):
            c.fetch(REL)

    def test_a_short_download(self):
        self.a.override[B + REL] = Resp(200, self.body[:-10], {"Content-Length": str(len(self.body))})
        with self.assertRaises(CddisError):
            self.client().fetch(REL)
        self.assertIsNone(self.client().cached(REL))

    def test_checksum_mismatch_twice_keeps_nothing(self):
        bad = bytearray(self.body)
        bad[-12] ^= 1
        self.a.add(B + REL, bytes(bad))
        with self.assertRaises(ChecksumError):
            self.client().fetch(REL)
        self.assertEqual([p for p in Path(self.tmp.name).rglob("*") if p.is_file()], [])
        self.assertEqual(sum(1 for u, _ in self.a.calls if u == B + REL), 2)

    def test_checksum_mismatch_then_good(self):
        bad = bytearray(self.body)
        bad[-12] ^= 1
        seq = [Resp(200, bytes(bad)), Resp(200, self.body)]
        self.a.override[B + REL] = lambda u, h: seq.pop(0)
        self.assertEqual(self.client().fetch(REL).read_bytes(), self.body)

    def test_md5_when_there_is_no_sha512(self):
        del self.a.files[B + DIR + "SHA512SUMS"]
        self.a.add(B + DIR + "MD5SUMS", f"{hashlib.md5(self.body).hexdigest()}  {NAME}\n".encode())
        c = self.client()
        c.fetch(REL)
        self.assertEqual(self.entry(c)["verified"], "md5")

    def test_no_sums_file(self):
        del self.a.files[B + DIR + "SHA512SUMS"]
        c = self.client()
        c.fetch(REL)
        self.assertEqual(self.entry(c)["verified"], "gzip-crc")
        self.a.add(B + DIR + "x.Z", b"\x1f\x9d\x90abc")
        c.fetch(DIR + "x.Z")
        self.assertEqual(self.entry(c, DIR + "x.Z")["verified"], "none")
        self.a.add(B + DIR + "bad.gz", self.body[:-3])
        with self.assertRaises(ChecksumError):
            c.fetch(DIR + "bad.gz")

    def test_a_failed_gzip_check_leaves_no_part_file(self):
        """Its bytes are never resumed: the next fetch downloads the whole file again."""
        del self.a.files[B + DIR + "SHA512SUMS"]
        self.a.add(B + DIR + "bad.gz", self.body[:-3])
        c = self.client()
        for _ in range(2):
            with self.assertRaises(ChecksumError):
                c.fetch(DIR + "bad.gz")
            self.assertEqual([q.name for q in Path(self.tmp.name).rglob("*.part")], [])
        self.assertEqual([h.get("Range") for u, h in self.a.calls if u == B + DIR + "bad.gz"], [None, None])

    def test_a_malformed_sums_file_refuses(self):
        self.a.add(B + DIR + "SHA512SUMS", b"<this is not a sums file>\n")
        with self.assertRaises(BadSums):
            self.client().fetch(REL)
        self.assertNotIn(B + REL, [u for u, _ in self.a.calls])        # nothing downloaded

    def test_unlisted_in_the_sums_file(self):
        self.a.add(B + DIR + "SHA512SUMS", sums(**{"other.gz": b"x"}))
        c = self.client()
        c.fetch(REL)
        self.assertEqual(self.entry(c)["verified"], "gzip-crc-unlisted")

    def test_sums_unreadable_while_cddis_serves_the_file(self):
        """Not taken for 'no sums file': read once more after the download, else refused, with
        the download kept for the next fetch."""
        state = {"down": True}

        def sums_file(u, h):
            if state["down"]:
                raise requests.ConnectionError("timed out")
            return Resp(200, sums(**{NAME: self.body}))
        self.a.override[B + DIR + "SHA512SUMS"] = sums_file
        c = self.client()
        with self.assertRaises(ChecksumError):
            c.fetch(REL)
        self.assertIsNone(c.cached(REL))
        self.assertTrue(c.path(REL).with_name(NAME + ".part").exists())
        state["down"] = False
        self.assertEqual(self.client().fetch(REL).read_bytes(), self.body)
        self.assertEqual(self.entry(self.client())["verified"], "sha512")
        ranges = [h.get("Range") for u, h in self.a.calls if u == B + REL]
        self.assertEqual(ranges, [None, f"bytes={len(self.body)}-"])     # resumed: 416, complete

    def test_sums_readable_on_the_second_try(self):
        seq = [requests.ConnectionError("reset")]

        def sums_file(u, h):
            if seq:
                raise seq.pop()
            return Resp(200, sums(**{NAME: self.body}))
        self.a.override[B + DIR + "SHA512SUMS"] = sums_file
        c = self.client()
        c.fetch(REL)
        self.assertEqual(self.entry(c)["verified"], "sha512")

    def test_a_skipped_check_is_made_when_asked(self):
        """A copy cached with verify=False is checked when a later fetch asks for it, and a bad
        one is downloaded again."""
        bad = bytearray(self.body)
        bad[-12] ^= 1
        self.a.override[B + REL] = Resp(200, bytes(bad), {"Content-Length": str(len(bad))})
        c = self.client()
        c.fetch(REL, verify=False)
        self.assertEqual(self.entry(c)["verified"], "skipped")
        self.assertEqual(c.fetch(REL, verify=False).read_bytes(), bytes(bad))   # as asked: no check
        del self.a.override[B + REL]
        self.assertEqual(c.fetch(REL).read_bytes(), self.body)
        self.assertEqual(self.entry(c)["verified"], "sha512")

    def test_a_skipped_good_copy_is_verified_in_place(self):
        c = self.client()
        c.fetch(REL, verify=False)
        n = sum(1 for u, _ in self.a.calls if u == B + REL)
        c.fetch(REL)
        e = self.entry(c)
        self.assertEqual(e["verified"], "sha512")
        self.assertIn("reverified", e)
        self.assertEqual(sum(1 for u, _ in self.a.calls if u == B + REL), n)   # not downloaded again

    def test_a_broken_transfer_is_resumed_from_cddis(self):
        seq = [broken(self.body, 1000)]
        self.a.override[B + REL] = lambda u, h: seq.pop(0) if seq else Session(self.a)._serve(u, h)
        c = self.client()
        with self.assertRaises(CddisError) as cm:
            c.fetch(REL)
        self.assertNotIsInstance(cm.exception, ChecksumError)
        self.assertIn("TransferError", str(cm.exception))
        self.assertEqual(c.path(REL).with_name(NAME + ".part").stat().st_size, 1000)
        self.assertEqual(c.fetch(REL).read_bytes(), self.body)
        self.assertEqual([h.get("Range") for u, h in self.a.calls if u == B + REL], [None, "bytes=1000-"])


class Fallback(Base):
    BKG = cddis.BKG_BASE + "BRDC/2026/274/" + NAME

    def test_bkg_when_cddis_lacks_the_file(self):
        del self.a.files[B + REL]
        self.a.add(self.BKG, self.body)
        c = self.client(fallbacks=("bkg",))
        c.fetch(REL)
        e = c.manifest()[REL]
        self.assertEqual((e["source"], e["verified"], e["url"]), ("bkg", "sha512", self.BKG))

    def test_bkg_when_cddis_is_unreachable(self):
        def down(u, h):
            raise requests.ConnectionError("unreachable")
        self.a.override[B + REL] = down
        self.a.override[B + DIR + "SHA512SUMS"] = down
        self.a.add(self.BKG, self.body)
        c = self.client(fallbacks=("bkg",))
        c.fetch(REL)
        self.assertEqual(c.manifest()[REL]["verified"], "gzip-crc-sums-unavailable")

    def test_not_gzip_and_no_sums_from_a_fallback_is_refused(self):
        def down(u, h):
            raise requests.ConnectionError("unreachable")
        z = "brdc2740.26n.Z"
        self.a.override[B + DIR + z] = down
        self.a.override[B + DIR + "SHA512SUMS"] = down
        self.a.add(cddis.BKG_BASE + "BRDC/2026/274/" + z, b"\x1f\x9d\x90abc")
        with self.assertRaises(ChecksumError):
            self.client(fallbacks=("bkg",)).fetch(DIR + z)
        self.assertIn(cddis.BKG_BASE + "BRDC/2026/274/" + z, [u for u, _ in self.a.calls])
        self.assertEqual([q for q in Path(self.tmp.name).rglob("*") if q.is_file()], [])

    def test_a_recompressed_mirror_copy(self):
        """Refused by default; taken when asked, with what was expected, what was found and what
        it decodes to."""
        del self.a.files[B + REL]
        content = gzip.decompress(self.body)
        again = gz(content, mtime=99)                          # same content, other gzip bytes
        self.assertNotEqual(again, self.body)
        self.a.add(self.BKG, again)
        with self.assertRaises(ChecksumError) as cm:
            self.client(fallbacks=("bkg",)).fetch(REL)
        self.assertIn("accept_recompressed", str(cm.exception))
        self.assertEqual([q for q in Path(self.tmp.name).rglob("*") if q.is_file()], [])
        c = self.client(fallbacks=("bkg",), accept_recompressed=True)
        c.fetch(REL)
        e = c.manifest()[REL]
        self.assertEqual(e["verified"], "gzip-crc-mirror")
        self.assertEqual(e["expected"], "sha512:" + hashlib.sha512(self.body).hexdigest())
        self.assertEqual(e["found"], "sha512:" + hashlib.sha512(again).hexdigest())
        self.assertEqual((e["decoded_size"], e["decoded_sha256"]), (len(content), hashlib.sha256(content).hexdigest()))

    def test_unrelated_data_from_the_mirror_is_refused(self):
        del self.a.files[B + REL]
        self.a.add(self.BKG, gz(b"unrelated " * 300))
        with self.assertRaises(ChecksumError):
            self.client(fallbacks=("bkg",)).fetch(REL)

    def test_the_mirror_rule_is_bkg_only(self):
        """FTPS is CDDIS itself: its bytes must match the sums whatever the option says."""
        c = self.client(accept_recompressed=True)
        p = Path(self.tmp.name) / "x.gz"
        p.write_bytes(gz(b"other", mtime=5))
        self.assertIsNone(c._verify(p, ("sha512", "0" * 128), "x.gz", True, "ftps", "listed"))
        self.assertIsNone(c._verify(p, ("sha512", "0" * 128), "x.gz", True, "cddis", "listed"))
        self.assertEqual(c._verify(p, ("sha512", "0" * 128), "x.gz", True, "bkg", "listed")[0], "gzip-crc-mirror")

    def test_cddis_bytes_are_never_resumed_from_bkg(self):
        """A transfer cut on CDDIS goes on from BKG from byte 0, and CDDIS's partial file is
        removed once BKG's copy is in place."""
        again = gz(gzip.decompress(self.body), mtime=99)       # BKG's other gzip bytes
        self.a.override[B + REL] = broken(self.body, 1500)
        self.a.add(self.BKG, again)
        c = self.client(fallbacks=("bkg",), accept_recompressed=True)
        p = c.fetch(REL)
        self.assertTrue(gzip_ok(p))
        self.assertEqual(p.read_bytes(), again)
        self.assertEqual([h.get("Range") for u, h in self.a.calls if u == self.BKG], [None])
        self.assertEqual([q.name for q in Path(self.tmp.name).rglob("*.part")], [])

    def test_an_old_cddis_part_is_not_resumed_from_bkg(self):
        del self.a.files[B + REL]                               # CDDIS: 404 now
        self.a.add(self.BKG, self.body)
        c = self.client(fallbacks=("bkg",))
        part = c.path(REL).with_name(NAME + ".part")
        part.parent.mkdir(parents=True)
        part.write_bytes(self.body[:700])
        self.assertEqual(c.fetch(REL).read_bytes(), self.body)
        self.assertEqual([h.get("Range") for u, h in self.a.calls if u == self.BKG], [None])
        self.assertFalse(part.exists())

    def test_a_broken_bkg_transfer_is_not_kept(self):
        del self.a.files[B + REL]
        self.a.override[self.BKG] = broken(self.body, 900)
        c = self.client(fallbacks=("bkg",))
        with self.assertRaises(CddisError):
            c.fetch(REL)
        self.assertEqual([q.name for q in Path(self.tmp.name).rglob("*.part")], [])

    def test_an_abandoned_bkg_part_is_not_resumed(self):
        """A fallback's partial file left by a killed process is started again from byte 0."""
        del self.a.files[B + REL]
        self.a.add(self.BKG, self.body)
        c = self.client(fallbacks=("bkg",))
        part = c.path(REL).with_name(NAME + ".bkg.part")
        part.parent.mkdir(parents=True)
        part.write_bytes(b"left behind!")
        self.assertEqual(c.fetch(REL).read_bytes(), self.body)
        self.assertEqual([h.get("Range") for u, h in self.a.calls if u == self.BKG], [None])
        self.assertFalse(part.exists())

    def test_a_cached_mirror_copy_is_checked_by_a_strict_client(self):
        """One acceptance rule for cached and fresh copies, across client instances: a copy
        cached as gzip-crc-mirror is not served to a client without accept_recompressed."""
        original = self.a.files.pop(B + REL)
        again = gz(gzip.decompress(self.body), mtime=99)
        self.a.add(self.BKG, again)
        lax = self.client(fallbacks=("bkg",), accept_recompressed=True)
        lax.fetch(REL)
        self.assertEqual(lax.manifest()[REL]["verified"], "gzip-crc-mirror")
        self.assertEqual(self.client(fallbacks=("bkg",), accept_recompressed=True).fetch(REL).read_bytes(), again)
        self.a.add(B + REL, original)                           # CDDIS has it again
        strict = self.client(fallbacks=("bkg",))
        self.assertEqual(strict.fetch(REL).read_bytes(), self.body)
        self.assertEqual(strict.manifest()[REL]["verified"], "sha512")

    def test_a_cached_mirror_copy_with_no_cddis_copy_is_refused_by_a_strict_client(self):
        del self.a.files[B + REL]
        self.a.add(self.BKG, gz(gzip.decompress(self.body), mtime=99))
        self.client(fallbacks=("bkg",), accept_recompressed=True).fetch(REL)
        with self.assertRaises(ChecksumError):
            self.client(fallbacks=("bkg",)).fetch(REL)
        self.assertIsNone(self.client().cached(REL))

    def test_a_skipped_cddis_copy_is_refused_while_its_sums_are_unreadable(self):
        """As a fresh download from CDDIS would be; the copy is kept for verify=False."""
        c = self.client()
        c.fetch(REL, verify=False)

        def down(u, h):
            raise requests.ConnectionError("timed out")
        self.a.override[B + DIR + "SHA512SUMS"] = down
        with self.assertRaises(ChecksumError):
            self.client().fetch(REL)
        self.assertEqual(self.client().fetch(REL, verify=False).read_bytes(), self.body)
        del self.a.override[B + DIR + "SHA512SUMS"]
        c = self.client()
        c.fetch(REL)
        self.assertEqual(c.manifest()[REL]["verified"], "sha512")

    def test_an_unverifiable_cached_copy_is_kept(self):
        """A non-gzip copy cached with verify=False from BKG, asked for with verification while the
        sums cannot be read: refused, but not deleted (a new download could not be verified either)."""
        z = "brdc2740.26n.Z"
        bkg = cddis.BKG_BASE + "BRDC/2026/274/" + z
        self.a.add(bkg, b"\x1f\x9d\x90abc")
        c = self.client(fallbacks=("bkg",))
        c.fetch(DIR + z, verify=False)
        self.assertEqual(c.manifest()[DIR + z]["source"], "bkg")

        def down(u, h):
            raise requests.ConnectionError("timed out")
        self.a.override[B + DIR + "SHA512SUMS"] = down
        with self.assertRaises(ChecksumError):
            self.client(fallbacks=("bkg",)).fetch(DIR + z)
        self.assertIsNotNone(self.client().cached(DIR + z))
        self.assertEqual(sum(1 for u, _ in self.a.calls if u == bkg), 1)     # not downloaded again

    def test_a_broken_mirror_copy(self):
        del self.a.files[B + REL]
        self.a.add(self.BKG, gz(b"x" * 500)[:-4])
        with self.assertRaises(ChecksumError):
            self.client(fallbacks=("bkg",)).fetch(REL)

    def test_no_fallback_after_a_login_failure(self):
        self.a.override[B + REL] = Resp(401)
        self.a.add(self.BKG, self.body)
        with self.assertRaises(AuthError):
            self.client(fallbacks=("bkg",)).fetch(REL)
        self.assertNotIn(self.BKG, [u for u, _ in self.a.calls])

    def test_ftps_only_with_an_address(self):
        c = Client(self.tmp.name, fallbacks=("bkg", "ftps"), session_factory=self.a.session, ftps_email="")
        self.assertEqual([s for s, _ in c._sources(REL)], ["cddis", "bkg"])
        old = os.environ.pop("RINEX_CDDIS_FTPS_EMAIL", None)
        try:
            c = Client(self.tmp.name, fallbacks=("ftps",), session_factory=self.a.session)
            self.assertEqual([s for s, _ in c._sources(REL)], ["cddis"])
        finally:
            if old is not None:
                os.environ["RINEX_CDDIS_FTPS_EMAIL"] = old
        c = Client(self.tmp.name, fallbacks=("ftps",), session_factory=self.a.session, ftps_email="a@b.c")
        self.assertEqual(list(c._sources(REL)), [("cddis", B + REL), ("ftps", "/gnss/" + REL)])

    def test_bkg_paths(self):
        cases = {
            "data/daily/2026/brdc/brdc2740.26n.gz": "BRDC/2026/274/brdc2740.26n.gz",
            "data/daily/2026/brdc/BRD400DLR_S_20262740000_01D_MN.rnx.gz":
                "BRDC/2026/274/BRD400DLR_S_20262740000_01D_MN.rnx.gz",
            "data/daily/2026/274/26d/ABMF00GLP_R_20262740000_01D_30S_MO.crx.gz":
                "obs/2026/274/ABMF00GLP_R_20262740000_01D_30S_MO.crx.gz",
            "data/daily/2026/274/26m/ACRG00GHA_R_20262740000_01D_05M_MM.rnx.gz":
                "obs/2026/274/ACRG00GHA_R_20262740000_01D_05M_MM.rnx.gz",
            "data/highrate/2026/274/26d/03/X_15M_01S_MO.crx.gz": "highrate/2026/274/d/X_15M_01S_MO.crx.gz",
            "data/highrate/2026/274/26d/23/X.crx.gz": "highrate/2026/274/x/X.crx.gz",
            "products/2386/IGS0OPSFIN_20252720000_01D_15M_ORB.SP3.gz":
                "products/2386/IGS0OPSFIN_20252720000_01D_15M_ORB.SP3.gz",
        }
        for rel, want in cases.items():
            self.assertEqual(bkg_path(rel), want, rel)
        for rel in ("data/daily/2026/brdc/README", "data/hourly/2026/274/00/x.gz", "products/bias/2025/x.gz",
                    "data/highrate/2026/274/26d/24/x.gz", "products/mgex/2386/x.gz"):
            self.assertIsNone(bkg_path(rel), rel)


class Parallel(Base):
    def test_at_most_four_connections(self):
        files = {f"f{k:02d}.gz": gz(bytes([k]) * 3000) for k in range(16)}
        for n, b in files.items():
            self.a.add(B + DIR + n, b)
        self.a.add(B + DIR + "SHA512SUMS", sums(**files))
        got = Client(self.tmp.name, fallbacks=(), session_factory=self.a.session, connections=9).fetch_many(
            [DIR + n for n in files])
        self.assertTrue(all(isinstance(p, Path) for p in got.values()), got)
        self.assertLessEqual(self.a.peak, cddis.MAX_CONNECTIONS)
        self.assertGreater(self.a.peak, 1)
        self.assertEqual(len(Client(self.tmp.name).manifest()), 16)


class Gzip(unittest.TestCase):
    def check(self, data):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.gz"
            p.write_bytes(data)
            return gzip_ok(p)

    def test_cases(self):
        one = gz(b"abc" * 1000)
        self.assertTrue(self.check(one))
        self.assertTrue(self.check(one + gz(b"more")))            # two members
        self.assertFalse(self.check(one[:-1]))                    # truncated length field
        self.assertFalse(self.check(one[:len(one) // 2]))
        self.assertFalse(self.check(one + b"junk"))
        self.assertFalse(self.check(b""))
        bad = bytearray(one)
        bad[-8] ^= 0xFF                                            # CRC
        self.assertFalse(self.check(bytes(bad)))


if __name__ == "__main__":
    unittest.main()
