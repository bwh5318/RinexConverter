"""Navigation record fields by name, per version, record type, system and message.

rinexcore.nav keeps the numeric fields of a navigation record in ``NavRecord.vals`` by position
only: the SV / EPOCH / SV CLK line (line 0) holds 3 slots after the epoch and every further
line (BROADCAST ORBIT n, or message line n) holds 4, so BROADCAST ORBIT k starts at position
3 + 4 (k - 1). This module names those positions, from the record description tables of the
RINEX documents in specs/text/ (PLAN.md section 5.4: "a named-field table goes into
rinexcore/spec/, with its own spec citations"):

    RINEX 2.10/2.11  Tables A4 (GPS), A11 (GLONASS), A16 (GEO/SBAS)
    RINEX 3.00/3.01  Tables A5, A7, A9, A11;  3.02 Tables A6, A8, A10, A12, A13, A14;
    RINEX 3.03-3.05  Tables A6, A8, A10, A12, A14, A16, A18
    RINEX 4.00/4.01  Tables A9-A34;  4.02 Tables A9-A40

Pages are the PDF pages of the ``===== page N =====`` markers; rinex210.txt and rinex211.txt
have none and are cited by line (l.N). 3.03 Update 1 carries the version number 3.03, so the
3.03 rows cite both texts (their nav tables are field for field the same, at the same pages).

Each line of a layout is a tuple of names, one per field the line defines, in order; SPARE
('-') is a field the table calls spare or blank. A RINEX 4 line that defines fewer fields
than its slots ('4X,2E19.12') has a shorter tuple; names() pads it back to the vals positions.

Rules this table follows (the spec ambiguities met, and what was chosen, are in NOTES below):
  * the same quantity has the same name in every system and version (toe, sqrtA, e, i0, t_tm,
    health, ...), with the meaning and unit VOCABULARY gives; where the meaning changes between
    versions, so does the name (t_k_day / t_k_week, gamma_n / neg_gamma_n, t_tm_day / t_tm,
    fit_interval / fit_flag / fit_interval_or_flag, codes_L2 / eph_status). Bit-coded fields
    (health, the flags) keep one name across systems; their bits depend on the system and
    message, as VOCABULARY says;
  * a record type is tabled from the version whose text first defines it. A record of that
    system or message type in an older version (the RINEX 2 Galileo, BeiDou, QZSS and NavIC
    records some files carry; BeiDou or QZSS in 3.00/3.01; GLONASS L1OC in 4.01; SBAS in
    2.00/2.01) has no spec layout: it gets the first defining version's layout, marked
    non-standard (Layout.standard False);
  * RINEX 2.00/2.01 and 2.12 have no text in specs/text: 2.00/2.01 are the 2.10 tables less the
    changes rinex210.txt lists for 2.10, and 2.12 is read as 2.11.

Functions: layout() (lines and citation), names() (by vals position), index(), value() (the
raw token of a NavRecord field), standard(), entries() (the whole table, for tests).

Standard library only (PLAN.md section 0). There is no parsing here: value() reads the tokens
rinexcore.nav already split.
"""

import re

SPARE = "-"

