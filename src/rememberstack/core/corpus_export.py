"""D155's pure reader projection: paths, inventories and bounded navigation.

Copied files are references to immutable authority, not buffered payloads. This
module neither reads objects nor publishes anything; pagination changes only
generated indexes, never the physical paths of documents or converter assets.
"""

import base64
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict
from dataclasses import dataclass
from datetime import datetime
import hashlib
import html
import json
import posixpath
import re
from typing import Final
from typing import Literal
import unicodedata
from urllib.parse import quote
from uuid import UUID

from rememberstack.core.format_registry import FAMILIES
from rememberstack.core.format_registry import family_for_mime
from rememberstack.core.format_registry import FORMAT_MIMES

CORPUS_BUILDER_VERSION: Final = "p3-reader-2026.11e:d155"
READER_PAGE: Final = "reader.html"
CORPUS_TYPES: Final = (
    "email",
    "chat",
    "image",
    "audio",
    "video",
    "pdf",
    "spreadsheet",
    "presentation",
    "document",
    "data",
    "other",
)
READER_ASSET_KINDS: Final = frozenset(
    {
        "embedded_image",
        "page_image",
        "keyframe",
        "thumbnail",
        "crop",
        "transcript",
        "annotation",
        "subtitle",
    }
)
PIPELINE_ASSET_KINDS: Final = frozenset({"provider_response"})
_RESERVED: Final = frozenset(
    {
        "_index.md",
        "llms.txt",
        "document.json",
        "document.md",
        READER_PAGE,
        "pageindex.json",
        "source_map.json",
        "media",
        "original",
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_LATIN_TRANSLITERATION: Final = str.maketrans(
    {"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th"}
)
_FAMILY_EXTENSIONS: Final = {
    "markdown": "md",
    "text": "txt",
    "other_text": "txt",
    "log": "log",
    "code": "txt",
    "config": "json",
    "html": "html",
    "ebook": "epub",
    "notebook": "ipynb",
    "email": "eml",
    "word": "docx",
    "presentation": "pptx",
    "pdf": "pdf",
    "spreadsheet": "xlsx",
    "delimited": "csv",
    "dataset": "parquet",
    "image": "png",
    "media": "mp3",
    "archive": "zip",
    "binary": "bin",
}
_EXTENSIONS: Final = {
    **{mime: extension for extension, mime in reversed(FORMAT_MIMES.items())},
    **{family.mime: _FAMILY_EXTENSIONS[family.name] for family in FAMILIES},
    "application/vnd.ms-outlook": "msg",
    "application/xhtml+xml": "html",
    "text/x-markdown": "md",
    "application/json": "json",
    "application/xml": "xml",
    "text/xml": "xml",
}


@dataclass(frozen=True)
class CorpusPolicy:
    """Versioned rendering inputs; radix fanout is at most 32."""

    member_limit: int = 150
    builder_version: str = CORPUS_BUILDER_VERSION

    def __post_init__(self) -> None:
        if self.member_limit < 32:
            raise ValueError("member_limit must accommodate the 32 radix branches")


DEFAULT_CORPUS_POLICY: Final = CorpusPolicy()


@dataclass(frozen=True, kw_only=True)
class CorpusDocument:
    """One served document, selected within a consistent database read.

    A converted reading carries both ``representation_id`` and
    ``structure_generation_id`` along with its E0 artifact addresses. A served
    ``files_only`` original (D185) leaves all representation/structure fields
    ``None`` and exports only the original, ``document.json`` and ``_index.md``.
    """

    doc_id: UUID
    version_id: UUID
    representation_id: UUID | None
    structure_generation_id: UUID | None
    version_no: int
    source_kind: str
    source_ref: str | None
    source_uri: str | None
    source_date: datetime | None
    title: str | None
    file_name: str | None
    lineage_title: str | None
    mime: str
    family: str
    route: str | None
    content_hash: str
    raw_uri: str
    markdown_uri: str | None
    markdown_hash: str | None
    conversion_uri: str | None
    manifest_hash: str | None
    pageindex_uri: str | None
    placement_path: str | None
    root_summary: str | None
    byte_size: int | None = None
    corpus_pinned_path: str | None = None
    corpus_published_revision: str | None = None

    def __post_init__(self) -> None:
        rep_fields = (
            self.representation_id,
            self.structure_generation_id,
            self.route,
            self.markdown_uri,
            self.markdown_hash,
            self.conversion_uri,
            self.manifest_hash,
            self.pageindex_uri,
        )
        if self.representation_id is None:
            if any(value is not None for value in rep_fields):
                raise ValueError(
                    "unconverted corpus document must not carry representation fields"
                )
        elif any(value is None for value in rep_fields):
            raise ValueError(
                "converted corpus document must carry all representation fields"
            )
        if self.byte_size is not None and self.byte_size < 0:
            raise ValueError("corpus document byte_size must be non-negative")

    @property
    def has_representation(self) -> bool:
        """Whether this served document has a completed E0 reading."""
        return self.representation_id is not None

    @property
    def display_title(self) -> str:
        return next(
            (
                value
                for value in (self.title, self.file_name, self.lineage_title)
                if value and value.strip()
            ),
            "Untitled document",
        )

    @property
    def path(self) -> str:
        if self.corpus_pinned_path is not None:
            if not is_valid_corpus_folder(self.corpus_pinned_path, doc_id=self.doc_id):
                raise ValueError(
                    f"invalid corpus_pinned_path: {self.corpus_pinned_path!r}"
                )
            return self.corpus_pinned_path
        parts = (
            corpus_type(self),
            *corpus_topics(self.placement_path),
            f"{title_slug(self.display_title)}--{corpus_suffix(self.doc_id)}",
        )
        return "/".join(parts)


@dataclass(frozen=True, kw_only=True)
class CopyFile:
    """A document-relative reader file, streamed from its recorded URI."""

    path: str
    store: Literal["raw", "artifacts"]
    uri: str
    sha256: str
    kind: str
    media_type: str
    locators: tuple[dict[str, object], ...] = ()
    description: str | None = None


@dataclass(frozen=True)
class GeneratedFile:
    """Deterministic bytes, relative to the containing export."""

    path: str
    content: bytes

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content).hexdigest()


@dataclass(frozen=True)
class DocumentExport:
    """The desired folder; no publication or successful marker is implied."""

    document: CorpusDocument
    revision: str
    files: tuple[CopyFile | GeneratedFile, ...]

    @property
    def path(self) -> str:
        return self.document.path


_SLUG_PATTERN: Final = r"[a-z0-9]+(?:-[a-z0-9]+)*"
_CORPUS_PARENT_PATTERN: Final = (
    rf"(?:{'|'.join(CORPUS_TYPES)})(?:/{_SLUG_PATTERN}){{0,4}}"
)
CORPUS_FOLDER_PATTERN: Final = re.compile(
    rf"{_CORPUS_PARENT_PATTERN}/{_SLUG_PATTERN}--[0-9a-f]{{24}}"
)


def corpus_suffix(doc_id: UUID) -> str:
    """A scrub-independent 96-bit suffix, with no stored allocation."""
    return hashlib.sha256(doc_id.bytes).hexdigest()[:24]


def is_valid_corpus_folder(path: str, *, doc_id: UUID) -> bool:
    """Verify a persisted folder path matches the safe grammar and this doc_id."""
    if not CORPUS_FOLDER_PATTERN.fullmatch(path):
        return False
    if not path.endswith("--" + corpus_suffix(doc_id)):
        return False
    parts = path.split("/")
    leaf_slug = parts[-1].rsplit("--", 1)[0]
    if leaf_slug in _RESERVED:
        return False
    return all(topic not in _RESERVED for topic in parts[1:-1])


def _normalize(value: str, limit: int) -> str:
    normalized = (
        unicodedata.normalize("NFKD", value).lower().translate(_LATIN_TRANSLITERATION)
    )
    normalized = "".join(
        character for character in normalized if not unicodedata.combining(character)
    )
    return re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")[:limit].rstrip("-")


def title_slug(title: str) -> str:
    """ASCII-only leaf title; the suffix supplies document identity."""
    slug = _normalize(title, 60)
    return slug if slug and slug not in _RESERVED else "untitled"


def corpus_topics(hint: str | None) -> tuple[str, ...]:
    """Reject an unsafe persisted hint as a whole; null means no topic.

    Placement is currently stored as a slash-separated text value. Splitting
    happens before normalization, so compatibility characters cannot smuggle
    separators into a component.
    """
    if hint is None:
        return ()
    parts = hint.split("/")
    if not 1 <= len(parts) <= 4:
        return ()
    result = []
    for part in parts:
        normalized = unicodedata.normalize("NFKC", part).lower()
        slug = _normalize(part, 48)
        if (
            not slug
            or normalized.strip() in {".", ".."}
            or "/" in normalized
            or "\\" in normalized
            or normalized.strip() in _RESERVED
            or slug in _RESERVED
            or normalized.startswith("~")
        ):
            return ()
        result.append(slug)
    return tuple(result)


def corpus_type(document: CorpusDocument) -> str:
    """Ordered matches use stored facts about the item, never its filename.

    The explicit email/chat kinds identify messages themselves. A fetcher name
    such as gmail, or a parent's attaches reference, does not classify a file.
    Its own MIME, family and route still identify an independently ingested PDF.
    """
    mime = document.mime.split(";", 1)[0].strip().lower()
    family = document.family or family_for_mime(mime=mime).name
    source = document.source_kind
    if (
        source in {"email", "email_thread"}
        or family == "email"
        or mime in {"message/rfc822", "application/vnd.ms-outlook"}
        or document.route in {"email", "msg"}
    ):
        return "email"
    if source in {"chat", "chat_thread", "message_thread", "conversation"} or (
        document.route in {"chat", "conversation"}
    ):
        return "chat"
    if mime.startswith("image/") or family == "image":
        return "image"
    # The media family shares the generic card route; its MIME carries the subtype.
    for kind in ("audio", "video"):
        if mime.startswith(f"{kind}/"):
            return kind
    if mime == "application/pdf" or family == "pdf":
        return "pdf"
    if family in {"spreadsheet", "delimited"}:
        return "spreadsheet"
    if family == "presentation":
        return "presentation"
    if family in {"text", "markdown", "html", "word", "notebook", "ebook"}:
        return "document"
    if family in {"dataset", "code", "config", "archive", "log", "other_text"}:
        return "data"
    # Binary and media without an audio/video MIME have no known specific type.
    return "other"


def original_name(mime: str) -> str:
    """Use a registry extension, never a caller's filename suffix."""
    return "original." + _EXTENSIONS.get(mime.split(";", 1)[0].strip().lower(), "bin")


def json_bytes(value: object) -> bytes:
    """Canonical UTF-8 for hashes and public metadata; no volatile fields."""

    def encode(item: object) -> str:
        if isinstance(item, UUID):
            return str(item)
        if isinstance(item, datetime):
            return item.isoformat()
        raise TypeError(f"Cannot encode {type(item).__name__}")

    return (
        json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            default=encode,
        )
        + "\n"
    ).encode("utf-8")


