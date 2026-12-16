"""D155 pure type/name rules and bounded, deterministic reader navigation."""

from dataclasses import replace
import hashlib
import json
from pathlib import Path
import posixpath
import subprocess
from urllib.parse import unquote
from uuid import UUID

from markdown_it import MarkdownIt
import pytest

from rememberstack.core.corpus_export import CopyFile
from rememberstack.core.corpus_export import corpus_suffix
from rememberstack.core.corpus_export import corpus_topics
from rememberstack.core.corpus_export import corpus_type
from rememberstack.core.corpus_export import CORPUS_TYPES
from rememberstack.core.corpus_export import CorpusPolicy
from rememberstack.core.corpus_export import desired_export_revision
from rememberstack.core.corpus_export import GeneratedFile
from rememberstack.core.corpus_export import is_valid_corpus_folder
from rememberstack.core.corpus_export import original_name
from rememberstack.core.corpus_export import published_corpus_revision
from rememberstack.core.corpus_export import render_navigation
from rememberstack.core.corpus_export import title_slug
from rememberstack.core.format_registry import FAMILIES
from rememberstack.workers.corpus_export import load_document_export
from tests.corpus_export_support import authority
from tests.corpus_export_support import AuthorityStore
from tests.corpus_export_support import document
from tests.corpus_export_support import files_only_document


def test_suffix_uses_uuid_bytes_and_needs_no_retained_metadata() -> None:
    source = document()
    expected = hashlib.sha256(source.doc_id.bytes).hexdigest()[:24]
    scrubbed = replace(
        source,
        title=None,
        file_name=None,
        lineage_title=None,
        source_ref=None,
        source_uri=None,
        placement_path=None,
    )
    assert corpus_suffix(scrubbed.doc_id) == corpus_suffix(source.doc_id) == expected
    assert len(expected) == 24 and all(char in "0123456789abcdef" for char in expected)
    assert (
        corpus_suffix(source.doc_id)
        != hashlib.sha256(str(source.doc_id).encode()).hexdigest()[:24]
    )


@pytest.mark.parametrize("limit", [32, 150])
def test_ancestor_navigation_matches_full_render_and_omits_other_branches(
    limit,
) -> None:
    documents = [
        document(doc_id=UUID(int=index + 1), placement_path=topic, source_kind=kind)
        for index, (topic, kind) in enumerate(
            [("Finance/Annual", "upload")] * 70
            + [("Finance/Other", "upload")] * 3
            + [("Unrelated/Branch", "upload")] * 70
            + [("Unrelated/Branch", "email")] * 70
        )
    ]
    ancestors = {"", "pdf", "pdf/finance", "pdf/finance/annual", "pdf/vanished"}
    policy = CorpusPolicy(member_limit=limit)
    full = render_navigation(documents, policy=policy)
    partial = render_navigation(iter(documents), policy=policy, ancestors=ancestors)
    expected = {
        path: content
        for path, content in full.items()
        if path == "llms.txt" or posixpath.dirname(path).split("/~", 1)[0] in ancestors
    }
    assert partial == expected
    assert "pdf/vanished/_index.md" not in partial


@pytest.mark.parametrize(
    ("source", "mime", "family", "route", "attachment", "expected"),
    [
        ("email", "application/pdf", "pdf", "pdf", False, "email"),
        ("chat", "message/rfc822", "email", "email", False, "email"),
        ("upload", "application/vnd.ms-outlook", "binary", "card", False, "email"),
        ("upload", "application/octet-stream", "binary", "msg", False, "email"),
        ("chat", "application/pdf", "pdf", "pdf", False, "chat"),
        ("upload", "text/plain", "text", "conversation", False, "chat"),
        ("upload", "image/jpeg", "image", "card", False, "image"),
        ("upload", "audio/mpeg", "media", "card", False, "audio"),
        ("upload", "video/mp4", "media", "card", False, "video"),
        ("upload", "application/pdf", "pdf", "card", False, "pdf"),
        ("email", "application/pdf", "pdf", "pdf", True, "pdf"),
        ("chat", "image/png", "image", "card", True, "image"),
        ("upload", "text/csv", "delimited", "table", False, "spreadsheet"),
        (
            "upload",
            "text/tab-separated-values",
            "delimited",
            "table",
            False,
            "spreadsheet",
        ),
        (
            "upload",
            "application/vnd.ms-excel",
            "spreadsheet",
            "card",
            False,
            "spreadsheet",
        ),
        (
            "upload",
            "application/vnd.ms-powerpoint",
            "presentation",
            "card",
            False,
            "presentation",
        ),
        *(
            ("upload", "text/plain", family, "text", False, "document")
            for family in ("text", "markdown", "html", "word", "notebook", "ebook")
        ),
        *(
            ("upload", "application/octet-stream", family, "card", False, "data")
            for family in ("dataset", "code", "config", "archive", "log", "other_text")
        ),
        ("upload", "application/octet-stream", "binary", "card", False, "other"),
        (
            "upload",
            "application/x-unrecognized",
            "custom",
            "custom-card",
            False,
            "other",
        ),
    ],
)
def test_ordered_types(source, mime, family, route, attachment, expected) -> None:
    assert (
        corpus_type(
            document(
                source_kind=f"{source}_attachment" if attachment else source,
                mime=mime,
                family=family,
                route=route,
                file_name="malicious.eml",
            )
        )
        == expected
    )


