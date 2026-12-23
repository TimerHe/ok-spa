"""Remind PR authors when a referenced open issue will not be auto-closed.

Run by .github/workflows/issue_closing_reminder.yml on pull_request_target.
Uses only the standard library so it runs on ubuntu-latest without setup-python.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request

MARKER = "<!-- ok-spa-issue-closing-reminder -->"
API_URL = "https://api.github.com"

# GitHub resolves only these keywords in PR descriptions merged into the default branch:
# close/closes/closed, fix/fixes/fixed, resolve/resolves/resolved.
_CLOSING_RE = re.compile(
    r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+"
    r"(?:https?://github\.com/(?P<url_owner>[^/\s]+)/(?P<url_repo>[^/\s]+)/issues/(?P<url_num>\d+)"
    r"|(?:(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+))?#(?P<num>\d+))"
)
_MENTION_RE = re.compile(
    r"(?i)(?:(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+))?#(?P<num>\d+)\b"
    r"|https?://github\.com/(?P<url_owner>[^/\s]+)/(?P<url_repo>[^/\s]+)/issues/(?P<url_num>\d+)"
)


def _same_repo(owner: str | None, repo: str | None, want_owner: str, want_repo: str) -> bool:
    return (
        owner is not None
        and repo is not None
        and owner.lower() == want_owner.lower()
        and repo.lower() == want_repo.lower()
    )


def closing_issue_numbers(body: str, owner: str, repo: str) -> set[int]:
    """Issues GitHub will close automatically when this PR merges into the default branch."""
    found: set[int] = set()
    for match in _CLOSING_RE.finditer(body or ""):
        if match.group("url_num"):
            if _same_repo(match.group("url_owner"), match.group("url_repo"), owner, repo):
                found.add(int(match.group("url_num")))
        elif not match.group("owner") or _same_repo(
            match.group("owner"), match.group("repo"), owner, repo
        ):
            found.add(int(match.group("num")))
    return found


def mentioned_issue_numbers(body: str, owner: str, repo: str) -> set[int]:
    """Numbers referenced in this repository by #N, owner/repo#N or an issue URL."""
    found: set[int] = set()
    for match in _MENTION_RE.finditer(body or ""):
        if match.group("num"):
            if match.group("owner") and not _same_repo(
                match.group("owner"), match.group("repo"), owner, repo
            ):
                continue
            found.add(int(match.group("num")))
        elif _same_repo(match.group("url_owner"), match.group("url_repo"), owner, repo):
            found.add(int(match.group("url_num")))
    return found


def open_unclosed_issues(body, owner, repo, fetch_issue, pr_number=None) -> list[int]:
    """Referenced, still-open issues in this repository without a closing keyword."""
    closing = closing_issue_numbers(body, owner, repo)
    candidates = mentioned_issue_numbers(body, owner, repo) - closing
    if pr_number is not None:
        candidates.discard(int(pr_number))
    result: list[int] = []
    for number in sorted(candidates):
        issue = fetch_issue(number)
        if not issue or issue.get("state") != "open" or issue.get("pull_request"):
            continue
        result.append(number)
    return result


def reminder_body(numbers) -> str:
    issues = ", ".join(f"#{number}" for number in numbers)
    example = ", ".join(f"Closes #{number}" for number in numbers)
    return (
        f"{MARKER}\n"
        "### Issue 关联提醒\n\n"
        f"这个 PR 的描述引用了仍处于打开状态的 issue：{issues}，但没有使用 GitHub 的关闭关键词，"
        "合并后它们不会自动关闭。\n\n"
        f"如果本 PR 已完整解决，请编辑 PR 描述并把引用改成关闭关键词，例如：`{example}`"
        "（`Fixes`、`Resolves` 也可以；多个 issue 每个都要写完整关键词）。"
        "保存后本提醒会自动更新或消失。\n\n"
        "如果只是部分交付，请保留 `Part of #N` 并在合并后到对应 issue 里说明剩余工作。\n"
    )


