"""Tests for the frame-in/frame-out card hand recogniser."""

import ast
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from src.cardgame import recog


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TPL = (ROOT / "assets" / "cardgame" / "templates").resolve()

# Saturated BGR colours whose OpenCV HSV hue lands inside the suit() vote ranges.
SUIT_HUES = {"M": 20, "R": 0, "F": 60, "S": 110}
SUIT_BGR = {}
for _suit, _hue in SUIT_HUES.items():
    _pixel = np.uint8([[[_hue, 255, 255]]])
    SUIT_BGR[_suit] = tuple(int(v) for v in cv2.cvtColor(_pixel, cv2.COLOR_HSV2BGR)[0, 0])


def make_frame(cards):
    """Build a synthetic BGR 1920x1080 frame from ``(left, top, rank, suit)`` specs.

    The white card body makes cards()/card_top() see a real card rectangle. The
    rank glyph region is painted with the inverse of the thresholded template,
    so glyph() recovers that exact template. The suit is a small saturated blob
    inside the suit sampling region (small enough not to hide the card body).
    """
    frame = np.zeros((1080, 1920, 3), np.uint8)
    tpls = recog.templates()
    for left, top, rank, suit in cards:
        frame[top:1080, left:left + recog.CW] = 255
        tpl = tpls[rank][0]
        frame[top + 6:top + 46, left + 6:left + 42] = (255 - tpl)[..., None]
        if suit in SUIT_BGR:
            frame[top + 70:top + 86, left + 40:left + 56] = SUIT_BGR[suit]
    return frame


def make_tray_frame(n, raised=(), ranks=None):
    """Build a partially overlapping hand using the real glyph templates.

    Unlike :func:`make_frame`, a card body only spans its visible top section
    so the next overlapping card does not hide the previous rank glyph.
    """
    frame = np.zeros((1080, 1920, 3), np.uint8)
    templates = recog.templates()
    ranks = ranks or "KQJT986543"[:n]
    pitch = min(110, 792 / (n - 1))
    for i, rank in enumerate(ranks):
        x, y = 518 + round(i * pitch), 809 - (60 if i in raised else 0)
        frame[y:y + 170, x:x + 110] = 245
        glyph = templates[rank][0]
        frame[y + 6:y + 46, x + 6:x + 42][glyph > 127] = 0
        frame[y + 60:y + 95, x + 35:x + 65] = SUIT_BGR["R"]
    return frame


def make_raised_tray_frame(ranks="KQJT9865", raised_index=5):
    """Build a tray whose raised card keeps its rank at the flat baseline.

    Real frames show the white torn top edge about 19 px above the other cards
    while the printed corner stays at the flat row and slightly outside its
    detected left edge.  This is deliberately unlike ``make_tray_frame``, which
    moves the whole card and glyph together.
    """
    frame = np.zeros((1080, 1920, 3), np.uint8)
    templates = recog.templates()
    pitch = 110
    for i, rank in enumerate(ranks):
        x = 518 + i * pitch
        raised = i == raised_index
        y = 790 if raised else 809
        frame[y:y + 170, x:x + (126 if raised else 110)] = 245
        if not raised:
            template = templates[rank][0]
            frame[y + 6:y + 46, x + 6:x + 42][template > 127] = 0
        frame[y + 60:y + 95, x + 35:x + 65] = SUIT_BGR["R"]
        if raised:
            template = templates[rank][0]
            frame[815:855, x + 1:x + 37][template > 127] = 0
    return frame