def test_every_registered_family_has_an_intended_type() -> None:
    expected = {
        "archive": "data",
        "binary": "other",
        "code": "data",
        "config": "data",
        "dataset": "data",
        "delimited": "spreadsheet",
        "ebook": "document",
        "email": "email",
        "html": "document",
        "image": "image",
        "log": "data",
        "markdown": "document",
        "media": "audio",  # The registry's canonical media MIME is audio/mpeg.
        "notebook": "document",
        "other_text": "data",
        "pdf": "pdf",
        "presentation": "presentation",
        "spreadsheet": "spreadsheet",
        "text": "document",
        "word": "document",
    }
    assert {family.name for family in FAMILIES} == expected.keys()
    for family in FAMILIES:
        assert (
            corpus_type(
                document(
                    family=family.name, mime=family.mime, route=family.converter or ""
                )
            )
            == expected[family.name]
        ), family.name


@pytest.mark.parametrize(
    ("mime", "expected"),
    [
        (" AUDIO/MP4; codecs=mp4a.40.2 ", "audio"),
        ("video/quicktime", "video"),
        ("application/octet-stream", "other"),
    ],
)
def test_media_type_uses_stored_mime_with_generic_card_route(mime, expected) -> None:
    assert corpus_type(document(family="media", mime=mime, route="card")) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("../../ Bad\\name | [x](evil)\n", "bad-name-x-evil"),
        ("", "untitled"),
        ("日本語", "untitled"),
        ("CON", "untitled"),
        ("CÓN", "untitled"),
        ("Ｒｅｐｏｒｔ １２", "report-12"),
        ("Résumé", "resume"),
        ("A" * 1000, "a" * 60),
        ("ß" * 100, "ss" * 30),
        ("..", "untitled"),
        ("x--y", "x-y"),
    ],
)
def test_slug_is_safe_and_bounded(title, expected) -> None:
    assert title_slug(title) == expected
    assert len(title_slug(title).encode()) <= 60


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Smlouva o dílo – Žluťoučký kůň 2024", "smlouva-o-dilo-zlutoucky-kun-2024"),
        ("Straße für Öl", "strasse-fur-ol"),
        ("Łódź i Gdańsk", "lodz-i-gdansk"),
        ("Cœur de l’été à Noël", "coeur-de-l-ete-a-noel"),
        ("ẞ Æ Œ Ø Ł Đ Ð Þ", "ss-ae-oe-o-l-d-d-th"),
        ("Re\u0301sume\u0301", "resume"),
    ],
)
def test_latin_titles_and_topics_transliterate(title, expected) -> None:
    assert title_slug(title) == expected
    assert corpus_topics(f"Root/{title}") == ("root", expected)


@pytest.mark.parametrize(
    "hint",
    [
        None,
        "",
        "/absolute",
        "trailing/",
        "a//b",
        "a/../b",
        "a/./b",
        "a\\b",
        "a/b/c/d/e",
        "a/日本語",
        "a/~pages",
        "a/_index.md",
        "a/document.json",
        "a/ＣＯＮ",
        "a/cón",
        "a/one／two",
        "a/one＼two",
    ],
)
def test_invalid_or_null_topic_rejects_whole_hint(hint) -> None:
    assert corpus_topics(hint) == ()


def test_topic_nfkc_normalizes_and_caps_each_component() -> None:
    assert corpus_topics("Ｆｉｎａｎｃｅ/Annual  Reports") == (
        "finance",
        "annual-reports",
    )
    assert corpus_topics("x" * 100) == ("x" * 48,)


