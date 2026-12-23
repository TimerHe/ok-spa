import ast
import unittest
from pathlib import Path
import tomllib

import yaml


ROOT = Path(__file__).resolve().parents[1]


def pinned_action(value):
    """Return (action, revision) for a workflow `uses:` value.

    A revision is either a readable tag (`v2`) or a 40/64 character commit SHA
    whose tag the workflow records in a trailing comment.
    """
    action, _, revision = value.partition("@")
    return action.strip(), revision.strip()


def action_uses(workflow_text, action):
    """Every `uses:` entry for one action, with its original workflow line."""
    lines = []
    for raw in workflow_text.splitlines():
        line = raw.strip()
        if line.startswith("#"):
            continue
        if not line.startswith("uses:"):
            continue
        value = line[len("uses:"):].split(" #", 1)[0].strip()
        found, revision = pinned_action(value)
        if found == action:
            lines.append((revision, raw))
    return lines


class TestReleasePackaging(unittest.TestCase):
    def test_profiles_use_the_release_git_repository(self):
        config = yaml.safe_load((ROOT / "pyappify.yml").read_text(encoding="utf-8"))
        self.assertEqual(config["name"], "ok-spa")
        self.assertTrue(config["profiles"])

        for profile in config["profiles"]:
            with self.subTest(profile=profile["name"]):
                sources = profile["update"]["sources"]
                self.assertEqual(
                    sources,
                    [
                        {"type": "github", "repo": "yiboTvT/ok-spa"},
                        {"type": "mirrorchyan", "rid": "yiboTvT_ok-spa", "os": "win"},
                    ],
                )
                github_sources = [
                    source
                    for source in sources
                    if source["type"] == "github"
                ]
                self.assertTrue(github_sources)
                for source in github_sources:
                    self.assertEqual(
                        profile.get("git_url", "").lower(),
                        f"https://github.com/{source['repo']}.git".lower(),
                        "The launcher and in-app update checks must use the same "
                        "Git repository as the published update packages.",
                    )

    def test_build_action_does_not_force_a_local_snapshot(self):
        workflow = yaml.load(
            (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        build = next(
            step
            for step in workflow["jobs"]["build"]["steps"]
            if step.get("id") == "build-app"
        )
        self.assertEqual(build["with"].get("use_git_url"), "true")
        self.assertEqual(build["with"].get("package_update"), "true")
        self.assertEqual(
            build["uses"],
            "ok-oldking/pyappify-action@b5cdc88a19d855e43e60810f1d93e1638f991323",
        )
        self.assertEqual(build["with"].get("version"), "v2.0.1")
        self.assertEqual(build["with"].get("build_setup"), "true")
        self.assertEqual(workflow["permissions"].get("actions"), "write")

        steps = workflow["jobs"]["build"]["steps"]
        build_index = next(i for i, step in enumerate(steps) if step.get("id") == "build-app")
        verify_index = next(
            i for i, step in enumerate(steps) if step.get("run") == "python test_http_setup.py pyappify_dist"
        )
        self.assertGreater(verify_index, build_index)

    def test_mirrorchyan_is_enabled_in_the_builtin_updater(self):
        config = ast.parse((ROOT / "src" / "config.py").read_text(encoding="utf-8"))
        rid_values = [
            ast.literal_eval(value)
            for node in ast.walk(config)
            if isinstance(node, ast.Dict)
            for key, value in zip(node.keys, node.values)
            if isinstance(key, ast.Constant) and key.value == "mirrorchyan_rid"
        ]
        self.assertEqual(rid_values, ["yiboTvT_ok-spa"])

        workflow = yaml.load(
            (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        steps = workflow["jobs"]["build"]["steps"]
        raw_workflow = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        release_uses = action_uses(raw_workflow, "softprops/action-gh-release")
        self.assertEqual(len(release_uses), 1, release_uses)
        revision, raw_line = release_uses[0]
        if revision != "v2":
            self.assertRegex(revision, r"^[0-9a-f]{40}$")
            self.assertIn("# v2", raw_line)
        release_index = next(
            i for i, step in enumerate(steps) if step.get("uses") == "softprops/action-gh-release@" + revision
        )
        trigger_index = next(
            i for i, step in enumerate(steps) if step.get("name") == "Trigger MirrorChyanUploading"
        )
        self.assertGreater(trigger_index, release_index)

        release = steps[release_index]
        self.assertNotIn("body", release["with"])
        self.assertEqual(
            release["with"].get("body_path"),
            ".github/release-notes/${{ github.ref_name }}.md",
        )
        self.assertEqual(release["with"].get("generate_release_notes"), "false")
        check_notes_index = next(
            i for i, step in enumerate(steps) if step.get("name") == "Check release notes"
        )
        build_index = next(i for i, step in enumerate(steps) if step.get("id") == "build-app")
        self.assertLess(check_notes_index, build_index)

        mirror_line = (
            "[已有 Mirror酱 CDK？前往 Mirror 酱 高速下载]"
            "(https://mirrorchyan.com/zh/projects?rid=yiboTvT_ok-spa&source=ok-spa-release)"
        )
        notes_files = sorted((ROOT / ".github" / "release-notes").glob("v*.md"))
        self.assertTrue(notes_files)
        for notes_file in notes_files:
            with self.subTest(notes=notes_file.name):
                body = notes_file.read_text(encoding="utf-8")
                body_lines = [line for line in body.splitlines() if line.strip()]
                guide_start = next(
                    i for i, line in enumerate(body_lines) if line.startswith("> **下载指引**")
                )
                guide_lines = []
                for line in body_lines[guide_start:]:
                    if not line.startswith(">"):
                        break
                    guide_lines.append(line.removeprefix("> "))
                qq_index = next(
                    i for i, line in enumerate(guide_lines) if line.startswith("交流 QQ 群：")
                )
                self.assertEqual(guide_lines[qq_index + 1:], [mirror_line])
                self.assertNotEqual(body_lines[-1], mirror_line)
                self.assertTrue(any(line.startswith("#") for line in body_lines if not line.startswith(">")))
                for stale in ("Allow Offline-Verified Actions", "离线证据", "验证等级", "离线验证放行", "开启放行"):
                    self.assertNotIn(stale, body)

        v1_0_2 = (ROOT / ".github" / "release-notes" / "v1.0.2.md").read_text(encoding="utf-8")
        self.assertIn("抽卡分析", v1_0_2)
        self.assertIn("测试版更新", v1_0_2)
        for previous_only in ("红藤秘弈 · 自动续局", "城市地产", "离线游戏数据校验"):
            self.assertNotIn(previous_only, v1_0_2)
        trigger = steps[trigger_index]
        self.assertEqual(trigger["if"], "github.repository_owner == 'yiboTvT'")
        self.assertIn('mirrorchyan.yml -f tag="$RELEASE_TAG"', trigger["run"])
        self.assertIn('mirrorchyan_release_note.yml -f tag="$RELEASE_TAG"', trigger["run"])

    def test_mirrorchyan_uploads_the_recommended_installer_and_update_zip(self):
        workflow = yaml.load(
            (ROOT / ".github" / "workflows" / "mirrorchyan.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        job = workflow["jobs"]["mirrorchyan"]
        uploads = job["strategy"]["matrix"]["include"]
        self.assertEqual(
            [(entry["os"], entry["arch"], entry["filename"]) for entry in uploads],
            [
                ("win", "x64", "ok-spa-win32-Global-setup-*-http-update.exe"),
                ("win", "", "ok-spa-win32-Global-full-*.zip"),
            ],
        )
        upload = next(step for step in job["steps"] if step.get("uses") == "MirrorChyan/uploading-action@v1")
        self.assertEqual(upload["with"]["mirrorchyan_rid"], "yiboTvT_ok-spa")
        self.assertEqual(upload["with"]["owner"], "yiboTvT")
        self.assertEqual(upload["with"]["repo"], "ok-spa")
        self.assertEqual(upload["with"]["filename"], "${{ matrix.filename }}")
        self.assertEqual(upload["with"]["os"], "${{ matrix.os }}")
        self.assertEqual(upload["with"]["arch"], "${{ matrix.arch }}")

    def test_http_update_toolchain_is_pinned(self):
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        for line in (
            "ok-script[adb,default,ocr,qt]==3.0.31",
            "pyappify[standalone]==1.0.30",
            "websockets==17.4",
        ):
            self.assertIn(line, requirements)
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        qt = project["project"]["optional-dependencies"]["qt"]
        self.assertIn("ok-script[adb,default,ocr,qt]==3.0.31", qt)
        self.assertIn("pyappify[standalone]==1.0.30", qt)

        verifier = (ROOT / "test_http_setup.py").read_text(encoding="utf-8")
        self.assertIn('NAME = "ok-spa"', verifier)
        self.assertIn('verify(Path(sys.argv[1]).resolve(), "Global")', verifier)


if __name__ == "__main__":
    unittest.main()
