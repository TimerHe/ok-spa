"""Shared timings for one confirmed click sent through ok-script's public input API.

ok's default click settles only 20 ms over the target and holds the button for
20 ms.  The game UI is polled by its own render loop, so on a heavy page (the
Stage Plan card strip, the training category tabs) such a short press can fall
between two frames and be lost.  Hover, hold and post-click waits are all kept
comfortably above one slow frame.

This is a leaf module (no ``src`` imports) so the training click guard can share
the reward runner's numbers without importing the whole reward runner.
"""

CLICK_HOVER_SECONDS = 0.08
CLICK_HOLD_SECONDS = 0.10
CLICK_AFTER_SLEEP = 0.35

__all__ = ['CLICK_AFTER_SLEEP', 'CLICK_HOLD_SECONDS', 'CLICK_HOVER_SECONDS']
