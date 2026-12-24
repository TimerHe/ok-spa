import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

import src.template_vision as template_vision
from src.coffee import vision
from src.compat.ok_script.template_match import (
    RawTemplateMatcher,
    TemplateMatchContractError,
    template_match_contract_issues,
)
from src.tasks.AutoCollectCluesTask import AutoCollectCluesTask
from src.tasks.AutoLoginTask import AutoLoginTask
from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.MyBaseTask import MyBaseTask
from src.tasks.robust_feature import RobustFeatureMixin
from src.template_vision import RobustMatch, best_template_match, find_template_matches


ROOT = Path(__file__).resolve().parents[1]


class _RawLookupStub:
    """Stand-in for the original ok-script feature lookup."""

    def __init__(self, result):
        self.result = result
        self.calls = []

    def find_feature(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.result


class _FeatureTask(RobustFeatureMixin, _RawLookupStub):
    pass


def _read_image(path):
    return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)


class TemplateVisionTests(unittest.TestCase):
    def test_raw_clue_match_is_returned_unchanged(self):
        frame = _read_image(ROOT / "tests" / "images" / "clue_collection_16x9.png")
        template = _read_image(ROOT / "assets" / "templates" / "线索1_1920x1080_1056_285.png")
        matches = find_template_matches(frame, template, threshold=0.8)
        self.assertEqual(len(matches), 1)
        match = matches[0]
        self.assertEqual(match.mode, "raw")
        self.assertEqual((match.x, match.y, match.width, match.height), (1056, 285, 95, 61))
        self.assertEqual(match.scale, 1.0)
        self.assertAlmostEqual(match.score, 1.0, places=4)

    def test_scaled_mark_recovers_through_coffee_match(self):
        template = vision.UI["mark"]
        scaled = cv2.resize(template, None, fx=0.9, fy=0.9, interpolation=cv2.INTER_AREA)
        height, width = scaled.shape[:2]
        x, y = (int(value) for value in vision.UI["markxy"])
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        left, top = x - 5, y
        frame[top : top + height, left : left + width] = scaled

        raw = float(
            cv2.matchTemplate(
                frame[y - 5 : y + template.shape[0] + 5, x - 10 : x + template.shape[1] + 10],
                template,
                5,
            ).max()
        )
        self.assertLess(raw, vision._ROBUST_RETRY_BELOW)
        self.assertGreaterEqual(vision.match(frame, "mark"), 0.9)

    def test_robust_match_reports_scaled_box(self):
        template = vision.UI["mark"]
        scaled = cv2.resize(template, None, fx=0.9, fy=0.9, interpolation=cv2.INTER_AREA)
        height, width = scaled.shape[:2]
        frame = np.zeros((220, 260, 3), dtype=np.uint8)
        frame[80 : 80 + height, 30 : 30 + width] = scaled

        result = best_template_match(frame, template, threshold=0.9)

        self.assertIsInstance(result, RobustMatch)
        self.assertEqual(result.mode, "robust")
        self.assertAlmostEqual(result.scale, 0.9, places=4)
        self.assertGreaterEqual(result.score, 0.9)
        self.assertLessEqual(abs(result.x - 30), 1)
        self.assertLessEqual(abs(result.y - 80), 1)
        self.assertEqual((result.width, result.height), (width - 1, height))

    def test_multiple_scaled_matches_are_found(self):
        template = vision.UI["mark"]
        scaled = cv2.resize(template, None, fx=0.9, fy=0.9, interpolation=cv2.INTER_AREA)
        height, width = scaled.shape[:2]
        frame = np.zeros((260, 360, 3), dtype=np.uint8)
        for left, top in ((20, 80), (150, 190)):
            frame[top : top + height, left : left + width] = scaled

        matches = find_template_matches(frame, template, threshold=0.9)

        self.assertEqual(len(matches), 2)
        self.assertTrue(all(match.mode == "robust" for match in matches))
        self.assertTrue(all(abs(match.scale - 0.9) < 1e-6 for match in matches))
        self.assertTrue(
            any(abs(match.x - 20) <= 1 and abs(match.y - 80) <= 1 for match in matches)
        )
        self.assertTrue(
            any(abs(match.x - 150) <= 1 and abs(match.y - 190) <= 1 for match in matches)
        )

    def test_noise_does_not_match(self):
        rng = np.random.default_rng(7)
        noise = rng.integers(0, 256, (220, 260, 3), dtype=np.uint8)

        result = best_template_match(noise, vision.UI["mark"], threshold=0.9)

        self.assertLess(result.score, 0.9)
        self.assertEqual(find_template_matches(noise, vision.UI["mark"], threshold=0.9), [])

    def test_mixin_keeps_raw_results(self):
        sentinel = [object()]
        task = _FeatureTask(sentinel)

        self.assertIs(task.find_feature("mark"), sentinel)
        self.assertEqual(len(task.calls), 1)

    def test_mixin_retries_empty_lookup_with_inline_feature_set(self):
        template = vision.UI["mark"]
        scaled = cv2.resize(template, None, fx=0.9, fy=0.9, interpolation=cv2.INTER_AREA)
        height, width = scaled.shape[:2]
        frame = np.zeros((260, 360, 3), dtype=np.uint8)
        for left, top in ((20, 80), (150, 190)):
            frame[top : top + height, left : left + width] = scaled

        feature = SimpleNamespace(mat=template, mask=None, scaling=1.0, x=0, y=0, width=width, height=height)
        feature_set = SimpleNamespace(
            default_threshold=0.8,
            default_horizontal_variance=0.0,
            default_vertical_variance=0.0,
            width=360,
            height=260,
            feature_dict={"mark": feature},
            ensure_feature=lambda name: None,
        )
        task = _FeatureTask([])
        task.executor = SimpleNamespace(frame=frame, feature_set=feature_set)

        boxes = task.find_feature("mark", threshold=0.9, x=0, y=0, to_x=1, to_y=1)

        self.assertEqual(len(boxes), 2)
        self.assertTrue(all(box.name == "mark" for box in boxes))
        self.assertTrue(all(box.confidence >= 0.9 for box in boxes))
        self.assertTrue(any(abs(box.x - 20) <= 1 and abs(box.y - 80) <= 1 for box in boxes))
        self.assertTrue(any(abs(box.x - 150) <= 1 and abs(box.y - 190) <= 1 for box in boxes))
        limited = task.find_feature("mark", threshold=0.9, x=0, y=0, to_x=1, to_y=1, limit=1)
        self.assertEqual(len(limited), 1)

    def test_mixin_skips_custom_lookups(self):
        task = _FeatureTask([])
        self.assertEqual(task.find_feature("mark", use_gray_scale=True), [])
        self.assertEqual(task.find_feature("mark", template=np.zeros((2, 2), np.uint8)), [])
        self.assertEqual(len(task.calls), 2)

    def test_template_using_tasks_inherit_robust_lookup(self):
        for task_class in (MyBaseTask, GameTriggerTask, AutoCollectCluesTask, AutoLoginTask, AutoSkipStoryTask):
            with self.subTest(task=task_class.__name__):
                self.assertTrue(issubclass(task_class, RobustFeatureMixin))