# ---------------------------------------------------------------------------
# vocabulary: name -> meaning and unit as the spec gives them
# ---------------------------------------------------------------------------
# Unit abbreviations: s seconds, m metres, km kilometres, rad radians, sfu solar flux units.
VOCABULARY = {
    # --- clock (line 0) ---
    "af0": "SV clock bias (s): GPS/QZSS/Galileo/BDS/NavIC 'SV clock bias' (a_f0); SBAS "
           "'SV clock bias (sec) (aGf0)'",
    "af1": "SV clock drift (s/s): 'SV clock drift' (a_f1); SBAS 'SV relative frequency bias (aGf1)'",
    "af2": "SV clock drift rate (s/s2) (a_f2)",
    "neg_tau_n": "GLONASS SV clock bias as stored, -TauN (s): '(-TauN)' in every version; the "
                 "broadcast values are stored as -TauN, +GammaN, -TauC to follow the GPS sign "
                 "convention (rinex210.txt section 8.2 l.718-726; rinex_4.02.txt section 5.4.4 p.42)",
    "gamma_n": "GLONASS SV relative frequency bias as stored, +GammaN (s/s), RINEX 2.01 and later",
    "neg_gamma_n": "GLONASS relative frequency bias as RINEX 2.00 stores it, -GammaN (s/s): 'The "
                   "original definition asked for -TauN, -GammaN, +TauC' and 2.01 was introduced "
                   "for the corrected sign (rinex210.txt l.171-180). The opposite sign of gamma_n",
    "beta": "GLONASS CDMA SV clock drift rate, Beta (s/s2)",
    # --- times ---
    "toe": "Time of ephemeris (s of the system week: GPS, GAL, BDT or NavIC week)",
    "t_op": "CNAV / CNAV-2 / BDS CNAV-1..3 data predict time t_op (s)",
    "t_tm": "Transmission time of message (s of the week of the constellation's system time; "
            "SBAS: GPS seconds of the week), adjusted by +-604800 to the reported week, so it "
            "may be negative or exceed 604800; .9999E9 / .999999999999E+09 if not known "
            "(rinex305.txt Table A6 note **; rinex_4.02.txt section 6.11 p.51, which also gives "
            "the time scale of the GLONASS L1OC/L3OC t_tm, the Tables A16/A17 giving none). "
            "STO/EOP: seconds since the start of the reference epoch's week (Table A33 note 4*)",
    "t_tm_day": "SBAS message frame time, s of the GPS day (RINEX 2.10 Table A16 l.1656); 2.11 "
                "redefined it as t_tm, GPS seconds of the week (rinex211.txt section 9.2 "
                "l.909-915)",
    "t_k_day": "GLONASS message frame time tk, s of the UTC day, 0 <= tk < 86400 (RINEX 2: "
               "rinex211.txt Table A11 l.1718-1719)",
    "t_k_week": "GLONASS message frame time tk + nd*86400, s of the UTC week (RINEX 3 and 4 FDMA: "
                "rinex300.txt Table A9 p.36 ... rinex_4.02.txt Table A15 p.87); the day of RINEX 2 "
                "(t_k_day) became the week at 3.00",
    "T_in": "GLONASS CDMA Tin (s of the day, UTC(SU))",
    "week": "Week number to go with toe, continuous, on the GPS week count: GPS week ('not "
            "mod(1024)'), Galileo week (= GST week + 1024 + n*4096, identical to the GPS week), "
            "QZSS GPS week, NavIC 'IRN week ... counted from 1980 (same as GPS)'",
    "bdt_week": "BDT week number, continuous, counted from 1 January 2006 (BDT week = broadcast "
                "week + n*8192; rinex305.txt Table A14 note ***)",
    "wn_op": "GPS continuous week number of t_op with the ambiguity resolved (CNAV, CNAV-2)",
    # --- issue / age of data ---
    "IODE": "Issue of data, ephemeris (GPS/QZSS LNAV; BDS CNAV-1/2: 'the IODE are the same as "
            "the 8 LSBs of IODC')",
    "IODC": "Issue of data, clock (GPS/QZSS LNAV; BDS CNAV-1/2)",
    "IODnav": "Galileo issue of data of the nav batch",
    "IODEC": "NavIC issue of data, ephemeris and clock",
    "AODE": "BDS D1/D2 age of data, ephemeris (field range 0-31, BeiDou ICD Table 5-8); "
            "rinex302.txt labels the same field 'IODE' (see NOTES): not an issue of data",
    "AODC": "BDS D1/D2 age of data, clock (field range 0-31, BeiDou ICD Table 5-6); "
            "rinex302.txt labels the same field 'IODC' (see NOTES)",
    "IODN": "SBAS issue of data navigation (RTCA DO-229: the 8 first bits after the message type "
            "of MT9), RINEX 2.11 and later",
    "E_n": "GLONASS FDMA age of operational information, E (days)",
    "E_E": "GLONASS CDMA AODE (EE), age of the ephemeris (days)",
    "E_T": "GLONASS CDMA AODC (ET), age of the clock (days)",
    # --- Keplerian orbit ---
    "Crs": "Amplitude of the sine harmonic correction to the orbit radius, C_rs (m)",
    "Crc": "Amplitude of the cosine harmonic correction to the orbit radius, C_rc (m)",
    "Cuc": "Amplitude of the cosine harmonic correction to the argument of latitude, C_uc (rad)",
    "Cus": "Amplitude of the sine harmonic correction to the argument of latitude, C_us (rad)",
    "Cic": "Amplitude of the cosine harmonic correction to the inclination, C_ic (rad)",
    "Cis": "Amplitude of the sine harmonic correction to the inclination, C_is (rad)",
    "delta_n": "Mean motion difference, Delta n (rad/s); CNAV/CNAV-2/BDS CNAV-1..3/NavIC L1NV: "
               "Delta n0, its value at the reference time",
    "delta_n_dot": "Rate of the mean motion difference, Delta n0 dot (rad/s2)",
    "M0": "Mean anomaly at the reference time (rad)",
    "e": "Eccentricity (dimensionless)",
    "sqrtA": "Square root of the semi-major axis (sqrt(m)); CNAV/CNAV-2/BDS CNAV-1..3: sqrt(A0), "
             "its value at the reference time (4.00/4.01 print 'sqrt(A)' there)",
    "A_dot": "Rate of the semi-major axis, A DOT (m/s)",
    "OMEGA0": "Longitude of the ascending node at the weekly epoch, OMEGA0 (rad) (the QZSS "
              "RINEX 3 and 4 LNAV tables print 'OMEGA')",
    "i0": "Inclination at the reference time (rad)",
    "omega": "Argument of perigee (rad)",
    "OMEGA_DOT": "Rate of right ascension, OMEGA DOT (rad/s)",
    "IDOT": "Rate of inclination (rad/s)",
    # --- GLONASS / SBAS state vector ---
    "x": "Satellite position X (km)",
    "y": "Satellite position Y (km)",
    "z": "Satellite position Z (km)",
    "x_dot": "Velocity X dot (km/s)",
    "y_dot": "Velocity Y dot (km/s)",
    "z_dot": "Velocity Z dot (km/s)",
    "x_ddot": "X acceleration (km/s2)",
    "y_ddot": "Y acceleration (km/s2)",
    "z_ddot": "Z acceleration (km/s2)",
    "freq_num": "GLONASS frequency number (-7 ... +13; the 3.00/3.01 tables print -7...+12)",
    # --- health, accuracy, flags ---
    "health": "SV health, 0 = healthy; the bits depend on the system and message: GPS LNAV "
              "'bits 17-22 w 3 sf 1' (before 2.10 bit 17 only: 0 OK, 1 not OK, rinex210.txt "
              "section 6.7 l.586-597); GPS/QZSS CNAV L1/L2/L5 bits, CNAV-2 the L1C bit; Galileo "
              "E1B/E5a/E5b DVS and HS bits; GLONASS FDMA Bn (MSB of the 3-bit Bn from 3.04); "
              "GLONASS CDMA signal health 0/1; BDS D1/D2 SatH1, CNAV-1..3 the 2-bit health word; "
              "SBAS: from 2.11 bits 0-3 MT17 health, bit 4 MT17 health unavailable, bit 5 URA "
              "index 15 (rinex211.txt section 9.2 l.917-925); NavIC 0-3 (L5 and S), L1NV L1 SPS 0/1",
    "health_flags": "GLONASS FDMA health flags, 3 bits (3.05, 4.x): bit 2 l(3), bit 1 AC, bit 0 C "
                    "(almanac health, 1 = healthy): not 'health'",
    "status_flags": "GLONASS FDMA status flags, 9 bits (M, P4, P3, P2, P1, P) (3.05, 4.x)",
    "data_validity": "GLONASS CDMA data validity (0 = valid, 1 = invalid)",
    "ura": "User range accuracy (m): GPS/QZSS LNAV and BDS D1/D2 'SV accuracy (meters)', NavIC "
           "LNAV 'User Range Accuracy(m)', SBAS 'Accuracy code (URA, meters)' (32767 when the "
           "URA index is 15)",
    "sisa": "Galileo signal in space accuracy, SISA (m); -1.0 when no accuracy prediction is "
            "available (NAPA) or unknown",
    "URAI": "User range accuracy index (dimensionless): GLONASS FDMA 'raw accuracy index FT' "
            "(GLO-M/K only, 15.0 if unknown); NavIC L1NV URAI",
    "URAI_ED": "CNAV/CNAV-2 elevation-dependent user range accuracy index",
    "URAI_NED0": "CNAV/CNAV-2 non-elevation-dependent user range accuracy index NED0",
    "URAI_NED1": "CNAV/CNAV-2 non-elevation-dependent user range accuracy index NED1",
    "URAI_NED2": "CNAV/CNAV-2 non-elevation-dependent user range accuracy index NED2",
    "URAI_orb": "GLONASS CDMA orbit accuracy index URAI_orb (FE)",
    "URAI_clk": "GLONASS CDMA clock accuracy index URAI_clk (FT)",
    "SISAI_oe": "BDS CNAV-1..3 SISA index (along-track and cross-track), SISAI_oe",
    "SISAI_ocb": "BDS CNAV-1..3 SISA index (radial and clock bias), SISAI_ocb",
    "SISAI_oc1": "BDS CNAV-1..3 SISA index (clock drift), SISAI_oc1",
    "SISAI_oc2": "BDS CNAV-1..3 SISA index (clock drift rate), SISAI_oc2",
    "SISMAI": "BDS CNAV-1..3 signal in space monitoring accuracy index, SISMAI",
    "fit_interval": "GPS curve fit interval in hours, from IODC and the fit flag (rinex211.txt "
                    "section 6.6 l.693-706; rinex305.txt Table A6 p.69: 'BNK if Unknown'); "
                    "2.10-3.01: 'Zero if not known'. RINEX 2.10 and later (rinex210.txt l.215)",
    "fit_flag": "QZSS fit interval flag (0 = two hours, 1 = more than two hours; blank if not "
                "known), 3.03 and later: 'a time period for GPS and a flag for QZSS' "
                "(rinex303.txt p.14)",
    "fit_interval_or_flag": "RINEX 3.02 GPS and QZSS fit interval field: headed '(hours)' but "
                            "glossed with flag values, and 'Some implementations wrote the flag "
                            "and others wrote a time interval' (rinex303.txt p.14): hours or flag, "
                            "the record cannot say which",
    "codes_L2": "Codes on L2 channel (GPS; QZSS up to 4.01, 'fixed to 2' from 3.04)",
    "eph_status": "QZSS LNAV 'Reserved & Ephemerides Status flags' (bits 71-72 of subframe 1, "
                  "'previously known as Code on L2'), RINEX 4.02: not codes_L2",
    "L2P_flag": "L2 P data flag (GPS; QZSS from 3.03: 'set to 1 since QZSS does not track L2P')",
    "data_sources": "Galileo data sources bit mask (bit 0 I/NAV E1-B, bit 1 F/NAV E5a-I, bit 2 "
                    "I/NAV E5b-I, bits 8/9 clock for E5a,E1 / E5b,E1)",
    "flags": "GPS/QZSS CNAV and CNAV-2 integer flags (bit 0 integrity status, then L2C phasing / "
             "ephemeris status, alert), optional, RINEX 4.02 only",
    "integrity_flags": "BDS CNAV-1..3 integrity flags (DIF, SIF, AIF bits per signal)",
    "sat_type": "Satellite type: BDS CNAV-1..3 SatType (1 GEO, 2 IGSO, 3 MEO); GLONASS CDMA "
                "satellite type M",
    "source_flags": "GLONASS CDMA source flags RE, RT (bits 0-1 RT, bits 2-3 RE)",
    "RSF": "NavIC L1NV reference signal flag (selects which TGD/ISC fields are filled)",
    "attitude_flag": "GLONASS CDMA attitude flag P2 (0 nominal yaw steering, 1 rate-limited yaw "
                     "manoeuvre)",
    "sign_flag": "GLONASS CDMA yaw sign flag sn",
    "tau_1": "GLONASS CDMA Tau1 (s)",
    "tau_2": "GLONASS CDMA Tau2 (s)",
    "yaw": "GLONASS CDMA yaw angle psi_in (rad)",
    "yaw_rate": "GLONASS CDMA yaw angular rate omega_in (rad/s)",
    "yaw_accel": "GLONASS CDMA yaw angular acceleration d omega / dt (rad/s2)",
    "yaw_rate_max": "GLONASS CDMA maximum yaw angular rate omega_max (rad/s)",
    "dx_pc_L1": "GLONASS L1OC phase centre offset X, manufacturer frame (m)",
    "dy_pc_L1": "GLONASS L1OC phase centre offset Y, manufacturer frame (m)",
    "dz_pc_L1": "GLONASS L1OC phase centre offset Z, manufacturer frame (m)",
    "dx_pc_L3": "GLONASS L3OC phase centre offset X, manufacturer frame (m)",
    "dy_pc_L3": "GLONASS L3OC phase centre offset Y, manufacturer frame (m)",
    "dz_pc_L3": "GLONASS L3OC phase centre offset Z, manufacturer frame (m)",
    # --- group delays ---
    "TGD": "Group delay differential, TGD (s) (GPS/QZSS/NavIC LNAV; QZSS 'do not use': blank)",
    "TGD1": "BDS D1/D2 TGD1 B1/B3 (s)",
    "TGD2": "BDS D1/D2 TGD2 B2/B3 (s)",
    "BGD_E5a_E1": "Galileo BGD E5a/E1 (s)",
    "BGD_E5b_E1": "Galileo BGD E5b/E1 (s)",
    "delta_tau_n": "GLONASS FDMA L1/L2 group delay difference, Delta tau (s); .999999999999E+09 "
                   "if unknown (3.05, 4.x)",
    "ISC_L1CA": "Inter-signal correction L1 C/A (s)",
    "ISC_L2C": "Inter-signal correction L2C (s)",
    "ISC_L5I5": "Inter-signal correction L5 I5 (s)",
    "ISC_L5Q5": "Inter-signal correction L5 Q5 (s)",
    "ISC_L1Cd": "Inter-signal correction L1C data (s)",
    "ISC_L1Cp": "Inter-signal correction L1C pilot (s)",
    "ISC_B1Cd": "BDS inter-signal correction B1C data (s)",
    "ISC_B2ad": "BDS inter-signal correction B2a data (s)",
    "TGD_B1Cp": "BDS group delay B1C pilot (s)",
    "TGD_B2ap": "BDS group delay B2a pilot (s)",
    "TGD_B2bI": "BDS group delay B2b I (s)",
    "TGD_L2OCp": "GLONASS L1OC group delay TGD_L2OCp (s)",
    "ISC_L3OCp": "GLONASS L3OC inter-signal correction ISC_L3OCp (s)",
    "TGD_L1P_L5": "NavIC L1NV TGD L1P-L5, when RSF = 0 (s)",
    "TGD_S_L5": "NavIC L1NV TGD S-L5, when RSF = 1 (s)",
    "ISC_S_L1P": "NavIC L1NV ISC_S(L1P), when RSF = 0 (s)",
    "ISC_L1D_L1P": "NavIC L1NV ISC_L1D(L1P), when RSF = 0 (s)",
    "ISC_L1P_S": "NavIC L1NV ISC_L1P(S), when RSF = 1 (s)",
    "ISC_L1D_S": "NavIC L1NV ISC_L1D(S), when RSF = 1 (s)",
    # --- STO ---
    "A0": "STO time offset bias A0 (s)",
    "A1": "STO time offset drift A1 (s/s)",
    "A2": "STO time offset drift rate A2 (s/s2), zero if not available",
    # --- EOP ---
    "xp": "Pole X, Xp (arc-sec)",
    "xp_dot": "Pole X rate, dXp/dt (arc-sec/day)",
    "xp_ddot": "Pole X acceleration, d2Xp/dt2 (arc-sec/day2)",
    "yp": "Pole Y, Yp (arc-sec)",
    "yp_dot": "Pole Y rate, dYp/dt (arc-sec/day)",
    "yp_ddot": "Pole Y acceleration, d2Yp/dt2 (arc-sec/day2)",
    "dUT1": "Delta UT1 (s): UT1-UTC or, by constellation and ICD version, UT1-GPST (Table A34)",
    "dUT1_dot": "Delta UT1 rate (s/day)",
    "dUT1_ddot": "Delta UT1 acceleration (s/day2)",
    # --- ION ---
    "alpha0": "Klobuchar Alpha0 (s)",
    "alpha1": "Klobuchar Alpha1 (s/semi-circle)",
    "alpha2": "Klobuchar Alpha2 (s/semi-circle2)",
    "alpha3": "Klobuchar Alpha3 (s/semi-circle3)",
    "beta0": "Klobuchar Beta0 (s)",
    "beta1": "Klobuchar Beta1 (s/semi-circle)",
    "beta2": "Klobuchar Beta2 (s/semi-circle2)",
    "beta3": "Klobuchar Beta3 (s/semi-circle3)",
    "region_code": "Klobuchar region code, 4.00/4.01 only: 0 or blank wide area, 1 QZSS Japan "
                   "area (4.02 moved it to the WIDE/JAPN subtype)",
    "ai0": "NeQuick-G ai0 (sfu)",
    "ai1": "NeQuick-G ai1 (sfu/deg)",
    "ai2": "NeQuick-G ai2 (sfu/deg2)",
    "disturbance_flags": "NeQuick-G ionospheric disturbance flags, 5 bits (regions 1-5)",
    "IODK": "NavIC L1NV Klobuchar issue of data, IODK",
    "lon_min": "NavIC Klobuchar area longitude min (deg)",
    "lon_max": "NavIC Klobuchar area longitude max (deg)",
    "lat_min": "NavIC Klobuchar area latitude min (deg)",
    "lat_max": "NavIC Klobuchar area latitude max (deg)",
    "IODNQ": "NavIC L1NV NeQuick-N issue of data (printed 'IODN' in Table A39; not the SBAS IODN)",
    "c_A": "GLONASS CDMA ionosphere model coefficient c_A",
    "c_F107": "GLONASS CDMA ionosphere model coefficient c_F10.7",
    "c_Ap": "GLONASS CDMA ionosphere model coefficient c_Ap",
}
for _k in range(1, 10):
    VOCABULARY[f"bdgim_alpha{_k}"] = f"BDGIM alpha{_k} (TECu), not a Klobuchar coefficient"