@pytest.mark.parametrize(
    ("title", "filename", "lineage", "expected"),
    [
        ("Version title", "file.pdf", "Lineage", "Version title"),
        (None, "file.pdf", "Lineage", "file.pdf"),
        (" ", None, "Lineage", "Lineage"),
        (None, None, None, "Untitled document"),
    ],
)
def test_title_fallback_uses_selected_version(
    title, filename, lineage, expected
) -> None:
    assert (
        document(title=title, file_name=filename, lineage_title=lineage).display_title
        == expected
    )


def test_original_extension_comes_from_registry_not_title() -> None:
    assert original_name("application/pdf") == "original.pdf"
    assert original_name("video/mp4") == "original.mp4"
    assert original_name("application/vnd.ms-outlook") == "original.msg"
    assert original_name("unrecognized/anything") == "original.bin"


def _links(files: dict[str, bytes], path: str) -> list[str]:
    tokens = MarkdownIt().parse(files[path].decode())
    urls = [
        child.attrGet("href")
        for token in tokens
        for child in (token.children or [])
        if child.type == "link_open"
    ]
    return [
        posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(url)))
        for url in urls
        if isinstance(url, str) and url
    ]


def _check_indexes(files: dict[str, bytes], limit: int) -> None:
    for path, content in files.items():
        if not path.endswith("_index.md"):
            continue
        lines = content.decode().splitlines()
        assert len([line for line in lines if line.startswith("| ")]) - 2 <= limit
        assert all(target in files for target in _links(files, path)), path


def test_navigation_split_merge_keeps_document_paths_and_bytes() -> None:
    source, store, _ = authority()
    policy = CorpusPolicy(member_limit=32)
    before = load_document_export(source, artifact_store=store, policy=policy)
    docs = [
        replace(
            source, doc_id=UUID(int=10_000 + i), title="Same title", placement_path=None
        )
        for i in range(180)
    ]
    docs[0] = replace(source, placement_path=None)
    small = render_navigation(docs[:32], policy=policy)
    large = render_navigation(reversed(docs), policy=policy)
    again = render_navigation(docs, policy=policy)
    assert large == again
    assert not any("/~" in path for path in small)
    assert any("/~" in path for path in large)
    assert render_navigation(docs[:32], policy=policy) == small
    exported = [
        load_document_export(doc, artifact_store=store, policy=policy) for doc in docs
    ]
    all_files = dict(large)
    for export in exported:
        all_files.update(
            {
                f"{export.path}/{file.path}": file.content
                for file in export.files
                if isinstance(file, GeneratedFile)
            }
        )
        for file in export.files:
            all_files.setdefault(f"{export.path}/{file.path}", b"authority")
    _check_indexes(all_files, 32)
    assert load_document_export(source, artifact_store=store, policy=policy) == before
    assert set(large).issuperset(f"{kind}/_index.md" for kind in CORPUS_TYPES)
    assert [path for path in large if path.endswith("llms.txt")] == ["llms.txt"]
    assert all(
        not path.startswith(("documents/", "entities/", "_paths/", "by-"))
        for path in large
    )


def test_many_topics_are_bounded_without_changing_physical_folders() -> None:
    docs = [
        document(i, placement_path=f"topic-{i:03d}/same/deeper/leaf")
        for i in range(220)
    ]
    files = render_navigation(docs)
    for doc in docs:
        files[f"{doc.path}/_index.md"] = b""
    _check_indexes(files, 150)
    assert any(path.startswith("pdf/~") for path in files)
    assert all(
        doc.path.startswith(f"pdf/topic-{i:03d}/same/deeper/leaf/")
        for i, doc in enumerate(docs)
    )


def test_hostile_metadata_cannot_inject_markdown_rows_or_links() -> None:
    title = "A | [injected](https://evil.invalid) <img src=x>\n# heading"
    doc = document(title=title, root_summary=title, source_kind=title)
    files = render_navigation([doc])
    files[f"{doc.path}/_index.md"] = b""
    _check_indexes(files, 150)
    index = files["pdf/finance/annual-reports/_index.md"].decode()
    assert "<img" not in index and "[injected]" not in index
    assert index.count(str(doc.doc_id)) == 1


