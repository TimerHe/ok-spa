"""Tests for tools/issue_link_reminder.py (PR closing-keyword reminder)."""
from __future__ import annotations

import unittest

from tools import issue_link_reminder as reminder

OWNER = "yiboTvT"
REPO = "ok-spa"


class IssueLinkReminderParseTests(unittest.TestCase):
    def test_all_supported_closing_keywords(self):
        body = (
            "Closes #1\nclose #2\nclosed #3\n"
            "Fixes #4\nfix #5\nfixed: #6\n"
            "Resolves #7\nresolve #8\nresolved #9"
        )
        self.assertEqual(
            reminder.closing_issue_numbers(body, OWNER, REPO),
            set(range(1, 10)),
        )

    def test_multiple_issues_need_full_syntax(self):
        self.assertEqual(
            reminder.closing_issue_numbers("Resolves #10, resolves #123", OWNER, REPO),
            {10, 123},
        )
        # GitHub does not apply the keyword to a bare trailing number.
        self.assertEqual(
            reminder.closing_issue_numbers("Closes #10, #123", OWNER, REPO),
            {10},
        )

    def test_part_of_and_plain_mentions_are_not_closing(self):
        body = "Related issue: Part of #12\nSee #13 and #14.\nWe will fix this later."
        self.assertEqual(reminder.closing_issue_numbers(body, OWNER, REPO), set())
        self.assertEqual(
            reminder.mentioned_issue_numbers(body, OWNER, REPO),
            {12, 13, 14},
        )

    def test_keyword_inside_word_is_ignored(self):
        self.assertEqual(
            reminder.closing_issue_numbers("prefix #1, suffix #2, unfixed #3", OWNER, REPO),
            set(),
        )

    def test_repository_qualified_references(self):
        body = (
            "Closes yiboTvT/ok-spa#20\n"
            "Fixes other/repo#21\n"
            "Resolves https://github.com/yiboTvT/ok-spa/issues/22\n"
            "Close https://github.com/other/repo/issues/23\n"
        )
        self.assertEqual(reminder.closing_issue_numbers(body, OWNER, REPO), {20, 22})
        mentions = reminder.mentioned_issue_numbers(
            "Related: other/repo#21, yiboTvT/ok-spa#20, "
            "https://github.com/yiboTvT/ok-spa/issues/22, "
            "https://github.com/other/repo/issues/23, yiboTvT/other#24",
            OWNER,
            REPO,
        )
        self.assertEqual(mentions, {20, 22})

    def test_code_file_anchor_is_not_an_issue(self):
        self.assertEqual(
            reminder.mentioned_issue_numbers("See tests/TestX.py#L12 and docs/development.md#1", OWNER, REPO),
            set(),
        )

    def test_open_unclosed_issues_filters_closed_prs_and_closing_keywords(self):
        issues = {
            12: {"state": "open"},
            13: {"state": "closed"},
            51: {"state": "open", "pull_request": {"url": "x"}},
            6: {"state": "open"},
        }
        body = "Part of #12, fixes #6. Related to #13 and PR #51. See also tests/X.py#L12."
        result = reminder.open_unclosed_issues(
            body, OWNER, REPO, issues.get, pr_number=60
        )
        self.assertEqual(result, [12])  # #6 is closed by keyword, #13 is closed, #51 is a PR

    def test_open_unclosed_issues_returns_sorted_open_ones(self):
        issues = {12: {"state": "open"}, 45: {"state": "open"}, 99: None}
        result = reminder.open_unclosed_issues(
            "Related issue: Part of #45 and #12 and #99",
            OWNER,
            REPO,
            issues.get,
            pr_number=60,
        )
        self.assertEqual(result, [12, 45])

    def test_reminder_body_names_issues_and_examples(self):
        body = reminder.reminder_body([12, 45])
        self.assertTrue(body.startswith(reminder.MARKER))
        self.assertIn("#12, #45", body)
        self.assertIn("Closes #12, Closes #45", body)
        self.assertIn("不会自动关闭", body)


class _FakeApi:
    def __init__(self, comments=None):
        self.comments = list(comments or [])
        self.calls = []
        self._next_id = 900

    def get(self, path):
        self.calls.append(("GET", path))
        if "/issues/" in path and path.split("/issues/")[1].split("/")[0].isdigit() and path.endswith("/comments?per_page=100&page=1"):
            return [dict(comment) for comment in self.comments]
        return []

    def post(self, path, payload):
        self.calls.append(("POST", path, payload))
        self._next_id += 1
        self.comments.append({"id": self._next_id, "body": payload["body"]})
        return {"id": self._next_id}

    def patch(self, path, payload):
        self.calls.append(("PATCH", path, payload))
        return {}

    def delete(self, path):
        self.calls.append(("DELETE", path))
        return None


class IssueLinkReminderSyncTests(unittest.TestCase):
    def test_creates_one_comment(self):
        api = _FakeApi()
        outcome = reminder.sync_reminder(api, OWNER, REPO, 60, [12])
        self.assertEqual(outcome, "created")
        posts = [call for call in api.calls if call[0] == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertIn("Closes #12", posts[0][2]["body"])

    def test_updates_existing_comment_in_place(self):
        old = reminder.reminder_body([12])
        api = _FakeApi([{"id": 1, "body": old}, {"id": 2, "body": "unrelated"}])
        outcome = reminder.sync_reminder(api, OWNER, REPO, 60, [12, 45])
        self.assertEqual(outcome, "updated")
        patches = [call for call in api.calls if call[0] == "PATCH"]
        self.assertEqual(len(patches), 1)
        self.assertIn("Closes #45", patches[0][2]["body"])
        self.assertFalse([call for call in api.calls if call[0] == "POST"])

    def test_removes_comment_when_no_issues_remain(self):
        api = _FakeApi([{"id": 1, "body": reminder.MARKER + " old"}])
        outcome = reminder.sync_reminder(api, OWNER, REPO, 60, [])
        self.assertEqual(outcome, "deleted")
        deletes = [call for call in api.calls if call[0] == "DELETE"]
        self.assertEqual(deletes[0][1], f"/repos/{OWNER}/{REPO}/issues/comments/1")

    def test_no_issue_no_comment_no_calls_beyond_listing(self):
        api = _FakeApi()
        outcome = reminder.sync_reminder(api, OWNER, REPO, 60, [])
        self.assertEqual(outcome, "none")
        self.assertEqual([call[0] for call in api.calls], ["GET"])


if __name__ == "__main__":
    unittest.main()