def corpus_policy_version(policy: CorpusPolicy = DEFAULT_CORPUS_POLICY) -> str:
    """One component identity per builder policy, never per publication event."""
    return (
        policy.builder_version
        + ":"
        + hashlib.sha256(json_bytes(asdict(policy))).hexdigest()
    )


def desired_export_revision(
    document: CorpusDocument, *, policy: CorpusPolicy = DEFAULT_CORPUS_POLICY
) -> str:
    """Compute the desired identity using DB inputs only, with no object IO.

    E0's recorded manifest hash covers the source map, asset inventory/hashes
    and reader disclosure. The active structure id and recorded immutable URI
    identify its exact PageIndex. Neither inventories nor suffixes need another
    durable table. Object integrity remains the reader/publisher's responsibility.
    """
    facts = asdict(document)
    facts.pop("corpus_published_revision")
    facts.pop("corpus_pinned_path")
    facts.pop("byte_size")
    # A pending edition can change the lineage's best-effort title. Only the
    # displayed reading's chosen title and normalized topic affect its export.
    facts["title"] = document.display_title
    facts.pop("file_name")
    facts.pop("lineage_title")
    facts["placement_path"] = corpus_topics(document.placement_path)
    return hashlib.sha256(
        json_bytes({"policy": asdict(policy), "document": facts, "path": document.path})
    ).hexdigest()


