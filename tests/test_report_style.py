"""The figure style the studies import."""

from __future__ import annotations

import re

import matplotlib

from theme.report_style import RC_PARAMS, SERIES, STATUS_COLOURS, STATUS_TEXT

HEX = re.compile(r"#[0-9a-f]{6}")


def test_status_colours_cover_the_same_labels():
    assert set(STATUS_COLOURS) == set(STATUS_TEXT) == {"measured", "target", "calculated", "literature"}
    assert all(HEX.fullmatch(c) for c in [*STATUS_COLOURS.values(), *STATUS_TEXT.values(), *SERIES])


def test_matplotlib_accepts_the_style():
    with matplotlib.rc_context(RC_PARAMS):
        assert matplotlib.rcParams["axes.prop_cycle"].by_key()["color"] == SERIES
        assert matplotlib.rcParams["svg.fonttype"] == "none"