class _FakeFeatureSet:
    """Mirror of the ok-script 3.0.31 FeatureSet surface used by the contract check."""

    def __init__(
        self,
        debug,
        coco_json,
        default_horizontal_variance,
        default_vertical_variance,
        default_threshold=0.95,
        feature_processor=None,
        hcenter_features=None,
        vcenter_features=None,
        template_folder=None,
    ):
        pass

    def check_size(self, mat):
        return True

    def _check_dimensions(self, mat):
        return True

    def find_one_feature(self, *args, **kwargs):
        return []

    def find_feature(
        self,
        mat,
        category_name,
        horizontal_variance=0,
        vertical_variance=0,
        threshold=0,
        use_gray_scale=False,
        x=-1,
        y=-1,
        to_x=-1,
        to_y=-1,
        width=-1,
        height=-1,
        box=None,
        canny_lower=0,
        canny_higher=0,
        frame_processor=None,
        template=None,
        mask_function=None,
        match_method=cv2.TM_CCOEFF_NORMED,
        screenshot=False,
        limit=0,
        target_height=0,
    ):
        return []


def _fake_with_signature(replacement):
    class _Changed(_FakeFeatureSet):
        find_feature = replacement

    return _Changed


class TemplateMatchContractTests(unittest.TestCase):
    def setUp(self):
        # A previous test may have tripped the process-wide drift fallback.
        template_vision._raw_delegate_unavailable = False

    def tearDown(self):
        template_vision._raw_delegate_unavailable = False

    def test_installed_ok_script_satisfies_template_match_contract(self):
        self.assertEqual(template_match_contract_issues(), [])
        matcher = RawTemplateMatcher()
        frame = np.zeros((80, 100, 3), dtype=np.uint8)
        template = np.zeros((20, 30, 3), dtype=np.uint8)
        self.assertIsNotNone(matcher.best_match(frame, template))
        self.assertIsInstance(matcher.find_matches(frame, template, threshold=0.5), list)

    def test_contract_detects_changed_default(self):
        def changed(
            self,
            mat,
            category_name,
            horizontal_variance=0,
            vertical_variance=0,
            threshold=0,
            use_gray_scale=False,
            x=-1,
            y=-1,
            to_x=-1,
            to_y=-1,
            width=-1,
            height=-1,
            box=None,
            canny_lower=0,
            canny_higher=0,
            frame_processor=None,
            template=None,
            mask_function=None,
            match_method=cv2.TM_CCOEFF_NORMED,
            screenshot=False,
            limit=1,
            target_height=0,
        ):
            return []

        issues = template_match_contract_issues(_fake_with_signature(changed))

        self.assertTrue(any("limit" in issue and "default changed" in issue for issue in issues), issues)

    def test_contract_detects_missing_and_new_required_parameters(self):
        def missing_template(
            self,
            mat,
            category_name,
            horizontal_variance=0,
            vertical_variance=0,
            threshold=0,
            use_gray_scale=False,
            x=-1,
            y=-1,
            to_x=-1,
            to_y=-1,
            width=-1,
            height=-1,
            box=None,
            canny_lower=0,
            canny_higher=0,
            frame_processor=None,
            mask_function=None,
            match_method=cv2.TM_CCOEFF_NORMED,
            screenshot=False,
            limit=0,
            target_height=0,
        ):
            return []

        def new_required(
            self,
            mat,
            category_name,
            new_flag,
            horizontal_variance=0,
            vertical_variance=0,
            threshold=0,
            use_gray_scale=False,
            x=-1,
            y=-1,
            to_x=-1,
            to_y=-1,
            width=-1,
            height=-1,
            box=None,
            canny_lower=0,
            canny_higher=0,
            frame_processor=None,
            template=None,
            mask_function=None,
            match_method=cv2.TM_CCOEFF_NORMED,
            screenshot=False,
            limit=0,
            target_height=0,
        ):
            return []

        missing = template_match_contract_issues(_fake_with_signature(missing_template))
        required = template_match_contract_issues(_fake_with_signature(new_required))

        self.assertTrue(any("'template' is missing" in issue for issue in missing), missing)
        self.assertTrue(any("new required parameter 'new_flag'" in issue for issue in required), required)

    def test_contract_rejects_other_version_before_import(self):
        issues = template_match_contract_issues(object, version="3.0.32")
        self.assertTrue(any("3.0.32" in issue and "3.0.31" in issue for issue in issues), issues)
        with self.assertRaises(TemplateMatchContractError):
            RawTemplateMatcher(feature_set_cls=None, version="3.0.32")

    def test_raw_passes_delegate_and_fall_back_once_on_drift(self):
        frame = _read_image(ROOT / "tests" / "images" / "clue_collection_16x9.png")
        template = _read_image(ROOT / "assets" / "templates" / "线索1_1920x1080_1056_285.png")
        calls = []

        def public_best(image, tpl):
            calls.append(("best", image.shape, tpl.shape))
            return 0.5, 10, 20

        def public_matches(image, tpl, *, threshold=0.8, limit=32):
            calls.append(("matches", image.shape, tpl.shape, threshold, limit))
            return [(0.75, 3, 4), (0.7, 30, 40)]

        with patch.object(template_vision, "raw_best_match", public_best), patch.object(
            template_vision, "raw_find_matches", public_matches
        ):
            best = template_vision._raw_best(frame, template)
            found = template_vision._raw_matches(frame, template, 0.7, limit=2)

        self.assertEqual(best, (0.5, (10, 20)))
        self.assertEqual(calls[0][0], "best")
        self.assertEqual(calls[1][0], "matches")
        self.assertEqual(calls[1][3:], (0.7, 2))
        self.assertEqual(len(found), 2)
        self.assertEqual(found[0], RobustMatch(0.75, 3, 4, template.shape[1], template.shape[0], 1.0, "raw"))
        self.assertEqual(found[1].x, 30)

        failing_calls = []

        def broken(*args, **kwargs):
            failing_calls.append(args)
            raise TemplateMatchContractError("simulated drift")

        with patch.object(template_vision, "raw_best_match", broken), patch.object(
            template_vision, "raw_find_matches", broken
        ), self.assertLogs("src.template_vision", level="ERROR") as logs:
            score, (x, y) = template_vision._raw_best(frame, template)
            matches = template_vision._raw_matches(frame, template, 0.8)

        self.assertAlmostEqual(score, 1.0, places=4)
        self.assertEqual((x, y), (1056, 285))
        self.assertEqual(len(matches), 1)
        self.assertEqual(len(failing_calls), 1)
        self.assertTrue(template_vision._raw_delegate_unavailable)
        self.assertTrue(any("using local cv2 raw matching" in line for line in logs.output))

    def test_public_raw_scores_match_opencv_reference(self):
        frame = _read_image(ROOT / "tests" / "images" / "clue_collection_16x9.png")
        template = _read_image(ROOT / "assets" / "templates" / "线索1_1920x1080_1056_285.png")
        reference = cv2.matchTemplate(frame, template, cv2.TM_CCOEFF_NORMED)
        _, ref_score, _, ref_location = cv2.minMaxLoc(reference)
        score, location = template_vision._raw_best(frame, template)
        self.assertAlmostEqual(score, float(ref_score), places=6)
        self.assertEqual(location, (int(ref_location[0]), int(ref_location[1])))
        peaks = template_vision._raw_matches(frame, template, 0.8)
        self.assertEqual([(round(m.score, 6), m.x, m.y) for m in peaks], [(round(float(ref_score), 6), 1056, 285)])

        # Two identical copies at full scale are both reported by the public
        # multi-peak path, as the local non-maximum suppression did before.
        mark = vision.UI["mark"]
        height, width = mark.shape[:2]
        canvas = np.zeros((300, 420, 3), dtype=np.uint8)
        for left, top in ((20, 40), (220, 160)):
            canvas[top : top + height, left : left + width] = mark
        expected = cv2.matchTemplate(canvas, mark, cv2.TM_CCOEFF_NORMED)
        public = template_vision._raw_matches(canvas, mark, 0.9)
        self.assertEqual(len(public), 2)
        for found in public:
            self.assertAlmostEqual(found.score, float(expected[found.y, found.x]), places=6)
        self.assertEqual({(found.x, found.y) for found in public}, {(20, 40), (220, 160)})

        # Grayscale (2D) inputs are accepted by the public adapter too.
        gray_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray_template = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
        gray_score, gray_location = template_vision._raw_best(gray_frame, gray_template)
        self.assertAlmostEqual(gray_score, float(ref_score), places=6)
        self.assertEqual(gray_location, (int(ref_location[0]), int(ref_location[1])))

    def test_best_template_match_returns_raw_via_public_api_without_local_match(self):
        frame = _read_image(ROOT / "tests" / "images" / "clue_collection_16x9.png")
        template = _read_image(ROOT / "assets" / "templates" / "线索1_1920x1080_1056_285.png")
        with patch.object(template_vision, "_response", side_effect=AssertionError("robust cv2 path must not run")):
            result = best_template_match(frame, template, threshold=0.8)
        self.assertEqual(result.mode, "raw")
        self.assertEqual((result.x, result.y, result.width, result.height), (1056, 285, 95, 61))
        self.assertAlmostEqual(result.score, 1.0, places=4)


if __name__ == "__main__":
    unittest.main()