def published_corpus_revision(
    document: CorpusDocument,
    *,
    version_id: UUID,
    policy: CorpusPolicy = DEFAULT_CORPUS_POLICY,
) -> str | None:
    """The shared path/readiness guard for one requested served reading.

    A marker certifies publication of the current inputs once. It does not
    certify a whole-tree snapshot or independently restored object storage.
    """
    if document.version_id != version_id or document.corpus_published_revision is None:
        return None
    revision = desired_export_revision(document, policy=policy)
    return revision if document.corpus_published_revision == revision else None


def render_document(
    document: CorpusDocument,
    *,
    files: Iterable[CopyFile],
    reader: bytes | None,
    disclosure: dict[str, object] | None,
    policy: CorpusPolicy = DEFAULT_CORPUS_POLICY,
) -> DocumentExport:
    """Inventory either a converted E0 reading or an unconverted files_only original."""
    copies = tuple(sorted(files, key=lambda file: file.path))
    revision = desired_export_revision(document, policy=policy)
    inventory = [
        {
            key: value
            for key, value in asdict(file).items()
            if key not in {"store", "uri"}
        }
        for file in copies
    ]
    if document.has_representation:
        if reader is None or disclosure is None:
            raise ValueError(
                "converted corpus document requires rendered reader and disclosure"
            )
        reader_page = GeneratedFile(READER_PAGE, reader)
        inventory.append(
            {
                "path": reader_page.path,
                "kind": "reader",
                "media_type": "text/html",
                "sha256": reader_page.sha256,
            }
        )
        metadata: dict[str, object] = {
            "doc_id": document.doc_id,
            "suffix": corpus_suffix(document.doc_id),
            "version_id": document.version_id,
            "version_no": document.version_no,
            "representation_id": document.representation_id,
            "structure_generation_id": document.structure_generation_id,
            "title": document.display_title,
            "type": corpus_type(document),
            "topics": corpus_topics(document.placement_path),
            "source_kind": document.source_kind,
            "source_ref": document.source_ref,
            "source_uri": document.source_uri,
            "source_date": document.source_date,
            "original_mime": document.mime,
            "original_sha256": document.content_hash,
            "export_revision": revision,
            "builder_policy": asdict(policy),
            "files": inventory,
            **disclosure,
        }
        intro = [
            f"# {_cell(document.display_title)}",
            "",
            "State: ready",
            "",
            f"doc_id: {document.doc_id}",
            f"Displayed version: {document.version_id}",
            f"Export revision: {revision}",
            f"Source date: {_cell(_date(document))}",
            "",
            _cell(document.root_summary or "no summary"),
            "",
            f"[Read the document]({READER_PAGE}).",
            "The original and reader files belong to the displayed completed reading.",
            "Derivation labels, coverage gaps and warnings are in [document.json](document.json).",
            "Source offsets are into the exact `document.md` copy. The reading may contain model-derived text.",
            "",
            "[Parent](../_index.md)",
            "",
        ]
        extra_generated: tuple[GeneratedFile, ...] = (reader_page,)
    else:
        if reader is not None or disclosure is not None:
            raise ValueError(
                "unconverted corpus document must not include reader or conversion disclosure"
            )
        if len(copies) != 1 or copies[0].kind != "original":
            raise ValueError(
                "unconverted corpus document must export only its original file"
            )
        original_path = copies[0].path
        metadata = {
            "doc_id": document.doc_id,
            "suffix": corpus_suffix(document.doc_id),
            "version_id": document.version_id,
            "version_no": document.version_no,
            "representation_id": None,
            "structure_generation_id": None,
            "title": document.display_title,
            "type": corpus_type(document),
            "topics": (),
            "source_kind": document.source_kind,
            "source_ref": document.source_ref,
            "source_uri": document.source_uri,
            "source_date": document.source_date,
            "original_mime": document.mime,
            "original_sha256": document.content_hash,
            "export_revision": revision,
            "builder_policy": asdict(policy),
            "files": inventory,
        }
        intro = [
            f"# {_cell(document.display_title)}",
            "",
            "State: ready",
            "",
            f"doc_id: {document.doc_id}",
            f"Displayed version: {document.version_id}",
            f"Export revision: {revision}",
            f"Source date: {_cell(_date(document))}",
            "",
            "Files only: original stored without conversion, summary, or search index.",
            "",
            f"[Open the original]({original_path}).",
            "The original belongs to the displayed stored version; no derived reading is published.",
            "File inventory and hashes are in [document.json](document.json).",
            "",
            "[Parent](../_index.md)",
            "",
        ]
        extra_generated = ()
    indexes = render_document_indexes(
        ((file["path"], file["kind"], file["sha256"]) for file in inventory),
        intro=intro,
        policy=policy,
    )
    generated = (
        GeneratedFile("document.json", json_bytes(metadata)),
        *(GeneratedFile(path, content) for path, content in sorted(indexes.items())),
    )
    return DocumentExport(document, revision, (*copies, *extra_generated, *generated))