def test_digest_covers_authority_and_policy_but_not_success_marker() -> None:
    source, store, _ = authority()
    original = load_document_export(source, artifact_store=store)
    assert desired_export_revision(source) == original.revision
    assert (
        load_document_export(
            replace(source, corpus_published_revision="already-published"),
            artifact_store=store,
        ).revision
        == original.revision
    )
    for changes in (
        {"title": "Renamed"},
        {"placement_path": None},
        {"root_summary": "New summary"},
        {"structure_generation_id": UUID(int=999)},
        {"version_id": UUID(int=888)},
        {"representation_id": UUID(int=777)},
        {"mime": "image/png", "family": "image"},
    ):
        assert (
            load_document_export(
                replace(source, **changes), artifact_store=store
            ).revision
            != original.revision
        )
    assert (
        load_document_export(
            source,
            artifact_store=store,
            policy=CorpusPolicy(builder_version="new-policy"),
        ).revision
        != original.revision
    )
    metadata = next(file for file in original.files if file.path == "document.json")
    assert isinstance(metadata, GeneratedFile)
    assert json.loads(metadata.content)["export_revision"] == original.revision


@pytest.mark.parametrize(
    "field",
    ["content_hash", "markdown_hash", "manifest_hash", "pageindex_uri", "raw_uri"],
)
def test_db_only_digest_covers_immutable_inventory_and_active_structure(
    field: str,
) -> None:
    source = document()
    assert desired_export_revision(
        replace(source, **{field: "changed"})
    ) != desired_export_revision(source)


def test_publication_guard_requires_exact_served_inputs_and_policy() -> None:
    source = document()
    revision = desired_export_revision(source)
    for marker in (None, "stale"):
        assert (
            published_corpus_revision(
                replace(source, corpus_published_revision=marker),
                version_id=source.version_id,
            )
            is None
        )
    published = replace(source, corpus_published_revision=revision)
    assert (
        published_corpus_revision(published, version_id=source.version_id) == revision
    )
    assert published_corpus_revision(published, version_id=UUID(int=99)) is None
    assert (
        published_corpus_revision(
            replace(published, title="Changed"), version_id=source.version_id
        )
        is None
    )
    assert (
        published_corpus_revision(
            published,
            version_id=source.version_id,
            policy=CorpusPolicy(member_limit=32),
        )
        is None
    )


def test_offline_suffix_lookup_survives_navigation_pages_and_scrub(
    tmp_path: Path,
) -> None:
    source = document(placement_path=None)
    folder = tmp_path / source.path
    folder.mkdir(parents=True)
    suffix = corpus_suffix(source.doc_id)
    docs = [source, *(document(i + 2, placement_path=None) for i in range(40))]
    for members in (docs[:32], docs, docs[:32]):
        for key, content in render_navigation(
            members, policy=CorpusPolicy(member_limit=32)
        ).items():
            target = tmp_path / key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        scrubbed = replace(
            source,
            title=None,
            file_name=None,
            lineage_title=None,
            source_ref=None,
            source_uri=None,
            placement_path=None,
            root_summary=None,
        )
        assert corpus_suffix(scrubbed.doc_id) == suffix
        assert subprocess.check_output(
            ["find", str(tmp_path), "-type", "d", "-name", f"*--{suffix}"], text=True
        ).strip() == str(folder)


def test_files_only_export_skips_artifacts_and_writes_original_plus_metadata() -> None:
    source = files_only_document()
    assert not source.has_representation
    assert source.path == f"document/session-log-txt--{corpus_suffix(source.doc_id)}"
    artifacts = AuthorityStore()
    export = load_document_export(source, artifact_store=artifacts)
    assert artifacts.reads == []
    assert export.path == source.path
    assert export.revision == desired_export_revision(source)
    by_path = {file.path: file for file in export.files}
    assert set(by_path) == {"original.txt", "document.json", "_index.md"}
    original = by_path["original.txt"]
    assert isinstance(original, CopyFile)
    assert (original.store, original.uri, original.sha256, original.kind) == (
        "raw",
        source.raw_uri,
        source.content_hash,
        "original",
    )
    metadata_file = by_path["document.json"]
    assert isinstance(metadata_file, GeneratedFile)
    metadata = json.loads(metadata_file.content)
    assert metadata["representation_id"] is None
    assert metadata["structure_generation_id"] is None
    assert metadata["topics"] == []
    assert metadata["original_mime"] == "text/plain"
    assert metadata["original_sha256"] == source.content_hash
    assert metadata["export_revision"] == export.revision
    assert [entry["path"] for entry in metadata["files"]] == ["original.txt"]
    assert "coverage" not in metadata
    assert "derivation_ranges" not in metadata
    index_file = by_path["_index.md"]
    assert isinstance(index_file, GeneratedFile)
    index_text = index_file.content.decode()
    assert "State: ready" in index_text
    assert "[Open the original](original.txt)." in index_text
    assert "reader.html" not in index_text
    assert "Files only:" in index_text


