"""Plain-text extractions of the pinned ICD PDFs (decision D6, PLAN.md §5.10), with the page markers
of specs/text/ (`===== page N =====`), so nav QC can cite the ICDs by page the way the converter
cites the RINEX specs.

    python tools/extract_icd_text.py            # data/pinned/icd/*.pdf -> data/pinned/icd/text/*.txt
    python tools/extract_icd_text.py --verify   # the texts still match their recorded sha256

The extractor is Xpdf's pdftotext, as Git for Windows ships it (`pdftotext -layout -enc UTF-8`);
nothing is installed for it. A dev tool: it runs that program, and shipped code never does
(CLAUDE.md rule 2). The texts sit beside their PDFs in data/ (gitignored: the ICDs are the
operators' documents); tools/reference_pins.json records each text's sha256 with the tool's
version and options, so a text can be regenerated and checked. As with specs/text/, tables lose
some alignment in extraction: check an important table against the PDF.

Standard library only.
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ICD = ROOT / "data" / "pinned" / "icd"
TEXT = ICD / "text"
PINS = ROOT / "tools" / "reference_pins.json"
OPTIONS = ["-layout", "-enc", "UTF-8"]
GIT_PDFTOTEXT = r"C:\Program Files\Git\mingw64\bin\pdftotext.exe"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def find_tool(given=None):
    for p in (given, shutil.which("pdftotext"), GIT_PDFTOTEXT):
        if p and os.path.isfile(p):
            return p
    raise SystemExit("pdftotext not found (Git for Windows ships it in mingw64/bin): pass --pdftotext PATH")


def tool_version(tool):
    r = subprocess.run([tool, "-v"], capture_output=True)
    return (r.stdout + r.stderr).decode("latin-1").splitlines()[0].strip()


def extract(tool, pdf):
    """The text of a PDF with one `===== page N =====` marker before each page (pdftotext ends
    every page with a form feed)."""
    r = subprocess.run([tool, *OPTIONS, str(pdf), "-"], capture_output=True)
    if r.returncode != 0:
        raise SystemExit(f"{pdf.name}: pdftotext failed ({r.returncode}): {r.stderr.decode('latin-1')[:200]}")
    pages = r.stdout.decode("utf-8", errors="replace").split("\f")
    if pages and not pages[-1].strip():
        pages.pop()                        # what follows the last page's form feed
    return "".join(f"\n\n===== page {k} =====\n{text}" for k, text in enumerate(pages, 1)), len(pages)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--pdftotext")
    a = ap.parse_args(argv)
    pins = json.loads(PINS.read_text(encoding="utf-8"))
    texts = pins.setdefault("texts", {})
    if a.verify:
        bad = [k for k, t in texts.items() if not (ROOT / t["path"]).is_file() or sha256(ROOT / t["path"]) != t["sha256"]]
        print(f"{len(texts) - len(bad)} of {len(texts)} texts match" + (f"; differ or missing: {bad}" if bad else ""))
        return 1 if bad else 0
    tool = find_tool(a.pdftotext)
    version = tool_version(tool)
    TEXT.mkdir(parents=True, exist_ok=True)
    for key, pin in sorted(pins["files"].items()):
        if not key.startswith("icd/"):
            continue
        pdf = ROOT / "data" / "pinned" / key
        if sha256(pdf) != pin["sha256"]:
            raise SystemExit(f"{key}: the PDF differs from its pin: not extracted")
        text, n = extract(tool, pdf)
        out = TEXT / (pdf.stem + ".txt")
        out.write_bytes(text.encode("utf-8"))
        texts[key] = {"path": out.relative_to(ROOT).as_posix(), "pages": n, "sha256": sha256(out),
                      "pdf_sha256": pin["sha256"], "tool": version, "tool_sha256": sha256(tool),
                      "options": " ".join(OPTIONS), "made": datetime.date.today().isoformat()}
        print(f"{key}: {n} pages -> {texts[key]['path']}")
    PINS.write_text(json.dumps(pins, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