def render_document_indexes(
    files: Iterable[tuple[str, str, str]],
    *,
    intro: Iterable[str] = (),
    policy: CorpusPolicy = DEFAULT_CORPUS_POLICY,
) -> dict[str, bytes]:
    """Page (path, kind, SHA-256) rows; paths alone determine page membership."""
    entries = [
        _Member(
            key="a:" + hashlib.sha256(path.encode()).hexdigest(),
            title=path,
            target=path,
            count=1,
            details=(kind, sha256),
        )
        for path, kind, sha256 in files
    ]
    entries.append(
        _Member(
            key="a:metadata",
            title="document.json",
            target="document.json",
            count=1,
            details=("reader inventory", ""),
        )
    )
    return _render_pages(
        "", entries, ("File", "Kind", "SHA-256"), policy.member_limit, intro=list(intro)
    )


@dataclass(frozen=True)
class _Member:
    key: str
    title: str
    target: str
    count: int
    details: tuple[str, ...]


def _cell(value: str) -> str:
    # HTML entities also keep raw HTML and Markdown syntax out of table cells.
    escaped = html.escape(" ".join(value.split()), quote=True)
    return re.sub(r"([\\|`*\[\]{}_])", lambda match: f"&#{ord(match[0])};", escaped)


def _link(directory: str, target: str) -> str:
    return quote(posixpath.relpath(target, directory or "."), safe="/.-~")


