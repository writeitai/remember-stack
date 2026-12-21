"""Exercise CI classification against actual Git merge trees."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

SCRIPT = Path(__file__).with_name("changed-scope.sh").resolve()
FLAGS = set(
    "python workers surfaces adapters compose arm64 compatibility typescript website examples".split()
)


class ChangedScopeTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name)
        self.git("init", "--initial-branch=main")
        for key, value in {
            "user.email": "ci@example.com",
            "user.name": "CI test",
            "commit.gpgsign": "false",
            "diff.renames": "true",
        }.items():
            self.git("config", key, value)
        self.write("src/rememberstack/workers/example.py", "print('example')\n")
        self.git("add", ".")
        self.git("commit", "-m", "Initial tree")
        self.git("branch", "pr")
        self.write(".github/workflows/base-only.yml")
        self.git("add", ".")
        self.git("commit", "-m", "Base-only CI change")
        self.base = self.git("rev-parse", "HEAD")
        self.git("switch", "pr")

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, text=True, stderr=subprocess.PIPE
        ).strip()

    def write(self, name, content="example\n"):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def classify(
        self, *paths, event="pull_request", missing_base=False, wrong_head=False
    ):
        for path in paths:
            self.write(path)
        self.git("add", "-A")
        self.git("commit", "--allow-empty", "-m", "PR change")
        head = self.git("rev-parse", "HEAD")
        self.git("switch", "main")
        self.git("merge", "--no-ff", "--no-edit", "pr")

        output = self.repo / "outputs"
        base = "" if missing_base else self.base
        head = self.base if wrong_head else head
        subprocess.run(
            [
                "env",
                f"BASE_SHA={base}",
                f"HEAD_SHA={head}",
                f"GITHUB_EVENT_NAME={event}",
                f"GITHUB_OUTPUT={output}",
                "bash",
                SCRIPT,
            ],
            cwd=self.repo,
            check=True,
            capture_output=True,
        )
        flags = dict(line.split("=") for line in output.read_text().splitlines())
        self.assertEqual(flags.keys(), FLAGS)
        self.assertLessEqual(set(flags.values()), {"true", "false"})
        return {flag for flag, value in flags.items() if value == "true"}

    def test_internal_docs_skip_all_checks(self):
        self.assertEqual(self.classify("design/operations/white space\nfile.md"), set())

    def test_rename_to_internal_docs_still_selects_source_checks(self):
        (self.repo / "plan").mkdir()
        self.git("mv", "src/rememberstack/workers/example.py", "plan/example.md")
        self.assertEqual(
            self.classify(), {"python", "workers", "compatibility", "typescript"}
        )

    def test_any_workflow_change_runs_all_checks(self):
        self.assertEqual(
            self.classify(".github/workflows/typescript-client-publish.yml"), FLAGS
        )

    def test_evidence_under_docs_is_not_prose(self):
        self.assertEqual(
            self.classify("docs/development/d123-meter-vectors.json"), FLAGS
        )

    def test_design_file_read_by_a_test(self):
        self.assertEqual(
            self.classify("plan/designs/open_query_space_design.md"), {"surfaces"}
        )

    def test_published_docs_keep_builds_and_executable_examples(self):
        self.assertEqual(
            self.classify("website/src/app/docs/start/quickstart/page.mdx"),
            {"website", "python", "compose"},
        )

    def test_typescript_change_runs_both_client_checks(self):
        self.assertEqual(
            self.classify("packages/typescript-client/src/index.ts"),
            {"compatibility", "typescript"},
        )

    def test_shared_outage_fixture_runs_python_and_client_checks(self):
        self.assertEqual(
            self.classify(
                "packages/typescript-client/tests/fixtures/object-store-outage.json"
            ),
            {"python", "compatibility", "typescript"},
        )

    def test_database_reset_helper_runs_integrations_and_compose(self):
        self.assertEqual(
            self.classify("src/tests/database_reset.py"),
            {"python", "workers", "surfaces", "adapters", "compose"},
        )

    def test_shared_test_support_runs_all_integrations(self):
        self.assertEqual(
            self.classify("src/tests/t4_test_doubles.py"),
            {"python", "workers", "surfaces", "adapters"},
        )

    def test_shared_fixture_runs_all_integrations(self):
        self.assertEqual(
            self.classify("src/tests/fixtures/d166_stage_outputs.json"),
            {"python", "workers", "surfaces", "adapters"},
        )

    def test_compose_runs_selfhost_profile_checks(self):
        self.assertEqual(
            self.classify("compose.yaml"),
            {"python", "adapters", "compose", "arm64", "compatibility"},
        )

    def test_environment_example_runs_selfhost_profile_checks(self):
        self.assertEqual(
            self.classify(".env.example"),
            {"python", "adapters", "compose", "arm64", "compatibility"},
        )

    def test_shared_engine_core_runs_all_integrations(self):
        self.assertEqual(
            self.classify("src/rememberstack/core/chunker.py"),
            {
                "python",
                "workers",
                "surfaces",
                "adapters",
                "compatibility",
                "typescript",
            },
        )

    def test_python_client_runs_all_integrations(self):
        self.assertEqual(
            self.classify("src/remember/models.py"),
            {
                "python",
                "workers",
                "surfaces",
                "adapters",
                "compatibility",
                "typescript",
            },
        )

    def test_main_push_checks_even_internal_prose(self):
        self.assertEqual(self.classify("plan/example.md", event="push"), FLAGS)

    def test_manual_run_checks_even_internal_prose(self):
        self.assertEqual(
            self.classify("plan/example.md", event="workflow_dispatch"), FLAGS
        )

    def test_examples_run_examples_lane(self):
        self.assertEqual(
            self.classify("examples/langgraph-memory/test_agent.py"), {"examples"}
        )

    def test_capability_benchmarks_run_python_and_examples(self):
        self.assertEqual(
            self.classify("benchmarks/capabilities/verify_ingest.py"),
            {"python", "examples"},
        )

    def test_other_benchmarks_run_python_only(self):
        self.assertEqual(self.classify("benchmarks/locomo/run.py"), {"python"})

    def test_missing_base_runs_all_checks(self):
        self.assertEqual(self.classify("plan/example.md", missing_base=True), FLAGS)

    def test_mismatched_head_runs_all_checks(self):
        self.assertEqual(self.classify("plan/example.md", wrong_head=True), FLAGS)


if __name__ == "__main__":
    unittest.main()
