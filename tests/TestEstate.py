import unittest
from dataclasses import replace

from src.estate import (ASSIST, CITY, ESC, ESTATE, HOME, INCOME, MENU, ONE_KEY, REPORT,
                        UNKNOWN, EstateAction, EstateReading, EstateRun, EstateSession,
                        EstateView, delta)


def read(page, buttons=None, **values):
    return EstateReading(EstateView(page=page, **values), buttons or {})


READY = read(ESTATE, {INCOME: (370, 116)}, amount=(33, 0), rate=(1, 0),
             balance=(90, 40), available=True)
RECEIPT = read(ESTATE, amount=(0, 0), rate=(1, 0), balance=(123, 40), cooldown=298)


class Driver:
    def __init__(self, test, **options):
        self.test = test
        self.run = EstateRun(0.0, **options)
        self.now = 0.0
        self.actions = []

    def tick(self, reading, step=0.1):
        self.now += step
        action = self.run.tick(reading, self.now)
        if action is not None:
            self.actions.append(action)
        return action

    def stable(self, reading):
        self.tick(reading)
        return self.tick(reading)

    def go_to_estate(self, estate=READY):
        self.assert_action(self.stable(read(HOME)), "key", ESC, HOME)
        self.assert_action(self.stable(read(MENU, {"城中动向": (400, 587)})),
                           "click", "城中动向", MENU)
        self.assert_action(self.stable(read(CITY, {"地产": (500, 580)})),
                           "click", "地产", CITY)
        return self.stable(estate)

    def return_main(self):
        self.assert_action(self.stable(read(CITY)), "key", ESC, CITY)
        self.assert_action(self.stable(read(MENU)), "key", ESC, MENU)
        self.test.assertIsNone(self.stable(read(HOME)))
        self.test.assertTrue(self.run.home)

    def assert_action(self, action, kind, target, source):
        self.test.assertIsNotNone(action)
        self.test.assertEqual((action.kind, action.target, action.source), (kind, target, source))
        return action