for _r in (1, 2, 3):
    VOCABULARY[f"ai0_r{_r}"] = f"NavIC NeQuick-N region {_r} a0 (sfu)"
    VOCABULARY[f"ai1_r{_r}"] = f"NavIC NeQuick-N region {_r} a1 (sfu/deg)"
    VOCABULARY[f"ai2_r{_r}"] = f"NavIC NeQuick-N region {_r} a2 (sfu/deg2)"
    VOCABULARY[f"IDF_r{_r}"] = f"NavIC NeQuick-N region {_r} ionospheric disturbance flag"
    VOCABULARY[f"lon_min_r{_r}"] = f"NavIC NeQuick-N region {_r} longitude min (deg)"
    VOCABULARY[f"lon_max_r{_r}"] = f"NavIC NeQuick-N region {_r} longitude max (deg)"
    VOCABULARY[f"modip_min_r{_r}"] = f"NavIC NeQuick-N region {_r} MODIP min (deg)"
    VOCABULARY[f"modip_max_r{_r}"] = f"NavIC NeQuick-N region {_r} MODIP max (deg)"
del _k, _r

# ---------------------------------------------------------------------------
# notes: the spec ambiguities met, and what was chosen
# ---------------------------------------------------------------------------
NOTES = {
    "gps-2.00": "RINEX 2.00/2.01 GPS: no 2.00 text in specs/. rinex210.txt section 0.4 (l.215-216) "
                "lists 'Curve fit interval in GPS nav mess file' and 'Redefinition of SV health "
                "value' as 2.10 changes, so by the text orbit 7 field 2 is no field before 2.10. "
                "Real files labelled '2' (IGS brdc) write a fit interval there (4,218 of the "
                "corpus's 5,370 such records), and rinexcore.nav (spare_positions {29, 30}), "
                "rinexconv and the independent checker all carry it as a field; so it is named "
                "'fit_interval' here too, read as written (Q0b, docs/DECISIONS.md 2026-11-07, for "
                "the user to confirm). A reader that holds to the 2.00 text may report a value there "
                "as beyond the version. The health field is named 'health': before 2.10 it held bit "
                "17 only, 0 OK / 1 not OK, and section 6.7 (l.586-597) defines how a 2.10 reader "
                "takes both.",
    "gps-3.02-fit": "RINEX 3.02 GPS Table A6 (l.3400-3401 p.64) heads orbit 7 field 2 'Fit interval "
                    "(hours)' and glosses '0 = 4 hours, 1 = 6 hours'; QZSS Table A12 (l.3825 p.72) "
                    "'Fit interval (hours) ... Zero - one hour, 1 - more than 2 hours'. 3.03 says "
                    "implementations wrote either (rinex303.txt p.14, history p.9): "
                    "fit_interval_or_flag.",
    "bds-3.02-iod": "RINEX 3.02 BDS Table A13 (l.3887, l.3913 p.73) prints 'IODE Issue of Data, "
                    "Ephemeris' and 'IODC Issue of Data Clock' for the fields 3.03 and later call "
                    "AODE/AODC (rinex302.txt history p.7: 'changed AODC to IODC and AODE to IODE "
                    "(as indicated by BDS Authority and new ICD)'; rinex303.txt history p.10: "
                    "'clarify BeiDou Appendix A14 AODE and AODC definition'). D1/D2 broadcast no "
                    "other ephemeris/clock data age or issue, so they are the same fields: named "
                    "AODE/AODC in every version, never IODE/IODC (those, in BDS CNAV-1/2, are true "
                    "issues of data with IODE = 8 LSBs of IODC). Table A13 also prints '-Cis' for "
                    "orbit 3 field 4 (l.3898): read as the bullet and Cis.",
    "qzss-3.02": "RINEX 3.02 QZSS Table A12 prints the epoch as 'year (2 digits)' with I2 fields, "
                 "copied from RINEX 2; the epoch is not in vals and rinexcore.nav reads the RINEX 3 "
                 "epoch. Orbit 5 field 4 is 'spare' (l.3802 p.71); 3.03 made it the L2P flag "
                 "(rinex303.txt history p.9).",
    "navic-l1nv-o5": "RINEX 4.02 NavIC L1NV Table A31 (p.112) prints orbit 5's format as "
                     "'2X,E19.12, ..., A19, E19.12' and none for 'Delta n0 dot': read as the "
                     "4X,4-field line every other orbit line is (IDOT, Delta n0 dot, Spare, RSF). "
                     "L1NV prints no Toe: orbit 3 field 1 is IODEC.",
    "glo-cdma-ttm": "RINEX 4.02 GLONASS L1OC/L3OC Tables A16/A17 (p.90-91) give 't_tm : "
                    "Transmission time of message .' with no unit; section 6.11 (p.51) refers every "
                    "t_tm to the constellation's system time in seconds of week: named t_tm.",
    "sbas-epoch": "SBAS record epoch: 'Epoch of ephemerides (GPS) (Toe)' in 2.10/2.11, 'Toc - Time "
                  "of Clock (UTC)' in 3.00/3.01 (rinex300.txt Table A11 p.37), '(GPS)' from 3.02 "
                  "and 'the GPS time frame, i.e. not UTC' in 4.02 (section 5.4.7 p.42). The epoch "
                  "is not in vals; noted for readers of NavRecord.time.",
    "klobuchar-4.00": "RINEX 4.00/4.01 Klobuchar ION line 2 is 4X,2D19.12 / 4X,2E19.12 (Beta3, "
                      "Region code); 4.02 is 4X,E19.12 (Beta3) with the region in the WIDE/JAPN "
                      "subtype (rinex_4.02.txt Table A35 p.117; rinex_4.00.txt Table A32 p.104).",
    "rinex-2.12": "RINEX 2.12: no text in specs/; read as 2.11, as rinexcore.nav does.",
}