class RecogTemplateTests(unittest.TestCase):
    def test_template_dir_is_resolved_under_repo_assets(self):
        self.assertEqual(Path(recog.TPL).resolve(), EXPECTED_TPL)
        self.assertEqual(recog.RANKS, "A23456789TJQK")
        self.assertEqual(recog.CW, 110)
        self.assertEqual(recog.GLYPH, (40, 36))
        self.assertEqual(recog.GLYPH_FRAME, (1080, 1920))

    def test_shipped_templates_cover_every_rank(self):
        tpls = recog.templates()
        self.assertEqual(set(tpls), set(recog.RANKS))
        loaded = [t for group in tpls.values() for t in group]
        self.assertEqual(len(loaded), 19)
        self.assertEqual(len(list(Path(recog.TPL).glob("*.png"))), 19)
        self.assertEqual(
            {r: len(group) for r, group in tpls.items()},
            {"A": 2, "2": 1, "3": 2, "4": 1, "5": 1, "6": 1, "7": 1, "8": 1,
             "9": 1, "T": 2, "J": 2, "Q": 2, "K": 2},
        )
        for t in loaded:
            self.assertEqual(t.shape, recog.GLYPH)
            self.assertEqual(t.dtype, np.uint8)
            self.assertLess(int(t.min()), int(t.max()))

    def test_missing_or_unusable_rank5_template_stops(self):
        cases = {
            "missing": None,
            "zero-byte": b"",
            "all-black": np.zeros(recog.GLYPH, np.uint8),
            "all-white": np.full(recog.GLYPH, 255, np.uint8),
            "wrong-size": np.zeros((20, 36), np.uint8),
        }
        for label, replacement in cases.items():
            with self.subTest(case=label):
                tpl_dir = self._copy_templates_replacing_5(replacement)
                with mock.patch.object(recog, "TPL", tpl_dir):
                    with self.assertRaises(SystemExit) as caught:
                        recog.templates()
                message = str(caught.exception)
                self.assertTrue(message.startswith("模板缺失"))
                self.assertIn("5", message.split("（")[0])
                self.assertNotIn("A", message.split("（")[0])

    def _copy_templates_replacing_5(self, replacement):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for src in Path(recog.TPL).glob("*.png"):
            dst = os.path.join(tmp.name, src.name)
            if src.name.startswith("5_"):
                if replacement is None:
                    continue
                if isinstance(replacement, bytes):
                    Path(dst).write_bytes(replacement)
                    continue
                ok, buf = cv2.imencode(".png", replacement)
                self.assertTrue(ok)
                buf.tofile(dst)
            else:
                np.fromfile(str(src), np.uint8).tofile(dst)
        return tmp.name

    def test_missing_template_directory_is_reported_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "absent")
            with mock.patch.object(recog, "TPL", missing):
                with self.assertRaises(SystemExit) as caught:
                    recog.templates()
                self.assertFalse(os.path.exists(missing))
            message = str(caught.exception)
            self.assertTrue(message.startswith("模板缺失"))
            for rank in recog.RANKS:
                self.assertIn(rank, message.split("（")[0])