def test_pinned_path_stays_stable_across_promotion_without_revision_churn() -> None:
    unconverted = files_only_document()
    initial_path = unconverted.path
    initial_revision = desired_export_revision(unconverted)
    pinned = replace(unconverted, corpus_pinned_path=initial_path)
    assert pinned.path == initial_path
    assert desired_export_revision(pinned) == initial_revision
    assert (
        published_corpus_revision(
            replace(pinned, corpus_published_revision=initial_revision),
            version_id=pinned.version_id,
        )
        == initial_revision
    )

    promoted_source, artifacts, _ = authority()
    promoted = replace(
        promoted_source,
        doc_id=unconverted.doc_id,
        version_id=unconverted.version_id,
        content_hash=unconverted.content_hash,
        raw_uri=unconverted.raw_uri,
        mime="text/plain",
        family="text",
        title="Extracted Formal Title",
        placement_path="Operations/Logs",
        corpus_pinned_path=initial_path,
    )
    assert promoted.has_representation
    assert promoted.path == initial_path
    assert desired_export_revision(promoted) != initial_revision
    promoted_export = load_document_export(promoted, artifact_store=artifacts)
    assert promoted_export.path == initial_path
    names = {file.path for file in promoted_export.files}
    assert {"original.txt", "document.md", "reader.html", "pageindex.json"}.issubset(
        names
    )
    assert (
        len(
            [
                file
                for file in promoted_export.files
                if file.path.startswith("original.")
            ]
        )
        == 1
    )

    nav = render_navigation([promoted])
    assert "document/_index.md" in nav
    assert "document/operations/_index.md" not in nav
    assert (
        posixpath.basename(initial_path) + "/_index.md"
        in nav["document/_index.md"].decode()
    )
    assert "- [document](document/_index.md): 1 document(s)" in nav["llms.txt"].decode()


def test_files_only_navigation_and_git_link_boundary() -> None:
    log_doc = files_only_document(
        number=1, source_kind="git", source_ref="repo:logs/session.txt"
    )
    nav = render_navigation([log_doc])
    listing = nav["document/_index.md"].decode()
    assert posixpath.basename(log_doc.path) + "/_index.md" in listing
    assert "files only" in listing

    linking_source, artifacts, _ = authority(
        markdown=b"See [session log](../logs/session.txt) and [self](guide.md).\n"
    )
    linking = replace(
        linking_source, source_kind="git", source_ref="repo:docs/guide.md"
    )
    export = load_document_export(
        linking,
        artifact_store=artifacts,
        git_targets=lambda refs: (
            {log_doc.source_ref: log_doc} if log_doc.source_ref in refs else {}
        ),
    )
    reader = next(file for file in export.files if file.path == "reader.html")
    assert isinstance(reader, GeneratedFile)
    html_text = reader.content.decode()
    assert "session log" in html_text
    assert corpus_suffix(log_doc.doc_id) not in html_text


def test_corpus_document_rejects_partial_representation_and_invalid_pinned_path() -> (
    None
):
    source = files_only_document()
    with pytest.raises(ValueError, match="unconverted corpus document"):
        replace(source, markdown_uri="e0/fake.md")
    with pytest.raises(ValueError, match="missing required E0 artifact addresses"):
        load_document_export(
            replace(document(), markdown_uri=None), artifact_store=AuthorityStore()
        )
    with pytest.raises(ValueError, match="byte_size"):
        replace(source, byte_size=-1)

    other_suffix = corpus_suffix(UUID(int=99999))
    for bad in (
        f"document/session--{other_suffix}",
        f"unknown/session--{corpus_suffix(source.doc_id)}",
        f"document/../session--{corpus_suffix(source.doc_id)}",
        f"document/con--{corpus_suffix(source.doc_id)}",
        f"document/a/b/c/d/e/session--{corpus_suffix(source.doc_id)}",
        f"document/{'a' * 61}--{corpus_suffix(source.doc_id)}",
        f"document/{'t' * 49}/session--{corpus_suffix(source.doc_id)}",
    ):
        assert not is_valid_corpus_folder(bad, doc_id=source.doc_id)
        broken = replace(source, corpus_pinned_path=bad)
        with pytest.raises(ValueError, match="invalid corpus_pinned_path"):
            _ = broken.path
