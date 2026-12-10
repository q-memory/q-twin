"""The click detector and the accidental-coincidence rate, on made-up numbers."""

from __future__ import annotations

import pytest

from qmemory_sim.detectors import ClickDetector, accidental_rate


def test_singles_are_detected_photons_plus_dark_counts():
    det = ClickDetector("d1", efficiency=0.5, dark_hz=100.0, window_s=1e-9)
    assert det.singles_hz(1e4) == pytest.approx(5_100.0)


def test_accidental_rate_is_product_of_singles_and_window():
    assert accidental_rate(1e5, 2e5, 1e-9) == pytest.approx(20.0)