class GitHubApi:
    """Tiny GitHub REST client (GET/POST/PATCH/DELETE)."""

    def __init__(self, token: str, api_url: str | None = None):
        self.token = token
        self.base = (api_url or API_URL).rstrip("/")

    def _request(self, method: str, path: str, payload=None):
        url = self.base + path if path.startswith("/") else path
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("Authorization", f"Bearer {self.token}")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_header("User-Agent", "ok-spa-issue-link-reminder")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as error:
            if method == "GET" and error.code == 404:
                return None
            detail = error.read().decode("utf-8", "replace")[:500]
            raise RuntimeError(
                f"GitHub API {method} {path} -> HTTP {error.code}: {detail}"
            ) from None

    def get(self, path: str):
        return self._request("GET", path)

    def post(self, path: str, payload: dict):
        return self._request("POST", path, payload)

    def patch(self, path: str, payload: dict):
        return self._request("PATCH", path, payload)

    def delete(self, path: str):
        return self._request("DELETE", path)


def _marker_comments(api, owner: str, repo: str, pr_number: int) -> list[dict]:
    found: list[dict] = []
    page = 1
    while True:
        batch = (
            api.get(
                f"/repos/{owner}/{repo}/issues/{pr_number}/comments"
                f"?per_page=100&page={page}"
            )
            or []
        )
        found.extend(comment for comment in batch if MARKER in (comment.get("body") or ""))
        if len(batch) < 100:
            break
        page += 1
    return found


def sync_reminder(api, owner: str, repo: str, pr_number: int, numbers) -> str:
    """Create, update, or delete the single bot reminder comment; return what happened."""
    existing = _marker_comments(api, owner, repo, pr_number)
    if not numbers:
        for comment in existing:
            api.delete(f"/repos/{owner}/{repo}/issues/comments/{comment['id']}")
        return "deleted" if existing else "none"
    body = reminder_body(numbers)
    if existing:
        keep = existing[0]
        if keep.get("body") != body:
            api.patch(
                f"/repos/{owner}/{repo}/issues/comments/{keep['id']}",
                {"body": body},
            )
        for extra in existing[1:]:
            api.delete(f"/repos/{owner}/{repo}/issues/comments/{extra['id']}")
        return "updated"
    api.post(f"/repos/{owner}/{repo}/issues/{pr_number}/comments", {"body": body})
    return "created"


def run(event: dict, api, owner: str, repo: str) -> int:
    pr = event.get("pull_request") or {}
    if pr.get("state") != "open" or pr.get("draft"):
        print("PR is closed, merged, or draft; skipping.")
        return 0
    number = pr.get("number")
    if not isinstance(number, int):
        print("No pull request number in the event; skipping.")
        return 0
    repo_info = api.get(f"/repos/{owner}/{repo}") or {}
    default_branch = repo_info.get("default_branch") or "main"
    if (pr.get("base") or {}).get("ref") != default_branch:
        print("PR does not target the default branch; GitHub ignores closing keywords there.")
        return 0
    numbers = open_unclosed_issues(
        pr.get("body") or "",
        owner,
        repo,
        lambda n: api.get(f"/repos/{owner}/{repo}/issues/{n}"),
        pr_number=number,
    )
    outcome = sync_reminder(api, owner, repo, number, numbers)
    print(
        f"PR #{number}: open referenced issues without a closing keyword: "
        f"{numbers or 'none'}; reminder {outcome}."
    )
    return 0


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    slug = os.environ.get("GITHUB_REPOSITORY", "").strip()
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not token or "/" not in slug or not event_path:
        print(
            "GITHUB_TOKEN, GITHUB_REPOSITORY and GITHUB_EVENT_PATH are required.",
            file=sys.stderr,
        )
        return 2
    with open(event_path, encoding="utf-8") as handle:
        event = json.load(handle)
    owner, repo = slug.split("/", 1)
    api = GitHubApi(token, os.environ.get("GITHUB_API_URL"))
    return run(event, api, owner, repo)


if __name__ == "__main__":
    raise SystemExit(main())
