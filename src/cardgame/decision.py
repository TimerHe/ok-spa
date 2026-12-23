"""Pure Silver v1.0.21 policy routing.

This module owns the choice between the upstream classic strategy and its
explicit E_s experiments. It performs no OCR, input, or I/O: callers in the
existing pilot/shop adapters supply already-read cards and state.
"""
from collections import Counter
import re

from . import es_play, planner, strategy


CLASSIC = "classic"
ES = "es"
ES_SHOP_ROUND = re.compile(r"(?:[1-9]|1[0-3])/14")


def shop_mode(enhanced, cur_round):
    """Upstream ``pilot.shop``: E_s replaces the shop only on rounds 1..13/14."""
    return ES if enhanced and ES_SHOP_ROUND.fullmatch(str(cur_round or "")) else CLASSIC


def choose_play(cards, st, need, *, enhanced=False):
    """Single live-play entry; classic is the upstream default, not E_s."""
    if enhanced:
        return es_play.choose(cards, st, need)
    return strategy.plan(cards, st, need)


def enhanced_reference(cards, st, need):
    """The enhanced planner used *inside* explicit E_s, never as the default."""
    return planner.plan(cards, dict(st, enhanced=True), need, Counter())