def _sort(member: _Member) -> tuple[str, str]:
    return unicodedata.normalize("NFKC", member.title).lower(), member.key


def _render_pages(
    directory: str,
    members: list[_Member],
    headers: tuple[str, ...],
    limit: int,
    *,
    intro: list[str],
) -> dict[str, bytes]:
    """Compressed base32 radix pages; no depth escape accepting a wide leaf."""
    pages: dict[str, bytes] = {}

    def render(path: str, entries: list[_Member], lead: list[str]) -> None:
        rows = entries
        if len(entries) > limit:
            encoded = [
                (
                    base64.b32encode(member.key.encode() + b"\0")
                    .decode()
                    .rstrip("=")
                    .lower(),
                    member,
                )
                for member in entries
            ]
            if len({key for key, _ in encoded}) != len(encoded):
                raise ValueError("duplicate corpus navigation key")
            depth = (
                len(posixpath.basename(path).removeprefix("~")) + 1
                if path != directory
                else 1
            )
            while len({key[:depth] for key, _ in encoded}) == 1:
                depth += 1
            groups: dict[str, list[_Member]] = defaultdict(list)
            for key, member in encoded:
                groups[key[:depth]].append(member)
            rows = []
            for prefix, group in sorted(groups.items()):
                # One reserved subtree makes obsolete pages listable without
                # enumerating any physical document/topic folders beside it.
                child = posixpath.join(path, "~", prefix)
                count = sum(member.count for member in group)
                rows.append(
                    _Member(
                        "p:" + prefix,
                        prefix,
                        child + "/_index.md",
                        count,
                        tuple(
                            "page"
                            if name == "Kind"
                            else str(count)
                            if name == "Documents"
                            else ""
                            for name in headers[1:]
                        ),
                    )
                )
                render(
                    child,
                    group,
                    [
                        f"# Navigation page {prefix}",
                        "",
                        f"{count} member(s) in this subtree.",
                        "",
                        f"[Parent]({_link(child, posixpath.join(path, '_index.md'))})",
                        "",
                    ],
                )
        lines = [
            *lead,
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" for _ in headers) + " |",
        ]
        for member in sorted(rows, key=_sort):
            cells = [
                f"[{_cell(member.title)}]({_link(path, member.target)})",
                *(_cell(value) for value in member.details),
            ]
            lines.append("| " + " | ".join(cells) + " |")
        pages[posixpath.join(path, "_index.md")] = ("\n".join(lines) + "\n").encode()

    render(directory, members, intro)
    return pages