class RecogPrimitiveTests(unittest.TestCase):
    def setUp(self):
        recog.LAST_N[0] = None

    def test_glyph_recovered_from_synthetic_card(self):
        tpls = recog.templates()
        frame = make_frame([(500, 800, "Q", "M")])
        np.testing.assert_array_equal(recog.glyph(frame, 500, 800), tpls["Q"][0])

    def test_glyph_fully_off_frame_returns_misshaped_array(self):
        g = recog.glyph(np.zeros((1080, 1920, 3), np.uint8), 500, 1075)
        self.assertNotEqual(g.shape, recog.GLYPH)
        self.assertEqual(g.dtype, np.uint8)

    def test_glyph_cut_at_right_edge_returns_misshaped_array(self):
        g = recog.glyph(np.zeros((1080, 1920, 3), np.uint8), 1900, 800)
        self.assertNotEqual(g.shape, recog.GLYPH)

    def test_rank_without_templates_is_unknown(self):
        self.assertEqual(recog.rank(np.zeros(recog.GLYPH, np.uint8), {}), ("?", 0.0))

    def test_suit_and_cards_on_blank_frame(self):
        blank = np.zeros((1080, 1920, 3), np.uint8)
        self.assertEqual(recog.suit(blank, 500, 800), ("?", 0))
        self.assertEqual(recog.cards(blank), [])
        self.assertEqual(recog.card_top(blank.min(2), 500), 808)

    def test_suit_hues_map_to_upstream_letters(self):
        for suit, expected in (("M", "M"), ("R", "R"), ("F", "F"), ("S", "S")):
            with self.subTest(suit=suit):
                frame = make_frame([(500, 800, "A", suit)])
                self.assertEqual(recog.suit(frame, 500, 800), (expected, 1.0))

    def test_low_saturation_green_feather_is_recognised(self):
        # 国服牌面的绿色羽毛饱和度约为 70；旧版严格 S>90 会把它整个滤掉。
        low_green = cv2.cvtColor(
            np.uint8([[[60, 70, 200]]]), cv2.COLOR_HSV2BGR
        )[0, 0]
        frame = make_frame([(500, 800, "A", "?")])
        frame[860:920, 520:585] = low_green
        self.assertEqual(recog.suit(frame, 500, 800), ("F", 1.0))
        hand = recog.read_hand(frame)
        self.assertEqual(len(hand), 1)
        self.assertEqual(hand[0]["card"], "AF")
        self.assertGreaterEqual(hand[0]["suit_conf"], 0.6)

    def test_suit_uncoloured_card_is_unknown(self):
        frame = make_frame([(500, 800, "A", "?")])
        self.assertEqual(recog.suit(frame, 500, 800), ("?", 0))

    def test_load_reads_caller_supplied_path_as_bgr(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "桌面"
            folder.mkdir()
            image = np.zeros((7, 9, 3), np.uint8)
            image[..., 0] = np.arange(9, dtype=np.uint8)       # blue
            image[..., 1] = 40
            image[..., 2] = 200                                # red
            ok, buf = cv2.imencode(".png", image)
            self.assertTrue(ok)
            path = folder / "frame.png"
            buf.tofile(str(path))
            loaded = recog.load(str(path))
            self.assertEqual(loaded.shape, image.shape)
            np.testing.assert_array_equal(loaded, image)      # channel order preserved, no RGB swap
            path.write_bytes(b"")
            self.assertIsNone(recog.load(str(path)))


class RecogDetectionTests(unittest.TestCase):
    def setUp(self):
        recog.LAST_N[0] = None

    def test_every_rank_and_suit_on_single_card_frames(self):
        for rank in recog.RANKS:
            for suit in "MRSF":
                with self.subTest(card=rank + suit):
                    hand = recog.read_hand(make_frame([(500, 800, rank, suit)]))
                    self.assertEqual(len(hand), 1)
                    card = hand[0]
                    self.assertEqual(set(card), {"card", "rank_conf", "suit_conf", "x", "y", "selected"})
                    self.assertEqual(card["card"], rank + suit)
                    self.assertGreaterEqual(card["rank_conf"], 0.99)
                    self.assertGreaterEqual(card["suit_conf"], 0.99)
                    self.assertEqual((card["x"], card["y"]), (555, 890))
                    self.assertFalse(card["selected"])
                    self.assertEqual(recog.LAST_N[0], 1)

    def test_unraised_hand_is_ordered_left_to_right(self):
        frame = make_frame([(400, 800, "A", "M"), (510, 800, "T", "S"), (620, 800, "K", "R")])
        hand = recog.read_hand(frame)
        self.assertEqual([c["card"] for c in hand], ["AM", "TS", "KR"])
        self.assertEqual([(c["x"], c["y"]) for c in hand], [(455, 890), (565, 890), (675, 890)])
        self.assertEqual([c["selected"] for c in hand], [False, False, False])
        self.assertEqual(recog.LAST_N[0], 3)

    def test_raised_card_reports_selected_and_keeps_cached_count_unset(self):
        frame = make_frame([(400, 800, "A", "M"), (510, 800, "T", "S"), (620, 740, "K", "R")])
        hand = recog.read_hand(frame)
        self.assertEqual([c["card"] for c in hand], ["AM", "TS", "KR"])
        self.assertEqual([(c["x"], c["y"]) for c in hand], [(455, 890), (565, 890), (675, 830)])
        self.assertEqual([c["selected"] for c in hand], [False, False, True])
        self.assertIsNone(recog.LAST_N[0])

    def test_raised_rank_is_read_at_flat_baseline_not_raised_edge(self):
        for raised_rank in ("8", "4"):
            with self.subTest(raised_rank=raised_rank):
                ranks = "KQJT9" + raised_rank + "65"
                frame = make_raised_tray_frame(ranks)
                # The broken crop is really ambiguous on this measured layout;
                # the fixture must not pass merely because any crop happens to work.
                l, t = recog.cards(frame)[5]
                self.assertEqual((l, t), (1068, 790))
                broken = recog.rank(recog.glyph(frame, l, t), recog.templates(),
                                    recog._glyph_gray(frame, l, t))
                self.assertLess(broken[1], .8)
                recog.LAST_N[0] = None
                hand = recog.read_hand(frame)
                self.assertEqual([card["card"] for card in hand],
                                 [rank + "R" for rank in ranks])
                self.assertGreaterEqual(hand[5]["rank_conf"], .88)
                self.assertEqual([i for i, card in enumerate(hand) if card["selected"]], [5])
                self.assertEqual((hand[5]["x"], hand[5]["y"]), (1123, 880))
                self.assertIsNone(recog.LAST_N[0])

    def test_raised_glyph_without_a_clear_winner_drops_the_hand(self):
        frame = make_raised_tray_frame()
        frame[810:860, 1065:1110] = 245
        self.assertEqual(recog.read_hand(frame), [])

    def test_raised_hand_retries_with_last_unraised_count(self):
        unraised = make_frame([(400, 800, "A", "M"), (510, 800, "T", "S"), (620, 800, "K", "R")])
        self.assertEqual(len(recog.read_hand(unraised)), 3)
        self.assertEqual(recog.LAST_N[0], 3)

        raised = make_frame([(400, 800, "A", "M"), (510, 740, "T", "S"), (620, 800, "K", "R")])
        real_positions = recog.cards(raised)
        self.assertEqual(real_positions, [(400, 800), (510, 740), (620, 800)])
        calls = []

        def undercount_first(frame, n_fix=None, band=None):
            calls.append(n_fix)
            # Simulate the raised card making the width rule miss the third card.
            return real_positions[:2] if n_fix is None else real_positions

        with mock.patch.object(recog, "cards", side_effect=undercount_first):
            hand = recog.read_hand(raised)
        self.assertEqual(calls, [None])
        self.assertEqual([c["card"] for c in hand], ["AM", "TS", "KR"])
        self.assertEqual([c["selected"] for c in hand], [False, True, False])
        self.assertEqual(recog.LAST_N[0], 3)

    def test_eight_nine_and_ten_card_trays_with_overlap_and_selection(self):
        for n in (8, 9, 10, 9, 8):
            for raised in ((), (0, 2, n - 1)):
                with self.subTest(n=n, raised=raised):
                    recog.LAST_N[0] = None
                    hand = recog.read_hand(make_tray_frame(n, raised))
                    self.assertEqual(len(hand), n)
                    self.assertEqual(
                        [card["card"] for card in hand],
                        [rank + "R" for rank in "KQJT986543"[:n]],
                    )
                    self.assertEqual(
                        [i for i, card in enumerate(hand) if card["selected"]],
                        list(raised),
                    )

    def test_ten_cards_still_recognised_after_resume_with_raised_cards(self):
        recog.LAST_N[0] = None
        raised = (1, 2, 5, 7, 9)
        hand = recog.read_hand(make_tray_frame(10, raised))
        self.assertEqual(len(hand), 10)
        self.assertEqual([card["card"] for card in hand], [r + "R" for r in "KQJT986543"])
        self.assertEqual([i for i, card in enumerate(hand) if card["selected"]], list(raised))

    def test_eleven_and_twelve_card_trays_with_raised_selection(self):
        ranks = "KQJT98765432A"
        for n in (11, 12):
            recog.LAST_N[0] = None
            flat = make_tray_frame(n, ranks=ranks[:n])
            before = recog.read_hand(flat)
            self.assertEqual(len(before), n)
            self.assertEqual([card["card"] for card in before], [r + "R" for r in ranks[:n]])
            self.assertEqual(recog.LAST_N[0], n)
            self.assertEqual([i for i, card in enumerate(before) if card["selected"]], [])
            for raised in ((0, n - 1), (1, 5), (1, 2, 5, 9)):
                with self.subTest(n=n, raised=raised):
                    after = make_tray_frame(n, raised, ranks=ranks[:n])
                    hand = recog.read_hand(after)
                    self.assertEqual(len(hand), n)
                    self.assertEqual([card["card"] for card in hand], [r + "R" for r in ranks[:n]])
                    self.assertEqual([i for i, card in enumerate(hand) if card["selected"]], list(raised))
                    # Checked against the pre-click hand and the frame, not the reader's flags.
                    self.assertEqual(recog.checked_selection(after, hand, before), {i + 1 for i in raised})
                    tampered = [dict(card, selected=not card["selected"]) for card in hand]
                    self.assertEqual(recog.checked_selection(after, tampered, before), {i + 1 for i in raised})

    def test_low_contrast_glyph_is_recovered_by_grayscale_fallback(self):
        # Log pattern: the rank glyph is dim (all gray levels above the binary
        # threshold) while the white card and coloured suit stay untouched.
        # The old binary reader returned a blank glyph for all 13 ranks.
        for rank in recog.RANKS:
            with self.subTest(rank=rank):
                recog.LAST_N[0] = None
                frame = make_frame([(500, 800, rank, "R")])
                crop = frame[806:846, 506:542].copy()
                lit = crop[..., 0] > 127
                crop[lit] = (205, 205, 205)
                crop[~lit] = (132, 132, 132)
                frame[806:846, 506:542] = crop
                self.assertEqual(int(recog.glyph(frame, 500, 800).sum()), 0)
                hand = recog.read_hand(frame)
                self.assertEqual([card["card"] for card in hand], [rank + "R"])
                self.assertGreaterEqual(hand[0]["rank_conf"], 0.8)
                self.assertGreaterEqual(hand[0]["suit_conf"], 0.6)
                self.assertFalse(hand[0]["selected"])

    def test_whole_dim_tray_and_dim_raised_card_are_read(self):
        ranks = "KQJT98765432A"
        n = 11
        pitch = min(recog.CW, 792 / (n - 1))

        def dim_tray(raised):
            frame = make_tray_frame(n, raised, ranks=ranks[:n])
            for i in range(n):
                x = 518 + round(i * pitch)
                y = 809 - (60 if i in raised else 0)
                crop = frame[y + 6:y + 46, x + 6:x + 42].copy()
                lit = crop[..., 0] > 127
                crop[lit] = (205, 205, 205)
                crop[~lit] = (132, 132, 132)
                frame[y + 6:y + 46, x + 6:x + 42] = crop
            return frame

        for raised in ((), (1, 5)):
            with self.subTest(raised=raised):
                recog.LAST_N[0] = None
                flat = recog.read_hand(dim_tray(()))
                self.assertEqual([card["card"] for card in flat], [r + "R" for r in ranks[:n]])
                self.assertEqual(recog.LAST_N[0], n)
                if not raised:
                    continue
                hand = recog.read_hand(dim_tray(raised))
                self.assertEqual([card["card"] for card in hand], [r + "R" for r in ranks[:n]])
                self.assertEqual([i for i, card in enumerate(hand) if card["selected"]], list(raised))
                self.assertTrue(all(card["rank_conf"] >= 0.8 and card["suit_conf"] >= 0.6 for card in hand))

    def test_featureless_or_noise_gray_never_becomes_confident(self):
        tpls = recog.templates()
        blank = np.zeros(recog.GLYPH, np.uint8)
        for gray in (np.zeros(recog.GLYPH, np.uint8), np.full(recog.GLYPH, 180, np.uint8)):
            rank, score = recog.rank(blank, tpls, gray)
            self.assertLess(score, 0.8, (rank, score))
        rng = np.random.RandomState(20261218)
        for _ in range(5):
            noise = rng.randint(0, 256, size=recog.GLYPH).astype(np.uint8)
            _, score = recog.rank(blank, tpls, noise)
            self.assertLess(score, 0.8)

    def test_edge_selection_reads_lower_edges_and_rejects_ambiguity(self):
        recog.LAST_N[0] = None
        before = recog.read_hand(make_tray_frame(11, ranks="KQJT98765432A"[:11]))
        after = make_tray_frame(11, (1, 5), ranks="KQJT98765432A"[:11])
        self.assertEqual(recog.edge_selection(after, before), {2, 6})

        already = [dict(card) for card in before]
        already[0]["selected"] = True
        self.assertIsNone(recog.edge_selection(after, already))

        first = before[0]
        band = after[first["y"] + 56:first["y"] + 64, first["x"] - 10:first["x"] + 20]
        band[4:] = 0  # half white / half table: card may still be moving
        self.assertIsNone(recog.edge_selection(after, before))

        self.assertIsNone(recog.edge_selection(after, [dict(before[0], y=1070)]))

    def test_checked_selection_handles_lost_layout_and_tight_tray(self):
        recog.LAST_N[0] = None
        before = recog.read_hand(make_tray_frame(11, ranks="KQJT98765432A"[:11]))
        raised = (1, 5)
        after = make_tray_frame(11, raised, ranks="KQJT98765432A"[:11])
        current = recog.read_hand(after)
        self.assertEqual(recog.checked_selection(after, current, before), {2, 6})
        with mock.patch.object(recog, "_checked_selection", return_value=None):
            self.assertEqual(recog.checked_selection(after, current, before), {2, 6})
            tampered = [dict(card) for card in current]
            tampered[1]["selected"] = False
            self.assertIsNone(recog.checked_selection(after, tampered, before))

        # With no confirmed prior hand, or one that already shows a raised
        # card, selection cannot be checked and must stay unconfirmed.
        self.assertIsNone(recog.checked_selection(after, current, []))
        already = [dict(card) for card in before]
        already[0]["selected"] = True
        self.assertIsNone(recog.checked_selection(after, current, already))
        # Layout loss falls back to the independently checked edge strips.
        self.assertEqual(recog.checked_selection(after, [], before), {2, 6})

    def test_cut_glyph_drops_entire_hand(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        with mock.patch.object(recog, "cards", return_value=[(500, 800), (610, 1060)]):
            # Second card runs off the bottom: never return a partial hand.
            self.assertEqual(recog.read_hand(frame), [])

    def test_wrong_frame_shapes_read_nothing(self):
        frames = [
            np.full((720, 1280, 3), 255, np.uint8),
            np.zeros((1440, 2304, 3), np.uint8),
            np.zeros((1080, 1920), np.uint8),
            np.zeros((1080, 1920, 4), np.uint8),
            None,
        ]
        for frame in frames:
            with self.subTest(shape=None if frame is None else frame.shape):
                self.assertEqual(recog.read_hand(frame), [])


class TemplateCacheTests(unittest.TestCase):
    def setUp(self):
        recog._templates_at.cache_clear()

    def tearDown(self):
        recog._templates_at.cache_clear()

    def test_valid_templates_are_decoded_only_once_per_process(self):
        first = recog.templates()
        second = recog.templates()
        self.assertIs(first, second)
        self.assertEqual(set(first), set(recog.RANKS))
        info = recog._templates_at.cache_info()
        self.assertEqual((info.hits, info.misses), (1, 1))

    def test_invalid_template_folder_is_never_cached(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(recog, "TPL", folder):
            for _ in range(2):
                with self.assertRaises(SystemExit):
                    recog.templates()
            info = recog._templates_at.cache_info()
            self.assertEqual((info.hits, info.currsize), (0, 0))
            self.assertEqual(info.misses, 2)


class RecogImportHygieneTests(unittest.TestCase):
    def test_source_imports_only_os_cv2_numpy(self):
        source = Path(recog.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertEqual(imported, {"os", "functools", "cv2", "numpy"})
        for forbidden in ("silverpalace-auto-ref", "AppData", "os.makedirs",
                          "cv2.imwrite", "sys.path", "__main__"):
            self.assertNotIn(forbidden, source)

    def test_import_has_no_gui_capture_or_file_side_effects(self):
        code = textwrap.dedent(
            """
            import json, os, sys
            sys.path.insert(0, sys.argv[1])
            before = sorted(os.listdir("."))
            import src.cardgame.recog as recog
            after = sorted(os.listdir("."))
            forbidden = ["tkinter", "PySide6", "PyQt5", "PyQt6", "PIL", "mss",
                         "win32api", "pyautogui", "pynput", "subprocess",
                         "socket", "threading", "multiprocessing", "ok"]
            loaded = [n for n in forbidden
                      if any(m == n or m.startswith(n + ".") for m in sys.modules)]
            print(json.dumps({
                "new_files": sorted(set(after) - set(before)),
                "forbidden_loaded": loaded,
                "tpl": recog.TPL,
                "tpl_exists": os.path.isdir(recog.TPL),
            }))
            """
        )
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", code, str(ROOT)],
                cwd=tmp, capture_output=True, text=True, timeout=120,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(data["new_files"], [])
        self.assertEqual(data["forbidden_loaded"], [])
        self.assertTrue(data["tpl_exists"])
        self.assertEqual(Path(data["tpl"]).resolve(), EXPECTED_TPL)


if __name__ == "__main__":
    unittest.main()
