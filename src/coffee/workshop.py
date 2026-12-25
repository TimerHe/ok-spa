"""Action-point budget for the daily-embedded Coffee Workshop run.

The Coffee Workshop engine only claims while action points (空闲行程) cover
another 20-point claim.  Reading the balance from the live frame and capping
the number of claims keeps the configured reserve untouched.  The reader uses
the same top-right ``N/300`` balance display as the card-game claim runner.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import uuid

import cv2
import numpy as np

from src.activity_nav import NavigationError, ensure_ready
from src.claim_budget import ClaimBudget
from src.coffee import vision
from src.coffee.adapter import CoffeeSession
from src.coffee.engine import CoffeeEngine, CoffeeExit, CoffeeReserveReached
from src.daily_rewards import DailyRewardsRunner, TaskRewardsSession
from src.task_control import is_task_cancel, task_is_disabled

COFFEE_ACTION_POINTS_MAX = 300
COFFEE_ACTION_POINT_COST = 20
COFFEE_RESERVED_KEY = "Coffee Reserved Action Points"
COFFEE_RESERVED_DEFAULT = 0
COFFEE_RESERVED_MIN = 0
COFFEE_RESERVED_MAX = 300
COFFEE_MAX_CLAIMS = 99
_COFFEE_LEDGER_GROUP = "coffee"
# 1920x1080 reference frame: the activity header shows 空闲行程 as "N/300".
ACTION_POINTS_REGION = (1650, 10, 1900, 110)
# The tiny header text splits "N/" from "300" when read at native size.
ACTION_POINTS_OCR_SCALE = 2
_MENU_TIMEOUT = 20.0
# Reward page 跳过并退出 and receipt page 退出 (1920x1080 reference pixels).
_REWARD_SKIP = (621, 989)
_RECEIPT_EXIT = (703, 989)
# 「结束经营」 confirmation dialog shown after 跳过并退出.
_END_RUN_CONFIRM = (1131, 640)


def parse_action_points(words):
    """Return the unique N/300 reading, or None when absent or ambiguous."""
    values = set()
    for raw in words:
        text = re.sub(r"\s+", "", str(raw)).replace("／", "/")
        for match in re.finditer(r"(?<!\d)(\d{1,3})/300(?!\d)", text):
            value = int(match.group(1))
            if 0 <= value <= COFFEE_ACTION_POINTS_MAX:
                values.add(value)
    return next(iter(values)) if len(values) == 1 else None


def read_action_points(task, frame):
    """OCR the top-right action-point balance from a 1920x1080 frame."""
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return None
    if frame.shape[:2] != (1080, 1920) or frame.shape[2] < 3:
        return None
    left, top, right, bottom = ACTION_POINTS_REGION
    crop = np.ascontiguousarray(frame[top:bottom, left:right, :3])
    crop = cv2.resize(
        crop, None, fx=ACTION_POINTS_OCR_SCALE, fy=ACTION_POINTS_OCR_SCALE,
        interpolation=cv2.INTER_CUBIC,
    )
    boxes = task.ocr(frame=crop, threshold=0.75, log=False, screenshot=False) or ()
    return parse_action_points(
        getattr(box, "text", str(box)) for box in boxes
    )


@dataclass
class CoffeeWorkshopReport:
    outcome: str = "failed"      # completed | skipped | failed | stopped
    reason: str = ""
    claims: int = 0
    planned_claims: int = 0
    action_points_before: int | None = None
    action_points_after: int | None = None
    returned_home: bool = False
    cost: int = COFFEE_ACTION_POINT_COST

    def text(self):
        lines = [self.reason] if self.reason else []
        if self.outcome == "completed":
            lines.append(
                f"Coffee Workshop · verified claims: {self.claims}/{self.planned_claims}; "
                f"{self.cost} action points each."
            )
        if self.action_points_before is not None:
            after = ("?" if self.action_points_after is None else str(self.action_points_after))
            lines.append(
                f"Action points: {self.action_points_before} -> {after}; "
                f"returned to world HUD: {'yes' if self.returned_home else 'no'}."
            )
        return "\n".join(lines) or self.outcome


class CoffeeWorkshopRunner:
    """Run the Coffee Workshop quick-clear loop under an action-point reserve."""

    def __init__(self, task, reserve=COFFEE_RESERVED_DEFAULT):
        if type(reserve) is not int or not COFFEE_RESERVED_MIN <= reserve <= COFFEE_RESERVED_MAX:
            raise ValueError("Coffee reserve must be an integer from 0 to 300")
        self.task = task
        self.reserve = reserve

    def _wait_menu(self, session):
        deadline = session.now() + _MENU_TIMEOUT
        while session.now() < deadline:
            frame = session.screen()
            if vision.match(frame, "daily") > 0.79 or vision.match(frame, "peak") > 0.85:
                return frame
            session.sleep(0.25)
        return None

    def _read_initial_points(self, session, frame):
        for attempt in range(4):
            points = read_action_points(self.task, frame)
            if points is not None:
                return points
            if attempt < 3:
                session.sleep(0.25)
                frame = session.screen()
        return None
    def _new_budget(self, limit):
        task_name = self.task.name if isinstance(getattr(self.task, "name", None), str) else "Coffee Workshop"
        return ClaimBudget(
            task_name, limit, CoffeeExit, group=_COFFEE_LEDGER_GROUP,
            detail={"source": "coffee_action_points", "run_id": uuid.uuid4().hex},
        )

    def _return_home(self, session, frame, report):
        """Leave the reward/list page and confirm the open-world HUD."""
        helper = DailyRewardsRunner(TaskRewardsSession(self.task))
        left = False
        if vision.match(frame, "claim3") > 0.75 and vision.match(frame, "skip3") > 0.75:
            # Reward page: leave with 跳过并退出 without claiming anything.
            session.click(*_REWARD_SKIP)
            session.sleep(0.8)
            frame = session.screen()
            left = True
        elif (vision.match(frame, "exit") > 0.8
              and vision.match(frame, "again") > 0.78):
            session.click(*_RECEIPT_EXIT)
            session.sleep(0.6)
            frame = session.screen()
            left = True
        if left:
            # 跳过并退出 asks to confirm ending the workshop before leaving.
            for _ in range(10):
                if task_is_disabled(self.task):
                    break
                if vision.match(frame, "endrun") > 0.8:
                    session.click(*_END_RUN_CONFIRM)
                    session.sleep(0.8)
                    break
                if helper._is_world(frame):
                    break
                session.sleep(0.25)
                frame = session.screen()
        report.returned_home = bool(helper._home())
        return report.returned_home

    def _run_with_reward_guard(self, session, report):
        """Fallback when the menu balance is unreadable: read it at the reward page."""
        report.planned_claims = min(
            COFFEE_MAX_CLAIMS,
            (COFFEE_ACTION_POINTS_MAX - self.reserve) // COFFEE_ACTION_POINT_COST,
        )
        budget = self._new_budget(report.planned_claims)
        budget.preflight()
        engine = CoffeeEngine(session)
        engine.claim_budget = budget

        def guard(frame, state):
            current = read_action_points(self.task, frame)
            if current is None:
                return "未能读取账号行动值（空闲行程），已停止领取。"
            if report.action_points_before is None:
                report.action_points_before = current
            if current < COFFEE_ACTION_POINT_COST:
                report.action_points_after = current
                return (
                    f"当前行动值 {current}，低于单次咖啡消耗 {COFFEE_ACTION_POINT_COST}；"
                    "无需继续，未领取。"
                )
            if current - COFFEE_ACTION_POINT_COST < self.reserve:
                report.action_points_after = current
                return (
                    f"当前行动值 {current}，至少保留 {self.reserve}，"
                    f"领取一次需要 {COFFEE_ACTION_POINT_COST}；无需继续，未领取。"
                )
            return None

        engine.claim_guard = guard
        try:
            engine.run("Fast")
        except CoffeeReserveReached as exc:
            report.claims = budget.confirmed
            if not report.claims:
                report.outcome = "skipped"
                report.reason = str(exc)
                if report.reason.startswith("未能读取"):
                    report.outcome = "failed"
                return report
            report.planned_claims = report.claims
            report.outcome = "completed"
            report.reason = f"咖啡工坊速刷完成：领取 {report.claims} 次；{exc}"
            return report
        except CoffeeExit as exc:
            report.claims = budget.confirmed
            message = budget.with_pending(str(exc))
            if task_is_disabled(self.task) or is_task_cancel(exc):
                report.outcome = "stopped"
                report.reason = message
            else:
                report.outcome = "failed"
                report.reason = message
            return report
        except Exception as exc:
            report.claims = budget.confirmed
            if is_task_cancel(exc) or task_is_disabled(self.task):
                report.outcome = "stopped"
                report.reason = "咖啡工坊已停止。"
                return report
            report.outcome = "failed"
            report.reason = budget.with_pending(
                f"咖啡工坊在 {type(exc).__name__} 后停止；请检查游戏画面。"
            )
            return report
        budget.check_complete()
        report.claims = budget.confirmed
        report.outcome = "completed"
        report.planned_claims = report.claims
        report.reason = (
            f"咖啡工坊速刷完成：领取 {report.claims} 次，"
            f"每次消耗 {COFFEE_ACTION_POINT_COST} 行动值。"
        )
        return report

    def run(self):
        report = CoffeeWorkshopReport()
        session = CoffeeSession(self.task)
        budget = None
        try:
            ensure_ready("coffee", session)
            frame = self._wait_menu(session)
            if frame is None:
                report.reason = "未确认咖啡工坊营业列表，已停止，未领取。"
                return report
            points = self._read_initial_points(session, frame)
            report.action_points_before = points
            if points is None:
                return self._run_with_reward_guard(session, report)
            if points < COFFEE_ACTION_POINT_COST:
                report.outcome = "skipped"
                report.reason = (
                    f"当前行动值 {points}，低于单次咖啡消耗 {COFFEE_ACTION_POINT_COST}；"
                    "无需继续，未领取。"
                )
                return report
            if points - COFFEE_ACTION_POINT_COST < self.reserve:
                report.outcome = "skipped"
                report.reason = (
                    f"当前行动值 {points}，至少保留 {self.reserve}，"
                    f"领取一次需要 {COFFEE_ACTION_POINT_COST}；无需继续，未领取。"
                )
                return report
            report.planned_claims = min(
                COFFEE_MAX_CLAIMS,
                (points - self.reserve) // COFFEE_ACTION_POINT_COST,
            )
            budget = self._new_budget(report.planned_claims)
            budget.preflight()
            engine = CoffeeEngine(session)
            engine.claim_budget = budget
            engine.run("Fast")
            budget.check_complete()
            report.claims = budget.confirmed
            report.outcome = "completed"
            report.reason = (
                f"咖啡工坊速刷完成：领取 {report.claims}/{report.planned_claims} 次，"
                f"每次消耗 {COFFEE_ACTION_POINT_COST} 行动值。"
            )
            try:
                report.action_points_after = read_action_points(
                    self.task, session.screen()
                )
            except CoffeeExit:
                report.action_points_after = None
            return report
        except NavigationError as exc:
            report.outcome = "failed"
            report.reason = budget.with_pending(str(exc)) if budget else str(exc)
            return report
        except CoffeeExit as exc:
            if budget is not None:
                report.claims = budget.confirmed
            message = budget.with_pending(str(exc)) if budget else str(exc)
            if task_is_disabled(self.task) or is_task_cancel(exc):
                report.outcome = "stopped"
                report.reason = message
            else:
                report.outcome = "failed"
                report.reason = message
            return report
        except Exception as exc:
            if budget is not None:
                report.claims = budget.confirmed
            if is_task_cancel(exc) or task_is_disabled(self.task):
                report.outcome = "stopped"
                report.reason = "咖啡工坊已停止。"
                return report
            message = (
                f"咖啡工坊在 {type(exc).__name__} 后停止；请检查游戏画面。"
            )
            report.outcome = "failed"
            report.reason = budget.with_pending(message) if budget else message
            return report
        finally:
            if report.outcome != "stopped":
                try:
                    current = session.screen()
                    if report.outcome == "completed" and report.action_points_after is None:
                        report.action_points_after = read_action_points(self.task, current)
                    self._return_home(session, current, report)
                except CoffeeExit as exc:
                    report.returned_home = False
                    if task_is_disabled(self.task) or is_task_cancel(exc):
                        report.outcome = "stopped"
                        report.reason = "咖啡工坊已停止。"
                except Exception as exc:
                    report.returned_home = False
                    if is_task_cancel(exc) or task_is_disabled(self.task):
                        report.outcome = "stopped"
                        report.reason = "咖啡工坊已停止。"
                    else:
                        note = f"返回主界面时发生 {type(exc).__name__}。"
                        report.reason = f"{report.reason} {note}".strip()
            close_session = getattr(session, "close", None)
            if callable(close_session):
                close_session()
            if budget is not None and report.claims < budget.confirmed:
                report.claims = budget.confirmed
