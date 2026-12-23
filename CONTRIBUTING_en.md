# Contributing

[简体中文](CONTRIBUTING.md)

Thank you for helping improve ok-spa. Whether you report a problem, improve the documentation, fix a task, or submit code, please read these guidelines first. This project is licensed under [AGPL-3.0-or-later](LICENSE).

## Discuss first, avoid duplicates

- Check the [documentation and FAQ](https://yibotvt.github.io/en/docs/faq/) for usage questions. Use the matching Issue form for bug reports and feature requests.
- Search existing Issues and PRs before opening a new one. For a substantial change, consider opening an Issue or Draft PR to explain the goal and approach before implementation.
- Keep each PR focused on one topic. Report or submit unrelated changes separately rather than mixing in broad formatting or refactoring.
- Branch from the latest `main` and use a descriptive branch name such as `fix/cardgame-...`, `feat/ui-...`, or `docs/...`. Keep commits understandable.

## Maintainer task cards and claiming

- Maintainers may open well-scoped, independently deliverable work as a task-card Issue using the “维护任务卡 / Maintainer Task” form. Task cards carry the `任务` (task) and `可领取` (claimable) labels; the body records the priority, and maintainers add the matching `p0`, `p1`, or `p2` label. Regular bugs and feature requests still use their own forms and do not need a task card.
- To claim a card, comment “认领” (claim) and state your expected first deliverable, such as “offline recognition and unit tests first”. If you cannot continue or need to pause, leave a comment so someone else can take over. There is no fixed claim deadline; maintainers adjust based on actual progress.
- For a new feature without a task card, open a feature-request Issue first. Small fixes such as typos or broken links can go straight to a PR.
- Keep each PR focused on one topic. Write `Closes #N` when the card is complete, or `Part of #N` for partial delivery, and use the PR template to report the checks actually run, the evidence boundary, and what remains uncovered. Note that only `Closes` / `Fixes` / `Resolves #N` auto-closes the issue when the PR is merged into the default branch; `Part of #N` or a plain `#N` mention does not, so do not use `Part of` for a complete delivery. Repeat the full keyword for each issue (for example `Closes #12, closes #13`). If a closing keyword is missing, a reminder workflow comments on the PR; see the [development documentation](docs/en/development.md#issue-links-and-auto-closing). Keep offline tests and live-game verification separate; use the built-in MCP for real-game observation, test runs, and status queries as described in the [development documentation](docs/en/development.md).
- Do not upload unmasked logs, full-frame screenshots, or recordings to task cards or PRs. When contributing recognition templates, follow the 16:9 sample and asset source/licensing rules in [AGENTS.md](AGENTS.md).

## Issues and PRs

- For bugs, include the version, affected task or area, reproduction steps, and actual/expected behavior. For recognition or connection issues, also include relevant environment details such as the Windows version, game resolution and aspect ratio, and capture method. Upload logs or screenshots through the Issue form only after manually masking private information.
- For feature requests, explain the use case and pain point first; interaction ideas, configuration options, or alternatives are welcome as optional details. Check the documented scope and risks before submitting.
- PR titles may use conventional prefixes such as `fix(cardgame): ...`, `feat(ui): ...`, and `docs: ...`; these are recommendations, not enforced checks. Complete the PR template and describe the reason for the change, what was verified, and what remains uncovered.

## Review requirements

- **ok-script framework first (mandatory)**: reviewers first check that a change reuses ok-script's public capabilities (the `BaseTask` / `TriggerTask` lifecycle and scheduling, `TaskExecutor`, task configuration, capture and frame sources, OCR, template matching, keyboard/mouse input, waiting and polling, stop and focus handling, notifications, i18n, and UI extension points) and existing project-wide wrappers such as `ForegroundSession` and `src/compat/ok_script` before adding anything new. The following are blocking:
  - reimplementing a capability ok-script already provides, or building a parallel scheduling, polling, state-machine, input, recognition, or configuration mechanism in a task or elsewhere in the repository;
  - bypassing the framework's public interfaces, operating on low-level devices directly, or using monkeypatches or private framework members to get around framework checks;
  - adding or expanding an adapter to ok-script private interfaces without a verified framework limitation in the PR (the exact version and the missing public API, extension point, or behavioural evidence) and impact scope, or without keeping it inside an existing compatibility entry point such as `src/compat/ok_script` and adding contract guards or regression tests.
- If a project-level adapter or extension is genuinely required because no public framework capability fits, the PR should explain why no public extension point works, whether the capability has been requested upstream, and when the temporary adapter can be removed. "The framework is awkward" or an undocumented claim is not enough.
- These requirements apply to new and modified code. Existing code with the same problem noticed during review may be recorded as follow-up work and does not have to be refactored in the same PR.

## Development and testing

See the [README](README_en.md#run-from-source) and [development documentation](docs/en/development.md) for environment setup and launch steps. With the project `.venv` activated, run the existing checks together with:

```powershell
.\.venv\Scripts\python.exe tools\check.py
```

Before submitting, run the checks relevant to your change and report the results accurately:

- **Automated tests**: unit tests must run offline, using real screenshots from `tests/images/` with mocks. Do not send real keyboard or mouse input to the game from unittest.
- **Live game verification**: use the project's built-in MCP for real-game observation, test runs, and status queries as described in the [development documentation](docs/en/development.md). Offline mocks are not a substitute for real-game results.
- **Internationalization and docs**: when changing user-visible text, task configuration, or behavior, update both `i18n/zh_CN` and `i18n/en_US` (regenerate `.mo` files) and the relevant Chinese and English documentation.
- **PR description**: list the commands actually run, their results, and the verification environment. Explicitly disclose missing live-game validation or remaining coverage gaps. Include actual screenshots for user-visible interface changes.

`tools/check.py` runs unit tests, the i18n check (when the helper script is present), and `mkdocs build --strict` in sequence, stopping at the first failure. If you only changed content that does not need those checks, state which checks you actually ran in the PR.

## Privacy and repository hygiene

- Do not commit `.venv/`, `cache/`, `logs/`, `configs/`, `screenshots/`, `site/`, personal configuration, local environment files, or secrets.
- Never include MCP tokens, account credentials, Webhook URLs, or other secrets in Issues, PRs, logs, or screenshots. Manually review and mask UID, character names, chat contents, personal paths, and other private information before uploading. Existing partial masking does not guarantee complete redaction.
- Contribute only code and assets you have the right to submit. When including third-party material, state its source and license and ensure it is compatible with AGPL-3.0-or-later.

For day-to-day discussion, join the QQ group: 230128311. By contributing, you agree to license your contribution under [AGPL-3.0-or-later](LICENSE).
