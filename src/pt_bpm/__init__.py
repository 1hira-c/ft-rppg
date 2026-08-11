"""Experimental rPPG pulse-rate estimation from face-tracking video.

The ``pt_bpm`` import name is retained for compatibility with the original
PaperTracker-specific prototype. The public project name is ft-rPPG.
"""

from .signal import PulseEstimate, estimate_pulse

__all__ = ["PulseEstimate", "estimate_pulse"]
__version__ = "0.1.0"
