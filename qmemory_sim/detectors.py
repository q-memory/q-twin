"""Click detectors, photodiode and ADC.

Built so far (used by S-3): a click detector with efficiency and dark counts, and the
accidental-coincidence rate for two detectors in a coincidence window. Jitter enters
through the window; dead time, photon-number resolution and the photodiode and ADC
chain are not built yet. Holds no chip numbers: every value comes from the pack.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["ClickDetector", "accidental_rate"]


@dataclass(frozen=True)
class ClickDetector:
    name: str
    efficiency: float            # 0–1
    dark_hz: float               # dark counts per second
    window_s: float              # coincidence window, set by jitter

    def singles_hz(self, photons_hz: float) -> float:
        return photons_hz * self.efficiency + self.dark_hz


def accidental_rate(s1_hz: float, s2_hz: float, window_s: float) -> float:
    """Uncorrelated coincidences: A = S₁ · S₂ · τ_w (CW, window much shorter than 1 / S)."""
    return s1_hz * s2_hz * window_s
