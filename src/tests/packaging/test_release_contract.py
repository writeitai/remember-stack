"""WP-7.6 acceptance tests for one release version across every artifact."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tomllib

import pytest
from scripts.check_github_release import _required_assets
from scripts.check_pypi_release import _require_identical
from scripts.check_release_contract import _validate_engine_image_release
from scripts.check_release_contract import _validate_postgres_release
from scripts.check_release_contract import _validate_release_docs
from scripts.prepare_next_release import _COORDINATE_FILES

_RELEASE_DOCS = (
    Path("README.md"),
    Path("website/src/app/docs/start/quickstart/page.mdx"),
    Path("website/src/app/docs/self-hosting/install/page.mdx"),
    Path("website/src/app/docs/self-hosting/requirements/page.mdx"),
    Path("website/src/app/docs/reference/cli/page.mdx"),
    Path("website/src/app/docs/reference/http-api/page.mdx"),
)


def test_release_contract_matches_package_compose_and_tag() -> None:
    """Accept the current package version, Compose image, and matching tag."""
    root = Path(__file__).resolve().parents[3]
    version = _project_version(root=root)
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts" / "check_release_contract.py"),
            "--tag",
            f"v{version}",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert (
        result.stdout.strip() == f"release contract valid for RememberStack {version}"
    )


def test_release_contract_rejects_a_mismatched_tag() -> None:
    """Reject a tag that could publish PyPI and GHCR under different versions."""
    root = Path(__file__).resolve().parents[3]
    version = _project_version(root=root)
    invalid_tag = f"v{version}.invalid"
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts" / "check_release_contract.py"),
            "--tag",
            invalid_tag,
        ],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert f"release tag must be 'v{version}', found '{invalid_tag}'" in result.stderr


def test_release_workflow_is_main_only_and_derives_one_immutable_coordinate() -> None:
    """Publishing starts from protected main, never from a caller-created tag."""
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "branches: [main]" in workflow
    assert 'tags: ["v*.*.*"]' not in workflow
    assert "group: remember-stack-release-main" in workflow
    assert 'test "$GITHUB_REF" = refs/heads/main' in workflow
    assert 'source_sha="$(git rev-parse HEAD)"' in workflow
    assert 'git merge-base --is-ancestor "$source_sha" FETCH_HEAD' in workflow
    assert "tag_name: ${{ needs.prepare.outputs.tag }}" in workflow
    assert "target_commitish: ${{ needs.prepare.outputs.source_sha }}" in workflow
    assert "GITHUB_REF_NAME" not in workflow
    assert "org.opencontainers.image.revision" in workflow
    assert "event_type=release-completed" in workflow


def test_release_replay_authenticates_the_published_asset_lookup() -> None:
    """Without a token, gh misclassifies a complete release as incomplete."""
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    _, lookup_step = workflow.split("name: Bind the version to this main commit", 1)
    release_lookup, _ = lookup_step.split("\n  verify:\n", 1)
    assert "GH_TOKEN: ${{ github.token }}" in release_lookup
    assert 'gh release view "$tag" --json assets' in release_lookup


def test_release_preparation_uses_app_identity_and_only_opens_the_pr() -> None:
    """Bot pushes trigger normal checks; a human finishes and merges the release."""
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/release-prepare.yml").read_text(
        encoding="utf-8"
    )
    assert "actions/create-github-app-token@" in workflow
    assert "REMEMBER_RELEASE_AUTOMATION_APP_ID" in workflow
    assert "umc-release-automation-github-app-private-key" in workflow
    assert "private-key: ${{ steps.app-key.outputs.pem }}" in workflow
    assert "secrets.REMEMBER_RELEASE_AUTOMATION_APP_PRIVATE_KEY" not in workflow
    assert "if: github.ref == 'refs/heads/main'" in workflow
    assert "ref: main" in workflow
    assert "GH_TOKEN: ${{ steps.app-token.outputs.token }}" in workflow
    assert "gh pr merge" not in workflow
    assert "add the changelog entry" in workflow
    assert "types: [release-completed]" in workflow
    assert "uv lock --check" in workflow
    assert "git add pyproject.toml uv.lock" in workflow


def test_cla_has_an_explicit_release_automation_bot_contract() -> None:
    """The organization-owned App is exempted by exact login, not fake assent."""
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/cla.yml").read_text(encoding="utf-8")
    assert "REMEMBER_RELEASE_AUTOMATION_APP_BOT_LOGIN" in workflow
    assert "trusted_bots.add(automation_bot)" in workflow


def test_release_completion_revisits_changes_merged_during_publication() -> None:
    """A newer main tip neither changes source A nor strands later commit B."""
    root = Path(__file__).resolve().parents[3]
    publish = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    prepare = (root / ".github/workflows/release-prepare.yml").read_text(
        encoding="utf-8"
    )
    assert "ref: ${{ needs.prepare.outputs.source_sha }}" in publish
    assert 'git merge-base --is-ancestor "$source_sha" FETCH_HEAD' in publish
    assert '"${tagged}" != "$source_sha"' in publish
    assert "event_type=release-completed" in publish
    assert "repository_dispatch:" in prepare
    assert "types: [release-completed]" in prepare
    assert "refs/tags/v${current}" in prepare
    assert "scripts/check_unreleased_changes.py" in prepare


def test_release_publishes_immutable_image_receipts_to_umc() -> None:
    """UMC receives only release-attached image digests bound to one source."""
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    release_jobs = workflow.split("\n  github-release:\n", maxsplit=1)[1]
    publication, notification = release_jobs.split("\n  notify-umc:\n", maxsplit=1)
    for job in (publication, notification):
        assert "umc-release-automation-github-app-private-key" in job
        assert "private-key: ${{ steps.app-key.outputs.pem }}" in job
        assert "id-token: write" in job
        assert "github.ref == 'refs/heads/main'" in job
        assert "secrets.REMEMBER_RELEASE_AUTOMATION_APP_PRIVATE_KEY" not in job
    assert "&& needs.prepare.outputs.tag != ''" in notification
    for tag in (
        "v0.22.15",
        "v0.22.16",
        "v0.22.17",
        "v0.22.18",
        "v0.22.19",
        "v0.22.20",
        "v0.22.21",
        "v0.22.22",
        "v0.22.23",
    ):
        assert f"&& needs.prepare.outputs.tag != '{tag}'" in notification
        assert f"needs.prepare.outputs.tag == '{tag}'" in publication
    assert "drain in-flight captures before migrating" in publication
    assert "migrating to `p9_67_0088`" in publication
    assert "implement `VerifiedUrlConverter`" in publication
    assert "migrating to `p9_68_0089`" in publication
    assert "unlaned `discard_object` stage" in publication
    assert "migrating to `p9_72_0093`" in publication
    assert "migrating to `p9_73_0094`" in publication
    assert "pinned `jev-1.14` release" in publication
    assert "application-image-digest.json" in workflow
    assert "postgres-image-digests.json" in workflow
    assert "source_revision:$revision" in workflow
    assert "actions/create-github-app-token@" in workflow
    assert "ultimate-memory-cloud" in workflow
    assert "event_type=remember-stack-release" in workflow
    assert "client_payload[source_revision]" in workflow
    assert "client_payload[application_digest]" in workflow
    assert "client_payload[postgres_digest]" in workflow
    assert ".github/ci/postgres-evidence.jq" in workflow


def test_postgres_receipt_excludes_buildx_attestation_descriptors() -> None:
    """Only runnable linux images enter the immutable PostgreSQL receipt."""
    root = Path(__file__).resolve().parents[3]
    payload = {
        "manifests": [
            {
                "digest": "sha256:amd",
                "platform": {"os": "linux", "architecture": "amd64"},
            },
            {
                "digest": "sha256:arm",
                "platform": {"os": "linux", "architecture": "arm64"},
            },
            {
                "digest": "sha256:att",
                "platform": {"os": "unknown", "architecture": "unknown"},
            },
        ]
    }
    result = subprocess.run(
        [
            "jq",
            "--arg",
            "image",
            "example.invalid/postgres:tag",
            "--arg",
            "manifest",
            "sha256:index",
            "-f",
            str(root / ".github/ci/postgres-evidence.jq"),
        ],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=True,
    )
    evidence = json.loads(result.stdout)
    assert [item["digest"] for item in evidence["platforms"]] == [
        "sha256:amd",
        "sha256:arm",
    ]


def test_unreleased_change_gate_stops_loop_and_detects_later_commit(
    tmp_path: Path,
) -> None:
    """Release A emits no new PR; a later substantive commit B emits exactly one."""
    root = Path(__file__).resolve().parents[3]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=tmp_path,
        check=True,
    )
    marker = tmp_path / "source"
    marker.write_text("A", encoding="utf-8")
    subprocess.run(["git", "add", "source"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "tag", "v1.0.0"], cwd=tmp_path, check=True)

    command = [
        sys.executable,
        str(root / "scripts/check_unreleased_changes.py"),
        "--root",
        str(tmp_path),
        "--tag",
        "v1.0.0",
    ]
    assert (
        subprocess.run(
            command, check=True, capture_output=True, text=True
        ).stdout.strip()
        == "false"
    )
    marker.write_text("B", encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "B"], cwd=tmp_path, check=True)
    assert (
        subprocess.run(
            command, check=True, capture_output=True, text=True
        ).stdout.strip()
        == "true"
    )


def test_release_contract_can_print_the_validated_version_for_ci() -> None:
    """The workflow consumes the validator's version rather than parsing TOML twice."""
    root = Path(__file__).resolve().parents[3]
    version = _project_version(root=root)
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/check_release_contract.py"),
            "--print-version",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == version


