"""The reader's own time and peak memory on the two budget files (PLAN.md §3.9, milestone Q0b),
from which rinexqc's resource targets are set (docs/ENVIRONMENT.md).

    python tools/measure_reader.py FILE [FILE ...]      # each pass in a fresh process, 3 runs, best time

Passes, each in its own process so its peak is its own:
  decode    the container: gzip/.Z/Hatanaka layers removed (open_container), the payload in memory
  read      decode + rinexcore's obs reader over every epoch (read_obs_payload, iter_epochs):
            records split and checked, the values left as text (Epoch.data)
  values    read + every observation turned into a number with its LLI and SSI digits, in plain
            Python: what rinexqc's one streaming pass costs before any metric (also counts the
            values, the (satellite, signal) scopes holding one and the satellites)
  validate  decode + rinexcore's validator over the payload (validate.validate), the separate
            compliance pass of §3.9
Peak memory is the process's peak working set and its peak committed memory (Windows
GetProcessMemoryInfo PeakWorkingSetSize and PeakPagefileUsage: the working set alone can
under-report when the machine is short of memory; ru_maxrss elsewhere), including the interpreter
(measured by the 'empty' pass). Run it on an idle machine.

Standard library only. A dev tool: it starts Python subprocesses of itself, and shipped code does not.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def peak_bytes():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        k32 = ctypes.WinDLL("kernel32")
        psapi = ctypes.WinDLL("psapi")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
        psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.PeakWorkingSetSize, pmc.PeakPagefileUsage
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    return rss, None


def one_pass(kind, path):
    from rinexcore.rinexfile import eol_of, first_line, open_container, read_path, sniff
    t0 = time.perf_counter()
    out = {"pass": kind}
    if kind != "empty":
        c = open_container(read_path(path))
        out["decoded_bytes"] = len(c.payload)
        if kind == "read":
            from rinexcore.obs import read_obs_payload
            info = sniff(first_line(c.payload))
            model = read_obs_payload(c.payload, info, eol_of(c.payload))
            n = sum(1 for _ in model.iter_epochs())
            out["epochs"] = n
        elif kind == "values":
            # read, plus every observation turned into a number (float()) and its LLI and SSI
            # characters sliced, in plain Python: the reader leaves values as text (Epoch.data),
            # and this is a concrete baseline of the work every per-value metric of QC needs (a
            # vectorised reading may cost less)
            from rinexcore.obs import read_obs_payload
            info = sniff(first_line(c.payload))
            model = read_obs_payload(c.payload, info, eol_of(c.payload))
            n = values = 0
            scopes, sats = set(), set()
            for ep in model.iter_epochs():
                n += 1
                if not ep.data:
                    continue
                for sat, rec in zip(ep.sats, ep.data):
                    codes = ep.types.codes(sat[0])
                    for j, k in enumerate(range(0, len(rec), 16)):
                        v = rec[k:k + 14]
                        if v.strip():
                            x = float(v)
                            if x:
                                values += 1
                                lli, ssi = rec[k + 14:k + 15], rec[k + 15:k + 16]
                                if (sat, j) not in scopes:
                                    scopes.add((sat, j))
                                    sats.add(sat)
                                    _ = (codes[j] if j < len(codes) else None, lli, ssi)
            out.update(epochs=n, values=values, scopes=len(scopes), satellites=len(sats))
        elif kind == "validate":
            from rinexcore import validate
            out["findings"] = len(validate.validate(c.payload))
    out["seconds"] = time.perf_counter() - t0
    out["peak_bytes"], out["peak_commit_bytes"] = peak_bytes()
    return out


def main(argv):
    if argv[:1] == ["--pass"]:
        print(json.dumps(one_pass(argv[1], argv[2] if len(argv) > 2 else None)))
        return 0
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    results = []
    for path in argv:
        row = {"file": path, "bytes": os.path.getsize(path)}
        for kind in ("empty", "decode", "read", "values", "validate"):
            runs = []
            for _ in range(1 if kind == "empty" else 3):
                p = subprocess.run([sys.executable, __file__, "--pass", kind, path], capture_output=True,
                                   text=True, env=env, check=True)
                runs.append(json.loads(p.stdout))
            best = min(runs, key=lambda r: r["seconds"])
            best["peak_bytes"] = max(r["peak_bytes"] for r in runs)
            commits = [r["peak_commit_bytes"] for r in runs if r["peak_commit_bytes"] is not None]
            best["peak_commit_bytes"] = max(commits) if commits else None
            row[kind] = best
        results.append(row)
        print(json.dumps(row), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