class TestEstateRun(unittest.TestCase):
    def test_delta_never_guesses_missing_values(self):
        old = EstateView(ESTATE, balance=(90, None))
        new = EstateView(ESTATE, balance=(123, 42))
        self.assertEqual(delta(old, new), (None, None))

    def test_full_exact_claim_is_verified_and_returns_home(self):
        driver = Driver(self, read_only=False)

        claim = driver.go_to_estate()
        self.assertIsNotNone(claim)
        self.assertEqual((claim.kind, claim.target, claim.point, claim.source),
                         ("click", INCOME, (370, 116), ESTATE))
        self.assertEqual(driver.run.before, READY.view)
        self.assertEqual(driver.run.pending, INCOME)

        # The action reset the stability session: the first frame after it is not enough.
        self.assertIsNone(driver.tick(RECEIPT))
        self.assertEqual(driver.run.pending, INCOME)
        self.assertFalse(driver.run.confirmed)
        self.assertEqual(driver.tick(RECEIPT).target, ESC)
        self.assertIsNone(driver.run.pending)
        self.assertTrue(driver.run.confirmed)
        self.assertEqual(driver.run.outcome, "verified")
        self.assertEqual(driver.run.after, RECEIPT.view)
        self.assertEqual(sum(action.target == INCOME for action in driver.actions), 1)

        driver.return_main()
        self.assertTrue(driver.run.finished)
        self.assertTrue(driver.run.succeeded)
        self.assertIn("matching the preview", driver.run.report())
        self.assertTrue(driver.run.report().endswith("Returned to the main screen."))

    def test_verified_claim_opens_assist_report_claims_one_key_and_returns(self):
        driver = Driver(self, read_only=False)
        driver.go_to_estate()
        self.assertIsNone(driver.tick(RECEIPT))
        self.assertFalse(driver.run.assist_done)

        with_assist = replace(RECEIPT, buttons={ASSIST: (1841, 169)})
        action = driver.tick(with_assist)
        self.assertEqual((action.kind, action.target, action.point, action.source),
                         ("click", ASSIST, (1841, 169), ESTATE))
        self.assertEqual(driver.run.assist_pending, ASSIST)
        self.assertEqual(driver.run.expected, REPORT)
        self.assertEqual(driver.run.outcome, "verified")
        self.assertTrue(driver.run.confirmed)

        report = read(REPORT, {ONE_KEY: (1219, 988)})
        self.assertIsNone(driver.tick(report))
        action = driver.tick(report)
        self.assertEqual((action.kind, action.target, action.point, action.source),
                         ("click", ONE_KEY, (1219, 988), REPORT))
        self.assertEqual(driver.run.assist_pending, ONE_KEY)
        self.assertEqual(driver.run.expected, ESTATE)

        # The click reset the stability session; the prompt still showing in
        # the next stable frame must not open the report or click again.
        self.assertIsNone(driver.tick(with_assist))
        action = driver.tick(with_assist)
        self.assertEqual((action.kind, action.target, action.source), ("key", ESC, ESTATE))
        self.assertTrue(driver.run.assist_done)
        self.assertIsNone(driver.run.assist_pending)
        self.assertEqual(sum(a.target == ASSIST for a in driver.actions), 1)
        self.assertEqual(sum(a.target == ONE_KEY for a in driver.actions), 1)

        driver.return_main()
        self.assertTrue(driver.run.finished)
        self.assertTrue(driver.run.succeeded)
        report_text = driver.run.report()
        self.assertIn("assist reward was claimable", report_text)
        self.assertIn("Clicked '一键协助'", report_text)

    def test_assist_prompt_is_not_clicked_before_the_receipt_is_verified(self):
        driver = Driver(self, read_only=False, step_timeout=10.0)
        driver.go_to_estate()
        prompting = replace(READY, buttons={ASSIST: (1841, 169)})
        for _ in range(130):
            driver.tick(prompting)
            if driver.run.finished:
                break
        self.assertEqual(driver.run.outcome, "unconfirmed")
        self.assertFalse(driver.run.assist_done)
        self.assertFalse(any(a.target == ASSIST for a in driver.actions))
        self.assertFalse(any(a.target == ONE_KEY for a in driver.actions))

    def test_assist_report_without_a_unique_one_key_button_stops_without_clicking(self):
        driver = Driver(self, read_only=False)
        driver.go_to_estate()
        driver.tick(RECEIPT)
        driver.tick(replace(RECEIPT, buttons={ASSIST: (1841, 169)}))
        ambiguous = read(REPORT, {ONE_KEY: None})
        self.assertIsNone(driver.tick(ambiguous))
        self.assertIsNone(driver.tick(ambiguous))
        self.assertTrue(driver.run.finished)
        self.assertEqual(driver.run.outcome, "no_button")
        self.assertFalse(driver.run.succeeded)
        self.assertFalse(any(a.target == ONE_KEY for a in driver.actions))
        self.assertIn("no click was sent", driver.run.report())

    def test_unreadable_screen_after_the_prompt_click_stops_without_blind_retry(self):
        driver = Driver(self, read_only=False, loading_timeout=8.0)
        driver.go_to_estate()
        driver.tick(RECEIPT)
        driver.tick(replace(RECEIPT, buttons={ASSIST: (1841, 169)}))
        for _ in range(150):
            driver.tick(read(UNKNOWN))
            if driver.run.finished:
                break
        self.assertTrue(driver.run.finished)
        self.assertEqual(driver.run.outcome, "timeout")
        self.assertFalse(driver.run.succeeded)
        self.assertEqual(sum(a.target == ASSIST for a in driver.actions), 1)
        self.assertFalse(any(a.target == ONE_KEY for a in driver.actions))
        self.assertEqual(driver.run.assist_pending, ASSIST)
        self.assertIn("Timed out before the assist report became readable", driver.run.report())

    def test_lost_assist_prompt_click_is_retried_while_the_prompt_still_shows(self):
        driver = Driver(self, read_only=False, assist_retry_delay=1.0)
        driver.go_to_estate()
        driver.tick(RECEIPT)
        prompt = replace(RECEIPT, buttons={ASSIST: (1841, 169)})
        first = driver.tick(prompt)
        self.assertEqual((first.kind, first.target, first.source), ("click", ASSIST, ESTATE))
        self.assertEqual(driver.run.assist_attempts, 1)

        # The prompt is still on the stable estate page. Do not retry before
        # the settle delay: the first click may just be slow to take effect.
        before = len(driver.actions)
        for _ in range(8):
            self.assertIsNone(driver.tick(prompt))
        self.assertEqual(len(driver.actions), before)

        retry = None
        for _ in range(8):
            retry = driver.tick(prompt)
            if retry is not None:
                break
        self.assertIsNotNone(retry)
        self.assertEqual((retry.kind, retry.target, retry.point, retry.source),
                         ("click", ASSIST, (1841, 169), ESTATE))
        self.assertEqual(driver.run.assist_attempts, 2)
        self.assertEqual(driver.run.expected, REPORT)

        report = read(REPORT, {ONE_KEY: (1219, 988)})
        self.assertIsNone(driver.tick(report))
        action = driver.tick(report)
        self.assertEqual((action.kind, action.target, action.source), ("click", ONE_KEY, REPORT))
        self.assertIn("retrying the click (attempt 2 of 3)", driver.run.report())

    def test_lost_one_key_click_is_retried_while_the_report_stays(self):
        driver = Driver(self, read_only=False, assist_retry_delay=1.0)
        driver.go_to_estate()
        driver.tick(RECEIPT)
        driver.tick(replace(RECEIPT, buttons={ASSIST: (1841, 169)}))
        report = read(REPORT, {ONE_KEY: (1219, 988)})
        driver.tick(report)
        first = driver.tick(report)
        self.assertEqual((first.kind, first.target, first.source), ("click", ONE_KEY, REPORT))
        self.assertEqual(driver.run.assist_attempts, 1)

        before = len(driver.actions)
        for _ in range(8):
            self.assertIsNone(driver.tick(report))
        self.assertEqual(len(driver.actions), before)

        retry = None
        for _ in range(8):
            retry = driver.tick(report)
            if retry is not None:
                break
        self.assertIsNotNone(retry)
        self.assertEqual((retry.kind, retry.target, retry.point, retry.source),
                         ("click", ONE_KEY, (1219, 988), REPORT))
        self.assertEqual(driver.run.assist_attempts, 2)
        self.assertEqual(sum(a.target == ONE_KEY for a in driver.actions), 2)

        back = replace(RECEIPT, buttons={})
        self.assertIsNone(driver.tick(back))
        action = driver.tick(back)
        self.assertEqual((action.kind, action.target, action.source), ("key", ESC, ESTATE))
        self.assertTrue(driver.run.assist_done)
        self.assertIsNone(driver.run.assist_pending)

    def test_assist_click_that_keeps_failing_stops_after_three_attempts(self):
        driver = Driver(self, read_only=False, assist_retry_delay=1.0)
        driver.go_to_estate()
        driver.tick(RECEIPT)
        prompt = replace(RECEIPT, buttons={ASSIST: (1841, 169)})
        driver.tick(prompt)
        for _ in range(100):
            driver.tick(prompt)
            if driver.run.finished:
                break
        self.assertTrue(driver.run.finished)
        self.assertEqual(driver.run.outcome, "assist_click_failed")
        self.assertFalse(driver.run.succeeded)
        self.assertEqual(sum(a.target == ASSIST for a in driver.actions), 3)
        self.assertFalse(any(a.target == ONE_KEY for a in driver.actions))
        self.assertEqual(driver.run.assist_attempts, 3)
        self.assertEqual(driver.run.assist_pending, ASSIST)
        self.assertIn("retrying the click (attempt 3 of 3)", driver.run.report())
        self.assertIn(f"'{ASSIST}' was still shown after 3 click attempts",
                      driver.run.report())

    def test_one_key_click_that_keeps_failing_stops_after_three_attempts(self):
        driver = Driver(self, read_only=False, assist_retry_delay=1.0)
        driver.go_to_estate()
        driver.tick(RECEIPT)
        driver.tick(replace(RECEIPT, buttons={ASSIST: (1841, 169)}))
        report = read(REPORT, {ONE_KEY: (1219, 988)})
        driver.tick(report)
        driver.tick(report)
        for _ in range(100):
            driver.tick(report)
            if driver.run.finished:
                break
        self.assertTrue(driver.run.finished)
        self.assertEqual(driver.run.outcome, "assist_click_failed")
        self.assertFalse(driver.run.succeeded)
        self.assertEqual(sum(a.target == ONE_KEY for a in driver.actions), 3)
        self.assertEqual(driver.run.assist_pending, ONE_KEY)
        self.assertFalse(driver.run.assist_done)
        self.assertIn(f"'{ONE_KEY}' was still shown after 3 click attempts", driver.run.report())

    def test_stable_feed_requires_unchanged_frames_and_sane_cooldown(self):
        driver = Driver(self, read_only=False, step_timeout=30.0)
        driver.stable(read(HOME))
        self.assertIsNone(driver.tick(read(MENU, {"城中动向": (400, 587)})))
        self.assertEqual(driver.tick(read(MENU, {"城中动向": (400, 587)})).target, "城中动向")
        driver.tick(read(CITY, {"地产": (500, 580)}))
        self.assertEqual(driver.tick(read(CITY, {"地产": (500, 580)})).target, "地产")
        driver.tick(READY)
        self.assertIsNotNone(driver.tick(READY))

    def test_stable_ready_tolerates_ticking_numbers_but_not_incomplete_frames(self):
        session = EstateSession()
        view = READY.view
        self.assertFalse(session.feed(view, 0.0))
        ticking = replace(view, amount=(35, 0), balance=(91, 40))
        self.assertTrue(session.feed(ticking, 1.0))

        partial = replace(view, amount=(None, 0))
        self.assertFalse(session.feed(partial, 2.0))
        self.assertFalse(session.feed(replace(view, amount=(36, 0)), 3.0))
        self.assertTrue(session.feed(replace(view, amount=(37, 0)), 4.0))

        changed_rate = replace(view, rate=(2, 0))
        self.assertFalse(session.feed(changed_rate, 5.0))
        self.assertFalse(session.feed(view, 6.0))
        self.assertTrue(session.feed(ticking, 7.0))

    def test_tick_accepts_ready_income_whose_amount_ticked_up(self):
        driver = Driver(self, read_only=False)
        driver.assert_action(driver.stable(read(HOME)), "key", ESC, HOME)
        driver.assert_action(driver.stable(read(MENU, {"城中动向": (400, 587)})),
                             "click", "城中动向", MENU)
        driver.assert_action(driver.stable(read(CITY, {"地产": (500, 580)})),
                             "click", "地产", CITY)

        self.assertIsNone(driver.tick(READY))
        newer = replace(READY, view=replace(READY.view, amount=(34, 0), balance=(91, 40)))
        action = driver.tick(newer)
        self.assertEqual((action.kind, action.target, action.point), ("click", INCOME, (370, 116)))
        self.assertEqual(driver.run.before, newer.view)

    def test_incomplete_ready_frame_does_not_end_the_run(self):
        driver = Driver(self, read_only=False)
        driver.assert_action(driver.stable(read(HOME)), "key", ESC, HOME)
        driver.assert_action(driver.stable(read(MENU, {"城中动向": (400, 587)})),
                             "click", "城中动向", MENU)
        driver.assert_action(driver.stable(read(CITY, {"地产": (500, 580)})),
                             "click", "地产", CITY)
        self.assertIsNone(driver.tick(READY))

        partial = replace(READY, view=replace(READY.view, amount=(None, 0)))
        self.assertIsNone(driver.tick(partial))
        self.assertFalse(driver.run.finished)
        self.assertIsNone(driver.tick(replace(READY, view=replace(READY.view, amount=(35, 0)))))
        action = driver.tick(replace(READY, view=replace(READY.view, amount=(36, 0))))
        self.assertEqual((action.kind, action.target), ("click", INCOME))
        self.assertEqual(driver.run.outcome, None)

    def test_skip_on_cooldown_leaves_without_claim_and_returns(self):
        driver = Driver(self, read_only=False)
        waiting = read(ESTATE, amount=(0, 0), rate=(1, 0), balance=(90, 40), cooldown=298)
        action = driver.go_to_estate(waiting)
        self.assertEqual((action.kind, action.target), ("key", ESC))
        self.assertEqual(driver.run.outcome, "skipped")
        self.assertFalse(any(a.target == INCOME for a in driver.actions))
        driver.return_main()
        self.assertTrue(driver.run.succeeded)
        self.assertIn("cooldown 04:58; skipped", driver.run.report())

    def test_read_only_previews_ready_income_without_claim(self):
        driver = Driver(self, read_only=True)
        action = driver.go_to_estate()
        self.assertEqual((action.kind, action.target), ("key", ESC))
        self.assertEqual(driver.run.outcome, "read_only")
        self.assertFalse(any(a.target == INCOME for a in driver.actions))
        self.assertIn("Nothing was submitted", driver.run.report())
        driver.return_main()
        self.assertTrue(driver.run.succeeded)

    def test_incomplete_rate_is_not_a_claim_and_returns(self):
        driver = Driver(self, read_only=False)
        incomplete = read(ESTATE, {INCOME: (370, 116)}, amount=(33, 0),
                          rate=(1, None), balance=(90, 40), available=True)
        action = driver.go_to_estate(incomplete)
        self.assertEqual((action.kind, action.target), ("key", ESC))
        self.assertEqual(driver.run.outcome, "not_ready")
        self.assertFalse(any(a.target == INCOME for a in driver.actions))
        driver.return_main()

    def test_conflicting_labels_stop_without_input(self):
        driver = Driver(self, read_only=False)
        conflict = read(ESTATE, {INCOME: (370, 116)}, amount=(33, 0), rate=(1, 0),
                        balance=(90, 40), available=True, cooldown=20, conflict=True)
        action = driver.go_to_estate(conflict)
        self.assertIsNone(action)
        self.assertTrue(driver.run.finished)
        self.assertEqual(driver.run.outcome, "state_conflict")
        self.assertFalse(any(a.target == INCOME for a in driver.actions))
        self.assertFalse(driver.run.succeeded)

    def test_unconfirmed_receipt_stops_and_never_retries_the_claim(self):
        driver = Driver(self, read_only=False, step_timeout=10.0)
        driver.go_to_estate()
        # Balance never changes: the click receipt is unproven.
        for _ in range(130):
            driver.tick(READY)
            if driver.run.finished:
                break
        self.assertTrue(driver.run.finished)
        self.assertEqual(driver.run.outcome, "unconfirmed")
        self.assertFalse(driver.run.succeeded)
        self.assertEqual(sum(a.target == INCOME for a in driver.actions), 1)
        self.assertEqual(driver.run.pending, INCOME)
        self.assertFalse(driver.run.home)
        self.assertIn("no retry was made", driver.run.report())

    def test_exact_receipt_needs_zeroed_amount_and_cooldown(self):
        driver = Driver(self, read_only=False, step_timeout=10.0)
        driver.go_to_estate()
        no_cooldown = read(ESTATE, amount=(0, 0), rate=(1, 0), balance=(123, 40),
                           cooldown=None, available=False)
        for _ in range(130):
            driver.tick(no_cooldown)
            if driver.run.finished:
                break
        self.assertEqual(driver.run.outcome, "unconfirmed")
        self.assertEqual(sum(a.target == INCOME for a in driver.actions), 1)

    def _run_one_extra(self, accept):
        driver = Driver(self, read_only=False, accept_one_extra=accept)
        ready = read(ESTATE, {INCOME: (370, 116)}, amount=(33, 5), rate=(1, 1),
                     balance=(90, 40), available=True)
        driver.go_to_estate(ready)
        more = replace(RECEIPT, view=replace(RECEIPT.view, amount=(0, 0), rate=(1, 1),
                                              balance=(124, 45), cooldown=297))
        driver.tick(more)  # first frame after the action; the stability session was reset
        self.assertFalse(driver.run.finished)
        more = replace(more, view=replace(more.view, cooldown=296))
        return driver, driver.tick(more)

    def test_one_extra_column_is_rejected_by_default(self):
        driver, action = self._run_one_extra(False)
        self.assertIsNone(action)
        self.assertTrue(driver.run.finished)
        self.assertEqual(driver.run.outcome, "unconfirmed")
        self.assertFalse(driver.run.confirmed)
        self.assertIn("one extra", driver.run.report())
        self.assertEqual(sum(a.target == INCOME for a in driver.actions), 1)

    def test_one_extra_column_requires_explicit_opt_in(self):
        driver, action = self._run_one_extra(True)
        self.assertEqual((action.kind, action.target), ("key", ESC))
        self.assertEqual(driver.run.outcome, "verified")
        self.assertTrue(driver.run.confirmed)
        self.assertIn("accepted by config", driver.run.report())

    def test_slow_loading_and_cutscenes_pause_the_navigation_and_step_clocks(self):
        driver = Driver(self, read_only=False, navigate_timeout=3.0, step_timeout=2.0,
                        loading_timeout=60.0)
        driver.assert_action(driver.stable(read(HOME)), "key", ESC, HOME)
        # Far longer than both the 3 s navigation and the 2 s step timeout:
        # unreadable loading/cutscene frames must not end the run or send input.
        for _ in range(300):
            self.assertIsNone(driver.tick(read(UNKNOWN)))
        self.assertFalse(driver.run.finished)
        driver.assert_action(driver.stable(read(MENU, {"城中动向": (400, 587)})),
                             "click", "城中动向", MENU)
        for _ in range(300):
            self.assertIsNone(driver.tick(read(UNKNOWN)))
        self.assertFalse(driver.run.finished)
        driver.assert_action(driver.stable(read(CITY, {"地产": (500, 580)})),
                             "click", "地产", CITY)
        for _ in range(300):
            self.assertIsNone(driver.tick(read(UNKNOWN)))
        self.assertFalse(driver.run.finished)
        action = driver.stable(READY)
        self.assertEqual((action.kind, action.target), ("click", INCOME))
        # The receipt wait is paused as well while a cutscene covers the page.
        for _ in range(300):
            self.assertIsNone(driver.tick(read(UNKNOWN)))
        self.assertFalse(driver.run.finished)
        self.assertIsNone(driver.tick(RECEIPT))
        action = driver.tick(RECEIPT)
        self.assertEqual((action.kind, action.target), ("key", ESC))
        self.assertEqual(driver.run.outcome, "verified")
        self.assertTrue(driver.run.confirmed)
        self.assertEqual(sum(a.target == INCOME for a in driver.actions), 1)
        self.assertEqual(driver.run.report().count("Timed out"), 0)

    def test_loading_budget_ends_a_run_that_never_becomes_readable(self):
        driver = Driver(self, read_only=False, navigate_timeout=3.0, step_timeout=2.0,
                        loading_timeout=20.0)
        driver.stable(read(HOME))
        for _ in range(190):
            driver.tick(read(UNKNOWN))
        self.assertFalse(driver.run.finished)  # 19 s of loading is still allowed
        for _ in range(15):
            driver.tick(read(UNKNOWN))
            if driver.run.finished:
                break
        self.assertTrue(driver.run.finished)
        self.assertEqual(driver.run.outcome, "timeout")
        self.assertIn("No readable MENU page for 20s", driver.run.report())
        self.assertFalse(any(a.target == INCOME for a in driver.actions))
        self.assertEqual(sum(a.kind == "key" for a in driver.actions), 1)  # only the HOME Esc

    def test_unreadable_start_screen_gets_a_recovery_escape_after_the_grace(self):
        driver = Driver(self, read_only=False, recover_after=3.0, loading_timeout=60.0)

        def next_recovery(limit):
            for _ in range(limit):
                action = driver.tick(read(UNKNOWN))
                if action is not None:
                    return action
            return None

        action = next_recovery(40)
        self.assertEqual((action.kind, action.target, action.source), ("key", ESC, UNKNOWN))
        self.assertTrue(action.recovery)
        self.assertEqual(len(driver.actions), 1)
        # Another full grace period passes before any further recovery input.
        for _ in range(25):
            self.assertIsNone(driver.tick(read(UNKNOWN)))
        self.assertEqual(len(driver.actions), 1)
        action = next_recovery(10)
        self.assertEqual((action.kind, action.target), ("key", ESC))
        self.assertEqual(len(driver.actions), 2)
        # Once the main screen is readable the normal flow resumes.
        driver.assert_action(driver.stable(read(HOME)), "key", ESC, HOME)


if __name__ == "__main__":
    unittest.main()
