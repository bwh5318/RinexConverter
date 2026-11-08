"""Companion inputs (PLAN §1 clause 8, source 2): GLONASS frequency channels.

A channel number is a physical value, so it is never invented: it comes from a navigation
file, from the GLONASS SLOT / FRQ # header of a RINEX >= 3.02 observation file, or from a
plain table with lines 'R01 1'. The lookup lives in rinexcore/glonass.py since milestone Q0b,
so rinexqc can use it without importing rinexconv (PLAN §3.9); this module keeps rinexconv's
names for it.
"""

from rinexcore.glonass import FCN_INDEX, glonass_channels  # noqa: F401
