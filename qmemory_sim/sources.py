"""Pair source and laser.

Built so far (for S-3): a CW SPDC pair source: pair rate, the indistinguishability of the
two photons of one pair, and their coherence length. Both photons come from one pair, so
heralded-source purity does not enter. Pulsed sources, heralding and double-pair
statistics are not built yet. Holds no chip numbers.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["PairSource"]


@dataclass(frozen=True)
class PairSource:
    """CW SPDC pairs, one photon of each pair into each of two inputs."""

    pair_rate_hz: float          # pairs per second at the chip input fibres
    indist: float                # I0: signal–idler indistinguishability at zero delay
    coherence_length_m: float    # L_c, sets the HOM dip width

    def singles_hz(self, eta: float) -> float:
        """Photons per second reaching one detector, if each photon reaches it with probability ``eta``."""
        return self.pair_rate_hz * eta