def _date(document: CorpusDocument) -> str:
    return document.source_date.isoformat() if document.source_date else "unknown"


def render_navigation(
    documents: Iterable[CorpusDocument],
    *,
    policy: CorpusPolicy = DEFAULT_CORPUS_POLICY,
    ancestors: set[str] | None = None,
) -> dict[str, bytes]:
    """Render DB membership, optionally only a complete affected ancestor chain.

    Stream selections for counts, retaining members only for requested indexes
    and their immediate topic rows. Unrelated navigation is never rendered.
    """
    directories: dict[str, list[_Member]] = {
        "": [],
        **{kind: [] for kind in CORPUS_TYPES},
    }
    counts: dict[str, int] = defaultdict(int)
    for document in documents:
        parent = posixpath.dirname(document.path)
        if ancestors is None or parent in ancestors:
            directories.setdefault(parent, []).append(
                _Member(
                    "d:" + corpus_suffix(document.doc_id),
                    document.display_title,
                    document.path + "/_index.md",
                    1,
                    (
                        "document",
                        "1",
                        str(document.doc_id),
                        document.source_kind,
                        _date(document),
                        str(document.version_id),
                        document.root_summary
                        or (
                            "no summary"
                            if document.has_representation
                            else "files only"
                        ),
                    ),
                )
            )
        while parent:
            if (
                ancestors is None
                or parent in ancestors
                or posixpath.dirname(parent) in ancestors
            ):
                directories.setdefault(parent, [])
                counts[parent] += 1
            parent = posixpath.dirname(parent)
        counts[""] += 1
    for directory in sorted(directories):
        if not directory:
            continue
        parent = posixpath.dirname(directory)
        name = posixpath.basename(directory)
        if ancestors is not None and parent not in ancestors:
            continue
        directories[parent].append(
            _Member(
                "t:" + name,
                name,
                directory + "/_index.md",
                counts[directory],
                (
                    "topic" if parent else "type",
                    str(counts[directory]),
                    "",
                    "",
                    "",
                    "",
                    "",
                ),
            )
        )
    result: dict[str, bytes] = {}
    headers = (
        "Name",
        "Kind",
        "Documents",
        "doc_id",
        "Source",
        "Date",
        "Version",
        "Summary",
    )
    for directory, members in sorted(directories.items()):
        if ancestors is not None and directory not in ancestors:
            continue
        intro = [
            f"# {directory or 'Corpus'}",
            "",
            f"Directory: {directory or '/'}",
            "",
            f"{counts[directory]} document(s) in this subtree.",
            "",
        ]
        if directory:
            intro.extend(["[Parent](../_index.md)", ""])
        result.update(
            _render_pages(directory, members, headers, policy.member_limit, intro=intro)
        )
    lines = [
        "# Corpus reader",
        "",
        "One completed reading per live document.",
        "",
        "Read type/topic/navigation _index.md, then a folder's _index.md, then reader.html or its original.",
        "New stored uploads leave the served reading intact until processing completes.",
        "Folders move when type, topic or title changes. Store doc_id and re-resolve through MCP p3_path.",
        "Offline lookup: sha256(doc_id.bytes).hexdigest()[:24], then",
        "find <root> -type d -name '*--<suffix>'",
        "The suffix is the only stable part of a folder path; navigation pages do not move folders.",
        "Verify doc_id and displayed version in document.json.",
        "Files are individually complete; this tree is not a point-in-time snapshot.",
        "",
    ]
    lines.extend(
        f"- [{kind}]({kind}/_index.md): {counts[kind]} document(s)"
        for kind in CORPUS_TYPES
    )
    result["llms.txt"] = ("\n".join(lines) + "\n").encode()
    return result
