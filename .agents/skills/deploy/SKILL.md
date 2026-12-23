---
name: deploy
description: Commit completed repository changes, create the next annotated version tag, and push the commit and tag to the publishing remote. Use when the user asks to deploy, release, publish a version, create or push a release tag, run `deploy` for a stable release, or `deploy beta` for a beta prerelease that appends betaN to the current stable version number.
---

# Deploy

Use this workflow to turn validated local changes into one commit and one annotated version tag, then push both to the publishing remote. If the user explicitly requests a local-only deployment, stop after creating the local tag.

## Variants

- `deploy` or `deploy release`: create the next stable tag, such as `v0.16` after `v0.15` (or `v0.1.6` after a three-part `v0.1.5`).
- `deploy beta`: create a beta tag on the **same version number as the latest stable release**, appending `betaN`: after `v0.15` the first test build is `v0.15beta1`, the second `v0.15beta2`, and so on. Test builds never bump the base version number.

ok-spa's stable number is `vMAJOR.MINOR` (for example `v0.15`); three-part `vMAJOR.MINOR.PATCH` tags such as `v0.1.3` are still understood. The latest stable tag is the current base:

- A beta increments the highest `betaN` already tagged for that exact stable base; it does not start `.1` or reset to `beta1`.
- If the latest stable has no beta tags yet, start at `beta1`.
- Releasing a newer stable (computed by incrementing the last component of the latest stable) closes the previous base's beta line; the next beta starts from the new stable's number.
- Legacy hyphenated tags such as `v0.1.4-beta.1` are historical only and are ignored by the calculator.

If the user explicitly names a release version, use that requested tag (after confirming it is absent locally and remotely) instead of the calculator's suggestion.

Use `scripts/next_tag.py` to calculate tags; it ignores tags outside these formats.

## Workflow

1. Inspect the worktree with `git status --short --branch` and inspect the relevant diff.
   Do not include unrelated user changes in the deployment commit. If the intended commit contents are ambiguous, confirm them before staging.
2. Confirm the changes are ready to ship.
   Run appropriate focused tests or the repository's documented verification. If verification fails, stop before committing or tagging unless the user explicitly accepts the failure.
3. Read the most recent non-merge commit subject before composing the new message:

   ```powershell
   git log --no-merges -1 --format=%s
   ```

   Write a concise commit message describing the staged changes in the same natural language as that subject. For example, if the latest non-merge subject is Chinese, write the new subject in Chinese; if it is English, write it in English. Preserve a recognizable local style when practical.
4. Calculate the tag before committing, selecting `release` or `beta` from the user's command. Include the publishing remote when configured, typically `origin`, so local and published tag names are both considered without overwriting an existing local tag:

   ```powershell
   .\.venv\Scripts\python.exe .agents\skills\deploy\scripts\next_tag.py release --remote origin
   .\.venv\Scripts\python.exe .agents\skills\deploy\scripts\next_tag.py beta --remote origin
   ```

   If no repository `.venv` exists, run the script with available Python. If remote tag lookup fails, stop before creating a version tag rather than guessing from stale local tags.
5. Before committing a release, create `.github/release-notes/<calculated-tag>.md` with the user-facing changes in that release. Keep the shared download guide and QQ group link at the top of the file; do not copy the previous release's feature list. Add the new file to the intended files below. The tagged build fails when this file is missing or empty.
6. Stage only the intended files, inspect `git diff --cached`, then create the commit:

   ```powershell
   git add -- <intended-files>
   git diff --cached --stat
   git diff --cached
   git commit -m "<message in matching language>"
   ```

   Do not create an empty commit unless the user explicitly requests it.
7. Create an annotated tag on the newly created commit, matching this repository's existing tags:

   ```powershell
   git tag -a "<calculated-tag>" -m "<calculated-tag>"
   git show --no-patch --decorate HEAD
   ```

8. Push the commit and annotated tag to the publishing remote, typically `origin`, unless the user explicitly requested local-only operation:

   ```powershell
   git push origin HEAD "<calculated-tag>"
   ```

   Verify that the push succeeded before reporting the deployment complete.

9. Report the commit subject, tag, remote, and whether the push succeeded.

## Guardrails

- Never move or delete an existing tag as part of deployment; a published release's notes must instead be corrected on its existing GitHub Release.
- Never include merge commits when choosing the commit-message language.
- Never infer a successful release from a local tag alone; report push success separately from CI publishing.
- Do not push when the user explicitly requests a local-only commit or tag.
- Beta tags always append `betaN` to the latest stable tag (`v0.15` → `v0.15beta1`) and never receive a new version number of their own.
- The packaging workflow marks tags ending in `betaN` as GitHub Pre-release; stable tags remain the default update target.
