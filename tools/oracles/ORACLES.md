# Oracles

Outside programs the tests may run to cross-check (CLAUDE.md rule 2): never run by shipped
code, and a test that needs a missing one is skipped. Each sits in `tools/oracles/<name>/`
(gitignored); this file is the record.

| Name | Version | Source | Retrieved | sha256 |
|---|---|---|---|---|
| RNXCMP package (zip) | 4.2.0, Windows mingw 64-bit | `https://terras.gsi.go.jp/ja/crx2rnx/RNXCMP_4.2.0_Windows_mingw_64bit.zip` (GSI), 203,557 bytes | 2026-11-01 | `58080794cda5a14d7088b921fd75728257e70182d242573e6926d7f8efaa3eae` |
| `rnxcmp/RNX2CRX.exe` | 4.2.0 (`-h`: "ver.4.2.0") | from that zip, 545,044 bytes | 2026-11-01 | `087236f907544016bfc858d855ce10aa0ca69075b2ed8293b0f9b9b2be37f2ae` |
| `rnxcmp/CRX2RNX.exe` | 4.2.0 | from that zip, 338,911 bytes | 2026-11-01 | `bd8f57ce6a314764305a038816e643d9b7d8759f702197108e65fb732e7f1cca` |
| RTKLIB-EX package (zip) | 2.5.1 (release `v2.5.1`, 2026-06-22; rtklibexplorer's demo5 line, renamed RTKLIB-EX after b34L) | `https://github.com/rtklibexplorer/RTKLIB/releases/download/v2.5.1/RTKLIB_EX_2.5.1.zip`, 34,411,973 bytes (GitHub publishes no checksum for it) | 2026-11-07 | `0b20c940b1939b0701f0ee027daf5225221120dbff50c3f563f8705fd0b496f5` |
| `rtklib/rnx2rtkp.exe` | 2.5.1 | from that zip, 1,468,416 bytes | 2026-11-07 | `e3dcb3d7ebc57ed8fb3d48f6be2de70c0744b6ad56913846e4b303297a348926` |
| `rtklib/convbin.exe` | 2.5.1 | from that zip, 1,361,920 bytes | 2026-11-07 | `245647b373cdc95f369dac2187027b36fe7dd0e035c57e2d48582bfb72f75d0b` |

The zip's sha256 is the `package_sha256` recorded in
`reference/tools/rnxcmp-4.2.0/provenance.json` (retrieved 2026-09-06), and CRX2RNX.exe is
byte-identical to the copy there, so both programs come from the package the project already
used. The zip holds only the two executables; the GSI licence is in
`reference/tools/rnxcmp-4.2.0/LICENSE.txt`. Citation (GSI licence): Hatanaka, Y. (2008), A
Compression Format and Tools for GNSS Observation Data, Bulletin of the Geospatial
Information Authority of Japan, 55, 21-30.

RTKLIB is the SPP oracle of Q4 (PLAN §5.9, decision D2: fetched once in Q0b, pinned). RTKLIB is
BSD-2-Clause (T. Takasu; the demo5/EX changes by rtklibexplorer). The zip also holds the GUI
programs and sample configurations, which are not used.

Not here (2026-11-07): **Anubis** (D2, the Q3 oracle) is downloadable only after registering an
account at gnutsoftware.com, which is the user's to do; gfzrnx not now (it needs the user's
licence); no teqc copy.
