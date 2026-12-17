"""Thin dual/triple-backend HTTP adapter for the AgileX PiPER 6-DoF robotic arm.

Supports ``mock``, ``piper_sdk``, and ``robonix`` backends behind RoboGuide's
deployment-side Node Service workflows with zero changes to RoboGuide Core.
"""

from __future__ import annotations

__all__ = ["__version__"]
__version__ = "0.1.0"