def test_github_release_completion_requires_every_attachment() -> None:
    """Recovery requires canonical assets without advertising the terminal shim."""
    required = _required_assets(version="0.17.0")
    assert "application-image-digest.json" in required
    assert "postgres-image-digests.json" in required
    assert "remember-0.17.0-py3-none-any.whl" in required
    assert "rememberstack-0.17.0-py3-none-any.whl" not in required
    assert len(required - {"application-image-digest.json"}) > 0


def test_release_preparer_updates_only_canonical_root_coordinates(
    tmp_path: Path,
) -> None:
    """The generated PR advances a patch without changing the terminal shim."""
    root = Path(__file__).resolve().parents[3]
    (tmp_path / "pyproject.toml").write_text(
        (root / "pyproject.toml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    terminal = tmp_path / "packages/rememberstack/pyproject.toml"
    terminal.parent.mkdir(parents=True)
    terminal_document = (root / "packages/rememberstack/pyproject.toml").read_text(
        encoding="utf-8"
    )
    terminal.write_text(terminal_document, encoding="utf-8")
    for relative in _COORDINATE_FILES:
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            (root / relative).read_text(encoding="utf-8"), encoding="utf-8"
        )
    current = _project_version(root=root)
    major, minor, patch = (int(part) for part in current.split("."))
    target = f"{major}.{minor}.{patch + 1}"
    # Prose naming a past release is history, not a coordinate.
    requirements = tmp_path / "website/src/app/docs/self-hosting/requirements/page.mdx"
    history = f"Version {current} is the first release on this image."
    requirements.write_text(
        requirements.read_text(encoding="utf-8") + f"\n{history}\n", encoding="utf-8"
    )
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/prepare_next_release.py"),
            "--root",
            str(tmp_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == target
    assert _project_version(root=tmp_path) == target
    assert terminal.read_text(encoding="utf-8") == terminal_document
    for relative in _COORDINATE_FILES:
        document = (tmp_path / relative).read_text(encoding="utf-8")
        assert current not in document.replace(history, "")
    assert history in requirements.read_text(encoding="utf-8")
    _validate_release_docs(root=tmp_path, version=target)


def test_release_lock_regeneration_works_with_an_empty_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regenerate the root coordinate offline without cached optional dependencies."""
    root = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "empty-cache"))
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    monkeypatch.setenv("UV_PYTHON", sys.executable)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "remember"\nversion = "1.2.3"\n'
        'requires-python = ">=3.12"\ndependencies = []\n',
        encoding="utf-8",
    )
    for relative in _COORDINATE_FILES:
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            "ghcr.io/writeitai/remember-stack:1.2.3\n", encoding="utf-8"
        )
    subprocess.run(["uv", "lock", "--offline"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            sys.executable,
            str(root / "scripts/prepare_next_release.py"),
            "--root",
            str(tmp_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(["uv", "lock", "--offline"], cwd=tmp_path, check=True)
    subprocess.run(["uv", "lock", "--check", "--offline"], cwd=tmp_path, check=True)
    lock = (tmp_path / "uv.lock").read_text(encoding="utf-8")
    assert 'name = "remember"\nversion = "1.2.4"' in lock


def test_existing_pypi_release_must_be_byte_identical() -> None:
    """Partial recovery uploads missing files and rejects conflicting content."""
    payload: dict[str, object] = {
        "urls": [{"filename": "remember.whl", "digests": {"sha256": "abc"}}]
    }
    assert _require_identical(
        local={"remember.whl": "abc", "remember.tar.gz": "def"}, payload=payload
    ) == ("remember.tar.gz",)
    with pytest.raises(RuntimeError, match="differs"):
        _require_identical(local={"remember.whl": "def"}, payload=payload)
    with pytest.raises(RuntimeError, match="unexpected"):
        _require_identical(local={"other.whl": "abc"}, payload=payload)


def test_release_contract_rejects_a_stale_document_coordinate(tmp_path: Path) -> None:
    """Reject a public document that advertises a different release."""
    root = Path(__file__).resolve().parents[3]
    version = _project_version(root=root)
    for relative_path in _RELEASE_DOCS:
        destination = tmp_path / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            (root / relative_path).read_text(encoding="utf-8"), encoding="utf-8"
        )

    cli_reference = tmp_path / "website/src/app/docs/reference/cli/page.mdx"
    cli_reference.write_text(
        cli_reference.read_text(encoding="utf-8").replace(
            f"`remember` CLI (v{version}", "`remember` CLI (v0.0.0", 1
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError) as error:
        _validate_release_docs(root=tmp_path, version=version)
    assert str(error.value) == (
        "website/src/app/docs/reference/cli/page.mdx must contain release "
        f"coordinate '`remember` CLI (v{version}'"
    )


def test_release_contract_requires_a_multi_architecture_engine_image(
    tmp_path: Path,
) -> None:
    """The API/worker image ships for amd64 and arm64, like PostgreSQL."""
    root = Path(__file__).resolve().parents[3]
    workflow = tmp_path / ".github/workflows/release.yml"
    workflow.parent.mkdir(parents=True)
    source = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    workflow.write_text(source, encoding="utf-8")
    _validate_engine_image_release(root=tmp_path)

    engine_job, postgres_job = source.split("\n  publish-postgres-ghcr:\n", 1)
    single_architecture = engine_job.replace(
        "platforms: linux/amd64,linux/arm64", "platforms: linux/amd64"
    )
    workflow.write_text(
        single_architecture + "\n  publish-postgres-ghcr:\n" + postgres_job,
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="engine image contract"):
        _validate_engine_image_release(root=tmp_path)


def test_compose_pulls_the_published_postgres_image(tmp_path: Path) -> None:
    """Compose names the multi-architecture PostgreSQL image for this version."""
    root = Path(__file__).resolve().parents[3]
    version = _project_version(root=root)
    for relative in (
        Path("Dockerfile.postgres"),
        Path("compose.yaml"),
        Path(".github/workflows/release.yml"),
    ):
        destination = tmp_path / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            (root / relative).read_text(encoding="utf-8"), encoding="utf-8"
        )
    _validate_postgres_release(root=tmp_path, version=version)
    with pytest.raises(ValueError, match="published PostgreSQL image"):
        _validate_postgres_release(root=tmp_path, version="0.0.0")

    dockerfile = tmp_path / "Dockerfile.postgres"
    source = dockerfile.read_text(encoding="utf-8")
    for before, after in (
        ("FROM postgres:18.", "FROM postgres:19."),
        ("@sha256:", "@unpinned:"),
    ):
        dockerfile.write_text(source.replace(before, after), encoding="utf-8")
        with pytest.raises(ValueError, match="PostgreSQL 18 by digest"):
            _validate_postgres_release(root=tmp_path, version=version)
    dockerfile.write_text(
        re.sub(r"sha256:[0-9a-f]{64}", "sha256:" + "0" * 64, source, count=1),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="same base image"):
        _validate_postgres_release(root=tmp_path, version=version)
    dockerfile.write_text(source, encoding="utf-8")

    workflow = tmp_path / ".github/workflows/release.yml"
    workflow.write_text(
        workflow.read_text(encoding="utf-8").replace(
            "runner: ubuntu-24.04-arm", "runner: ubuntu-latest"
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="PostgreSQL image contract"):
        _validate_postgres_release(root=tmp_path, version=version)


def _project_version(*, root: Path) -> str:
    """Read the package version independently from the release checker process."""
    with (root / "pyproject.toml").open("rb") as pyproject:
        document = tomllib.load(pyproject)
    project = document.get("project")
    assert isinstance(project, dict)
    version = project.get("version")
    assert isinstance(version, str)
    return version


def test_typescript_client_publishes_each_new_version_without_a_person() -> None:
    """A new SDK version on main reaches npm through OIDC, never a token (D178)."""
    root = Path(__file__).resolve().parents[3]
    publish = (root / ".github/workflows/typescript-client-publish.yml").read_text(
        encoding="utf-8"
    )
    prepare = (root / ".github/workflows/release-prepare.yml").read_text(
        encoding="utf-8"
    )
    assert "paths: [packages/typescript-client/package.json]" in publish
    assert "workflows/typescript-client.yml/runs" in publish
    # D179: only the push run that changed the version publishes. The release
    # retry re-runs the released commit's push run, so the tarball and its
    # provenance never come from a later main tip.
    release = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert (
        '-f "client_payload[source_sha]=${{ needs.prepare.outputs.source_sha }}"'
        in release
    )
    assert "workflow_dispatch" not in publish
    assert "github.event_name == 'push'" in publish
    assert "github.event_name == 'repository_dispatch'" in publish
    assert "SOURCE_SHA: ${{ github.event.client_payload.source_sha }}" in publish
    assert '[[ ! "$SOURCE_SHA" =~ ^[0-9a-f]{40}$ ]]' in publish
    assert '-f event=push -f head_sha="$SOURCE_SHA"' in publish
    assert 'gh run rerun "$run_id"' in publish
    assert "BEFORE_SHA: ${{ github.event.before }}" in publish
    assert 'if [ "$version" = "$previous" ]; then' in publish
    assert '-f head_sha="$GITHUB_SHA"' in publish
    # Only the publishing job holds the concurrency group: a retry run or a
    # push that publishes nothing never queues the re-run behind it.
    _, publish_job = publish.split("\n  publish:\n", 1)
    assert publish.count("group: typescript-client-npm-publish") == 1
    assert "group: typescript-client-npm-publish" in publish_job
    assert "queue: max" in publish_job
    # A release version that lands after a higher SDK-only version still
    # publishes, under superseded. latest follows the SDK version on the main
    # tip, read from Git inside the queue rather than from npm's cached
    # metadata, and is never passed explicitly, so npm's own older-version
    # check stays in force too.
    assert "fetch -q --depth=1 --no-tags" in publish_job
    assert "FETCH_HEAD:packages/typescript-client/package.json" in publish_job
    assert "tag_args=(--tag superseded)" in publish_job
    assert '--provenance "${tag_args[@]}"' in publish_job
    assert "--tag latest" not in publish
    assert "tag=latest" not in publish
    # The queue is held until npm serves the version it accepted.
    assert 'version --prefer-online 2> /dev/null)" = "$version" ]' in publish_job
    assert "types: [release-completed]" in publish
    assert "https://pypi.org/pypi/remember/${python_version}/json" in publish
    assert "environment: npm-publish" in publish
    assert "id-token: write" in publish
    assert "secrets." not in publish
    assert "stage publish" not in publish
    assert "version patch --no-git-tag-version" in prepare
    assert (
        "packages/typescript-client/package.json packages/typescript-client/package-lock.json"
        in prepare
    )
