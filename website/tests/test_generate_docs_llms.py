"""Check the agent-readable docs output for public and sandbox builds."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import generate_docs_llms


class GenerateDocsLlmsTest(TestCase):
    def test_sandbox_links_use_the_docs_origin_in_both_files(self) -> None:
        sandbox = "https://sandbox.remember.dev"
        with (
            TemporaryDirectory() as output,
            patch.object(generate_docs_llms, "PUBLIC_DIR", Path(output)),
            patch.dict("os.environ", {"DOCS_LLM_LINK_ORIGIN": sandbox}),
        ):
            self.assertEqual(generate_docs_llms.main(["--cloud"]), 0)
            index = (Path(output) / "llms.txt").read_text(encoding="utf-8")
            full = (Path(output) / "llms-full.txt").read_text(encoding="utf-8")

        self.assertIn(f"]({sandbox}/docs/cloud/overview)", index)
        self.assertIn(f"Source: {sandbox}/docs/cloud/overview\n", full)
        self.assertIn(f"]({sandbox}/docs/cloud/hosted-mcp)", full)
        self.assertIn("https://remember.dev/mcp", full)
        self.assertIn("https://remember.dev/app/api/", full)
        canonical = "https://remember.dev"
        self.assertNotIn(f"{canonical}/docs", index)
        self.assertNotIn(f"{canonical}/docs", full)
        canonical_index, canonical_full = generate_docs_llms.render(cloud=True)
        self.assertIn(f"]({canonical}/docs/cloud/overview)", canonical_index)
        self.assertEqual(
            index.replace(f"{sandbox}/docs", f"{canonical}/docs"), canonical_index
        )
        self.assertEqual(
            full.replace(f"{sandbox}/docs", f"{canonical}/docs"), canonical_full
        )
        for content in generate_docs_llms.render(cloud=False):
            self.assertNotIn("/docs/cloud/overview", content)