# ---------------------------------------------------------------------------
# the table
# ---------------------------------------------------------------------------
ANY = "*"


class _Entry:
    __slots__ = ("lo", "hi", "kind", "system", "msg", "sub", "lines", "cites", "notes")

    def __init__(self, lo, hi, kind, system, msg, lines, cites, notes=(), sub=None):
        self.lo, self.hi, self.kind, self.system, self.msg = lo, hi, kind, system, msg
        self.sub, self.lines, self.cites, self.notes = sub, lines, cites, notes


def _e23(lo, hi, system, lines, cites, notes=()):
    return _Entry(lo, hi, "EPH", system, None, lines, cites, notes)


def _e4(lo, hi, kind, system, msg, lines, cites, notes=(), sub=None):
    return _Entry(lo, hi, kind, system, msg, lines, cites, notes, sub)


_S = SPARE
# RINEX 2 and 3 records ('EPH', no message type). Cites: (file, reference, where).
# RINEX 2 defines GPS, GLONASS and GEO/SBAS navigation files only (rinex211.txt Tables A4, A11,
# A16). The Galileo, BeiDou, QZSS and NavIC records some RINEX 2 files carry (E/C/J/I satellites,
# rinexcore.nav V2_SYS) have no spec layout at all: _find() gives them the first RINEX 3 layout
# of their system (Galileo 3.00, BeiDou and QZSS 3.02, NavIC 3.03), marked non-standard. For QZSS
# that is the 3.02 layout (orbit 5 field 4 spare), as rinexcore.nav.spare_positions has it.
_V23 = (
    # ---- GPS ----
    _e23("2.00", "2.01", "G", (
        ("af0", "af1", "af2"),
        ("IODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "codes_L2", "week", "L2P_flag"),
        ("ura", "health", "TGD", "IODC"),
        ("t_tm", "fit_interval", _S, _S),
    ), (("rinex210.txt", "Table A4", "l.1084-1142"), ("rinex210.txt", "section 0.4", "l.215-216"),
        ("rinex210.txt", "section 6.6", "l.571-583"), ("rinex210.txt", "section 6.7", "l.586-597")),
        ("gps-2.00",)),
    _e23("2.10", "2.12", "G", (
        ("af0", "af1", "af2"),
        ("IODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "codes_L2", "week", "L2P_flag"),
        ("ura", "health", "TGD", "IODC"),
        ("t_tm", "fit_interval", _S, _S),
    ), (("rinex210.txt", "Table A4", "l.1084-1142"), ("rinex211.txt", "Table A4", "l.1355-1413")),
        ("rinex-2.12",)),
    _e23("3.00", "3.01", "G", (
        ("af0", "af1", "af2"),
        ("IODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "codes_L2", "week", "L2P_flag"),
        ("ura", "health", "TGD", "IODC"),
        ("t_tm", "fit_interval", _S, _S),
    ), (("rinex300.txt", "Table A5", "p.33-34"), ("rinex301.txt", "Table A5", "p.37-38"))),
    _e23("3.02", "3.02", "G", (
        ("af0", "af1", "af2"),
        ("IODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "codes_L2", "week", "L2P_flag"),
        ("ura", "health", "TGD", "IODC"),
        ("t_tm", "fit_interval_or_flag", _S, _S),
    ), (("rinex302.txt", "Table A6", "p.64-65"), ("rinex303.txt", "section 1", "p.14")),
        ("gps-3.02-fit",)),
    _e23("3.03", "3.05", "G", (
        ("af0", "af1", "af2"),
        ("IODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "codes_L2", "week", "L2P_flag"),
        ("ura", "health", "TGD", "IODC"),
        ("t_tm", "fit_interval", _S, _S),
    ), (("rinex303.txt", "Table A6", "p.72-73"), ("rinex303_update1.txt", "Table A6", "p.72-73"),
        ("rinex304.txt", "Table A6", "p.77-78"), ("rinex305.txt", "Table A6", "p.69-70"))),
    # ---- Galileo ----
    _e23("3.00", "3.05", "E", (
        ("af0", "af1", "af2"),
        ("IODnav", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "data_sources", "week", _S),
        ("sisa", "health", "BGD_E5a_E1", "BGD_E5b_E1"),
        ("t_tm", _S, _S, _S),
    ), (("rinex300.txt", "Table A7", "p.34-35"), ("rinex301.txt", "Table A7", "p.38-39"),
        ("rinex302.txt", "Table A8", "p.66-67"), ("rinex303.txt", "Table A8", "p.74-75"),
        ("rinex303_update1.txt", "Table A8", "p.74-75"), ("rinex304.txt", "Table A8", "p.79-80"),
        ("rinex305.txt", "Table A8", "p.71-72"))),
    # ---- GLONASS ----
    _e23("2.00", "2.00", "R", (
        ("neg_tau_n", "neg_gamma_n", "t_k_day"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "freq_num"),
        ("z", "z_dot", "z_ddot", "E_n"),
    ), (("rinex210.txt", "section 0.3", "l.171-180"), ("rinex210.txt", "Table A11", "l.1425-1460"))),
    _e23("2.01", "2.12", "R", (
        ("neg_tau_n", "gamma_n", "t_k_day"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "freq_num"),
        ("z", "z_dot", "z_ddot", "E_n"),
    ), (("rinex210.txt", "Table A11", "l.1425-1460"), ("rinex211.txt", "Table A11", "l.1704-1739"),
        ("rinex211.txt", "section 8.2", "l.848-853")), ("rinex-2.12",)),
    _e23("3.00", "3.04", "R", (
        ("neg_tau_n", "gamma_n", "t_k_week"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "freq_num"),
        ("z", "z_dot", "z_ddot", "E_n"),
    ), (("rinex300.txt", "Table A9", "p.36"), ("rinex301.txt", "Table A9", "p.40"),
        ("rinex302.txt", "Table A10", "p.69"), ("rinex303.txt", "Table A10", "p.78"),
        ("rinex303_update1.txt", "Table A10", "p.78"), ("rinex304.txt", "Table A10", "p.83"))),
    _e23("3.05", "3.05", "R", (
        ("neg_tau_n", "gamma_n", "t_k_week"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "freq_num"),
        ("z", "z_dot", "z_ddot", "E_n"),
        ("status_flags", "delta_tau_n", "URAI", "health_flags"),
    ), (("rinex305.txt", "Table A10", "p.74-75"),)),
    # ---- SBAS ----
    _e23("2.10", "2.10", "S", (
        ("af0", "af1", "t_tm_day"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "ura"),
        ("z", "z_dot", "z_ddot", _S),
    ), (("rinex210.txt", "Table A16", "l.1643-1672"),), ("sbas-epoch",)),
    _e23("2.11", "2.12", "S", (
        ("af0", "af1", "t_tm"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "ura"),
        ("z", "z_dot", "z_ddot", "IODN"),
    ), (("rinex211.txt", "Table A16", "l.1946-1978"), ("rinex211.txt", "section 9.2", "l.909-935")),
        ("sbas-epoch", "rinex-2.12")),
    _e23("3.00", "3.05", "S", (
        ("af0", "af1", "t_tm"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "ura"),
        ("z", "z_dot", "z_ddot", "IODN"),
    ), (("rinex300.txt", "Table A11", "p.37"), ("rinex301.txt", "Table A11", "p.41"),
        ("rinex302.txt", "Table A14", "p.75"), ("rinex303.txt", "Table A16", "p.84"),
        ("rinex303_update1.txt", "Table A16", "p.84"), ("rinex304.txt", "Table A16", "p.89"),
        ("rinex305.txt", "Table A16", "p.81")), ("sbas-epoch",)),
    # ---- QZSS ----
    _e23("3.02", "3.02", "J", (
        ("af0", "af1", "af2"),
        ("IODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "codes_L2", "week", _S),
        ("ura", "health", "TGD", "IODC"),
        ("t_tm", "fit_interval_or_flag", _S, _S),
    ), (("rinex302.txt", "Table A12", "p.71-72"), ("rinex303.txt", "section 1", "p.14")),
        ("qzss-3.02", "gps-3.02-fit")),
    _e23("3.03", "3.05", "J", (
        ("af0", "af1", "af2"),
        ("IODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "codes_L2", "week", "L2P_flag"),
        ("ura", "health", "TGD", "IODC"),
        ("t_tm", "fit_flag", _S, _S),
    ), (("rinex303.txt", "Table A12", "p.80-81"), ("rinex303_update1.txt", "Table A12", "p.80-81"),
        ("rinex304.txt", "Table A12", "p.85-86"), ("rinex305.txt", "Table A12", "p.77-78"))),
    # ---- BeiDou ----
    _e23("3.02", "3.05", "C", (
        ("af0", "af1", "af2"),
        ("AODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", _S, "bdt_week", _S),
        ("ura", "health", "TGD1", "TGD2"),
        ("t_tm", "AODC", _S, _S),
    ), (("rinex302.txt", "Table A13", "p.73-74"), ("rinex303.txt", "Table A14", "p.82-83"),
        ("rinex303_update1.txt", "Table A14", "p.82-83"), ("rinex304.txt", "Table A14", "p.87-88"),
        ("rinex305.txt", "Table A14", "p.79-80")), ("bds-3.02-iod",)),
    # ---- NavIC / IRNSS ----
    _e23("3.03", "3.05", "I", (
        ("af0", "af1", "af2"),
        ("IODEC", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", _S, "week", _S),
        ("ura", "health", "TGD", _S),
        ("t_tm", _S, _S, _S),
    ), (("rinex303.txt", "Table A18", "p.86-87"), ("rinex303_update1.txt", "Table A18", "p.86-87"),
        ("rinex304.txt", "Table A18", "p.91-92"), ("rinex305.txt", "Table A18", "p.83-84"))),
)


def _cnav(flags):
    """GPS/QZSS CNAV lines (rinex_4.02.txt Tables A10/A20; 4.00/4.01 the same, without flags)."""
    return (
        ("af0", "af1", "af2"),
        ("A_dot", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("t_op", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "delta_n_dot", "URAI_NED0", "URAI_NED1"),
        ("URAI_ED", "health", "TGD", "URAI_NED2"),
        ("ISC_L1CA", "ISC_L2C", "ISC_L5I5", "ISC_L5Q5"),
        ("t_tm", "wn_op", "flags") if flags else ("t_tm", "wn_op"),
    )


def _cnv2(flags):
    """GPS/QZSS CNAV-2 lines (rinex_4.02.txt Tables A11/A21; 4.00/4.01 the same, without flags)."""
    return _cnav(False)[:8] + (
        ("ISC_L1Cd", "ISC_L1Cp"),
        ("t_tm", "wn_op", "flags") if flags else ("t_tm", "wn_op"),
    )


def _lnav(o5_2, fit):
    """GPS/QZSS LNAV lines (rinex_4.02.txt Tables A9/A19)."""
    return (
        ("af0", "af1", "af2"),
        ("IODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", o5_2, "week", "L2P_flag"),
        ("ura", "health", "TGD", "IODC"),
        ("t_tm", fit),
    )


def _bds_cnv(o7):
    """BDS CNAV-1/CNAV-2 lines (rinex_4.02.txt Tables A24/A25), orbit 7 as given."""
    return (
        ("af0", "af1", "af2"),
        ("A_dot", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "delta_n_dot", "sat_type", "t_op"),
        ("SISAI_oe", "SISAI_ocb", "SISAI_oc1", "SISAI_oc2"),
        o7,
        ("SISMAI", "health", "integrity_flags", "IODC"),
        ("t_tm", _S, _S, "IODE"),
    )


def _glo_cdma(o3_4, pc):
    """GLONASS L1OC/L3OC lines (rinex_4.02.txt Tables A16/A17)."""
    return (
        ("neg_tau_n", "gamma_n", "beta"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "data_validity"),
        ("z", "z_dot", "z_ddot", o3_4),
        ("sat_type", "source_flags", "E_E", "E_T"),
        ("attitude_flag", "T_in", "tau_1", "tau_2"),
        ("yaw", "sign_flag", "yaw_rate", "yaw_accel"),
        ("yaw_rate_max",) + pc,
        ("URAI_orb", "URAI_clk", _S, "t_tm"),
    )


_KLOB = (("alpha0", "alpha1", "alpha2"), ("alpha3", "beta0", "beta1", "beta2"))


def _f4(table00, pages00, table01, pages01, table02=None, pages02=None):
    """Cites of a RINEX 4 type in 4.00, 4.01 (and 4.02 when given)."""
    out = (("rinex_4.00.txt", f"Table {table00}", pages00),
           ("rinex_4.01.txt", f"Table {table01}", pages01))
    if table02:
        out += (("rinex_4.02.txt", f"Table {table02}", pages02),)
    return out


def _f402(table, pages):
    return (("rinex_4.02.txt", f"Table {table}", pages),)


# RINEX 4 records. 4.00/4.01 tables numbered A9-A34, 4.02 A9-A40 (see the module docstring).
_V4 = (
    # ---- GPS ----
    _e4("4.00", "4.02", "EPH", "G", "LNAV", _lnav("codes_L2", "fit_interval"),
        _f4("A9", "p.72-73", "A9", "p.76-77", "A9", "p.78-79")),
    _e4("4.00", "4.01", "EPH", "G", "CNAV", _cnav(False), _f4("A10", "p.74-75", "A10", "p.78-79")),
    _e4("4.02", "4.02", "EPH", "G", "CNAV", _cnav(True), _f402("A10", "p.80-81")),
    _e4("4.00", "4.01", "EPH", "G", "CNV2", _cnv2(False), _f4("A11", "p.76-77", "A11", "p.80-81")),
    _e4("4.02", "4.02", "EPH", "G", "CNV2", _cnv2(True), _f402("A11", "p.82-83")),
    # ---- Galileo ----
    *(_e4("4.00", "4.02", "EPH", "E", msg, (
        ("af0", "af1", "af2"),
        ("IODnav", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "data_sources", "week"),
        ("sisa", "health", "BGD_E5a_E1", "BGD_E5b_E1"),
        ("t_tm",),
    ), _f4("A13", "p.78-79", "A13", "p.82-83", "A13", "p.84-85")) for msg in ("INAV", "FNAV")),
    # ---- GLONASS ----
    _e4("4.00", "4.02", "EPH", "R", "FDMA", (
        ("neg_tau_n", "gamma_n", "t_k_week"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "freq_num"),
        ("z", "z_dot", "z_ddot", "E_n"),
        ("status_flags", "delta_tau_n", "URAI", "health_flags"),
    ), _f4("A15", "p.81-82", "A15", "p.85-86", "A15", "p.87-88")),
    _e4("4.02", "4.02", "EPH", "R", "L1OC",
        _glo_cdma("TGD_L2OCp", ("dx_pc_L1", "dy_pc_L1", "dz_pc_L1")),
        _f402("A16", "p.89-90"), ("glo-cdma-ttm",)),
    _e4("4.02", "4.02", "EPH", "R", "L3OC",
        _glo_cdma("ISC_L3OCp", ("dx_pc_L3", "dy_pc_L3", "dz_pc_L3")),
        _f402("A17", "p.90-91"), ("glo-cdma-ttm",)),
    # ---- QZSS ----
    _e4("4.00", "4.01", "EPH", "J", "LNAV", _lnav("codes_L2", "fit_flag"),
        _f4("A17", "p.83-84", "A17", "p.87-88")),
    _e4("4.02", "4.02", "EPH", "J", "LNAV", _lnav("eph_status", "fit_flag"), _f402("A19", "p.93-94")),
    _e4("4.00", "4.01", "EPH", "J", "CNAV", _cnav(False), _f4("A18", "p.85-86", "A18", "p.89-90")),
    _e4("4.02", "4.02", "EPH", "J", "CNAV", _cnav(True), _f402("A20", "p.95-96")),
    _e4("4.00", "4.01", "EPH", "J", "CNV2", _cnv2(False), _f4("A19", "p.87-88", "A19", "p.91-92")),
    _e4("4.02", "4.02", "EPH", "J", "CNV2", _cnv2(True), _f402("A21", "p.97-98")),
    # ---- BeiDou ----
    *(_e4("4.00", "4.02", "EPH", "C", msg, (
        ("af0", "af1", "af2"),
        ("AODE", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", _S, "bdt_week", _S),
        ("ura", "health", "TGD1", "TGD2"),
        ("t_tm", "AODC"),
    ), _f4("A21", "p.89-90", "A21", "p.93-94", "A23", "p.99-100")) for msg in ("D1", "D2")),
    _e4("4.00", "4.02", "EPH", "C", "CNV1", _bds_cnv(("ISC_B1Cd", _S, "TGD_B1Cp", "TGD_B2ap")),
        _f4("A22", "p.91-92", "A22", "p.95-96", "A24", "p.101-102")),
    _e4("4.00", "4.02", "EPH", "C", "CNV2", _bds_cnv((_S, "ISC_B2ad", "TGD_B1Cp", "TGD_B2ap")),
        _f4("A23", "p.93-94", "A23", "p.97-98", "A25", "p.103-104")),
    _e4("4.00", "4.02", "EPH", "C", "CNV3", (
        ("af0", "af1", "af2"),
        ("A_dot", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "delta_n_dot", "sat_type", "t_op"),
        ("SISAI_oe", "SISAI_ocb", "SISAI_oc1", "SISAI_oc2"),
        ("SISMAI", "health", "integrity_flags", "TGD_B2bI"),
        ("t_tm",),
    ), _f4("A24", "p.95-96", "A24", "p.99-100", "A26", "p.105-106")),
    # ---- SBAS ----
    _e4("4.00", "4.02", "EPH", "S", "SBAS", (
        ("af0", "af1", "t_tm"),
        ("x", "x_dot", "x_ddot", "health"),
        ("y", "y_dot", "y_ddot", "ura"),
        ("z", "z_dot", "z_ddot", "IODN"),
    ), _f4("A26", "p.98", "A26", "p.102", "A28", "p.108"), ("sbas-epoch",)),
    # ---- NavIC ----
    _e4("4.00", "4.02", "EPH", "I", "LNAV", (
        ("af0", "af1", "af2"),
        ("IODEC", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("toe", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", _S, "week", _S),
        ("ura", "health", "TGD", _S),
        ("t_tm",),
    ), _f4("A28", "p.100-101", "A28", "p.104-105", "A30", "p.110-111")),
    _e4("4.02", "4.02", "EPH", "I", "L1NV", (
        ("af0", "af1", "af2"),
        ("A_dot", "Crs", "delta_n", "M0"),
        ("Cuc", "e", "Cus", "sqrtA"),
        ("IODEC", "Cic", "OMEGA0", "Cis"),
        ("i0", "Crc", "omega", "OMEGA_DOT"),
        ("IDOT", "delta_n_dot", _S, "RSF"),
        ("URAI", "health", "TGD_L1P_L5", "TGD_S_L5"),
        ("ISC_S_L1P", "ISC_L1D_L1P", "ISC_L1P_S", "ISC_L1D_S"),
        ("t_tm",),
    ), _f402("A31", "p.112-113"), ("navic-l1nv-o5",)),
    # ---- STO, EOP (any system and message type) ----
    _e4("4.00", "4.02", "STO", ANY, ANY, ((), ("t_tm", "A0", "A1", "A2")),
        _f4("A30", "p.102", "A30", "p.106", "A33", "p.115-116")),
    _e4("4.00", "4.02", "EOP", ANY, ANY, (
        ("xp", "xp_dot", "xp_ddot"),
        (_S, "yp", "yp_dot", "yp_ddot"),
        ("t_tm", "dUT1", "dUT1_dot", "dUT1_ddot"),
    ), _f4("A31", "p.103", "A31", "p.107", "A34", "p.116-117")),
    # ---- ION ----
    *(_e4("4.00", "4.01", "ION", sys_, msg, _KLOB + (("beta3", "region_code"),),
          _f4("A32", "p.104", "A32", "p.108"), ("klobuchar-4.00",))
      for sys_, msg in (("G", "LNAV"), ("G", "CNVX"), ("J", "LNAV"), ("J", "CNVX"), ("C", "D1D2"),
                        ("I", "LNAV"))),
    *(_e4("4.02", "4.02", "ION", sys_, msg, _KLOB + (("beta3",),), _f402("A35", "p.117"),
          ("klobuchar-4.00",))
      for sys_, msg in (("G", "LNAV"), ("G", "CNVX"), ("J", "LNAV"), ("J", "CNVX"), ("C", "D1D2"),
                        ("I", "LNAV"))),
    _e4("4.00", "4.02", "ION", "E", "IFNV", (("ai0", "ai1", "ai2"), ("disturbance_flags",)),
        _f4("A33", "p.105", "A33", "p.109", "A36", "p.118")),
    _e4("4.00", "4.02", "ION", "C", "CNVX", (
        ("bdgim_alpha1", "bdgim_alpha2", "bdgim_alpha3"),
        ("bdgim_alpha4", "bdgim_alpha5", "bdgim_alpha6", "bdgim_alpha7"),
        ("bdgim_alpha8", "bdgim_alpha9"),
    ), _f4("A34", "p.106", "A34", "p.110", "A37", "p.119")),
    _e4("4.02", "4.02", "ION", "I", "L1NV", (
        ("IODK",),
        ("alpha0", "alpha1", "alpha2", "alpha3"),
        ("beta0", "beta1", "beta2", "beta3"),
        ("lon_min", "lon_max", "lat_min", "lat_max"),
    ), _f402("A38", "p.120"), sub="KLOB"),
    _e4("4.02", "4.02", "ION", "I", "L1NV", (("IODNQ",),) + tuple(
        line for r in (1, 2, 3) for line in (
            (f"ai0_r{r}", f"ai1_r{r}", f"ai2_r{r}", f"IDF_r{r}"),
            (f"lon_min_r{r}", f"lon_max_r{r}", f"modip_min_r{r}", f"modip_max_r{r}"))),
        _f402("A39", "p.121"), sub="NEQN"),
    _e4("4.02", "4.02", "ION", "R", "LXOC", (("c_A", "c_F107", "c_Ap"),), _f402("A40", "p.122")),
)

# The versions rinexcore reads (rinexconv.engine.READ_VERSIONS), in order.
VERSIONS = ("2.00", "2.01", "2.10", "2.11", "2.12", "3.00", "3.01", "3.02", "3.03", "3.04", "3.05",
            "4.00", "4.01", "4.02")
_VERSION = re.compile(r"^\d\.\d\d$")


class Layout(tuple):
    """(lines, cite) of a record type: the line tuples of names and the citation text.

    Also .standard (False: the version's text has no table for this type, and the layout is
    that of the first version that has one) and .notes (keys of NOTES that apply)."""

    def __new__(cls, lines, cite, standard=True, notes=()):
        self = super().__new__(cls, (lines, cite))
        self.standard = standard
        self.notes = notes
        return self

    @property
    def lines(self):
        return self[0]

    @property
    def cite(self):
        return self[1]


def _check_version(version):
    if not isinstance(version, str) or not _VERSION.match(version):
        raise ValueError(f"version {version!r}: expected 'X.YY' "
                         "(as rinexcore.rinexfile.normalise_version gives it)")
    return version


def _find(version, kind, system, msg, sub):
    """(entry, standard) for a record type, or (None, None).

    The entry whose range holds the version; failing that, the earliest entry of the same type
    from a later version of the same major family (RINEX 2/3 or RINEX 4): the layout of a record
    type in a version that predates its definition, standard False."""
    v = _check_version(version)
    if v < "4":
        if kind != "EPH":
            return None, None
        cands = [e for e in _V23 if e.system == system]
    else:
        cands = [e for e in _V4 if e.kind == kind and e.system in (system, ANY)
                 and msg is not None and e.msg in (msg, ANY) and (e.sub is None or e.sub == sub)]
    for e in cands:
        if e.lo <= v <= e.hi:
            return e, True
    later = [e for e in cands if e.lo > v]
    if later:
        return min(later, key=lambda e: e.lo), False
    return None, None


_FILE_VERSION = re.compile(r"^rinex_?(\d)\.?(\d)(\d)")


def file_version(name):
    """'rinex305.txt' -> '3.05', 'rinex303_update1.txt' -> '3.03', 'rinex_4.02.txt' -> '4.02'."""
    m = _FILE_VERSION.match(name)
    return f"{m[1]}.{m[2]}{m[3]}"


def _cite_text(e, standard, version):
    """The entry's cites for `version`: those of its own text plus cross-references to texts
    outside the entry's range (all of them when the version has no text in specs/, e.g. 2.12)."""
    v = version if standard else e.lo
    own = [c for c in e.cites if file_version(c[0]) == v]
    cites = own + [c for c in e.cites if not e.lo <= file_version(c[0]) <= e.hi] if own else e.cites
    text = "; ".join(f"{f} {ref} {where}" for f, ref, where in cites)
    if not standard:
        text = (f"non-standard: RINEX {version} has no table for this record type; layout of "
                f"RINEX {e.lo}: {text}")
    return text


def layout(version, kind, system, msg=None, sub=None):
    """Layout (lines, cite) of a record type, or None when untabled.

    version  'X.YY' as rinexcore.rinexfile normalises it (compared as text, as rinexcore.nav does)
    kind     'EPH', 'STO', 'EOP' or 'ION' (RINEX 2/3 records are all EPH)
    system   satellite system letter (NavRecord.sat[0])
    msg      RINEX 4 message type (NavRecord.msg); ignored for RINEX 2/3, which have none
    sub      RINEX 4 subtype (NavRecord.sub); it selects the layout only for NavIC L1NV ION
             (KLOB / NEQN, rinex_4.02.txt Table 25 p.40)
    """
    e, standard = _find(version, kind, system, msg, sub)
    if e is None:
        return None
    return Layout(e.lines, _cite_text(e, standard, version), standard, e.notes)


def standard(version, kind, system, msg=None, sub=None):
    """True when the version's text tables this record type, False when the layout is borrowed
    from the first version that does (non-standard record), None when untabled."""
    return _find(version, kind, system, msg, sub)[1]


def names(version, kind, system, msg=None, sub=None):
    """Names by NavRecord.vals position (line 0: 3 slots, every further line 4), SPARE for spare
    fields and for slots the line does not define; None when untabled."""
    lay = layout(version, kind, system, msg, sub)
    if lay is None:
        return None
    out = []
    for k, line in enumerate(lay.lines):
        width = 3 if k == 0 else 4
        out.extend(line)
        out.extend([SPARE] * (width - len(line)))
    return tuple(out)


def _check_name(name):
    if name == SPARE or name not in VOCABULARY:
        raise ValueError(f"{name!r} is not a field name of rinexcore.spec.navfields.VOCABULARY")


def index(version, kind, system, msg, name, sub=None):
    """The NavRecord.vals position of `name` in a record type, or None when the type is untabled
    or has no such field. A name outside VOCABULARY raises ValueError."""
    _check_name(name)
    nm = names(version, kind, system, msg, sub)
    if nm is None or name not in nm:
        return None
    return nm.index(name)


def value(record, version, name):
    """The raw token of field `name` of a rinexcore.nav.NavRecord read from a file of
    `version`, or None when the record type is untabled, has no such field, the record is
    shorter, or the field is blank. A name outside VOCABULARY raises ValueError."""
    pos = index(version, record.kind, record.sat[0], record.msg, name, record.sub)
    if pos is None or pos >= len(record.vals):
        return None
    tok = record.vals[pos]
    if not tok or not tok.strip():
        return None
    return tok


def entries():
    """Every tabled record type: (lo, hi, kind, system, msg, sub, lines, cites, notes) tuples, for
    tests and documentation (system and msg ANY ('*') for STO and EOP)."""
    return tuple((e.lo, e.hi, e.kind, e.system, e.msg, e.sub, e.lines, e.cites, e.notes)
                 for e in _V23 + _V4)
