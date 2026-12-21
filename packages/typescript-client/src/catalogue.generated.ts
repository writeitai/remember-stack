/* Generated from Python; regenerate with npm run generate. */
export default {
  "ingestWithoutPath": {
    "additionalProperties": false,
    "oneOf": [
      {
        "not": {
          "anyOf": [
            {
              "required": [
                "content_base64"
              ]
            }
          ]
        },
        "required": [
          "text",
          "filename"
        ]
      },
      {
        "not": {
          "anyOf": [
            {
              "required": [
                "text"
              ]
            }
          ]
        },
        "required": [
          "content_base64",
          "filename"
        ]
      }
    ],
    "properties": {
      "allow_forgotten": {
        "default": false,
        "description": "Add back content of a forgotten document. Set it only after the user confirms; without it such content is refused with document_forgotten.",
        "type": "boolean"
      },
      "content_base64": {
        "description": "Standard base64-encoded bytes (no data: URL prefix). Mutually exclusive with path and text. Requires filename. Use for binary; for plain text prefer text.",
        "minLength": 1,
        "type": "string"
      },
      "effective_from": {
        "description": "Optional start (inclusive) of the period this version's text is in force. Requires source_kind/source_ref and versioning_mode snapshot. Include a UTC offset.",
        "format": "date-time",
        "type": "string"
      },
      "effective_until": {
        "description": "Optional end (exclusive) of that period with a UTC offset. Requires effective_from. Omit it to last until the next declared start.",
        "format": "date-time",
        "type": "string"
      },
      "filename": {
        "description": "Required when text or content_base64 is used. Optional with path (defaults to the path basename). Does not change mime inference for path mode \u2014 mime follows the real path name unless mime is set.",
        "maxLength": 512,
        "minLength": 1,
        "type": "string"
      },
      "mime": {
        "description": "Optional; an explicit value always wins. Default: for path, inferred from the real path name; for content_base64, inferred from filename (.md \u2192 text/markdown, .pdf \u2192 application/pdf, .png \u2192 image/png, \u2026), else application/octet-stream; for text, a text/* type inferred from filename, else text/plain.",
        "maxLength": 255,
        "minLength": 1,
        "type": "string"
      },
      "processing": {
        "description": "Optional level: files_only (mount original without conversion/AI), sources (passage search), or full (all stages).",
        "enum": [
          "files_only",
          "sources",
          "full"
        ],
        "type": "string"
      },
      "source_kind": {
        "description": "Lineage class (e.g. agent, cli, feeder). Must be paired with source_ref. Prefer setting this for durable agent memory.",
        "maxLength": 128,
        "minLength": 1,
        "type": "string"
      },
      "source_modified_at": {
        "description": "Optional ISO 8601 timestamp with a UTC offset. Requires source_kind/source_ref.",
        "type": "string"
      },
      "source_ref": {
        "description": "Stable id within source_kind. Reuse creates a new version of the same document when bytes change (engine D55 / SDK contract).",
        "maxLength": 512,
        "minLength": 1,
        "type": "string"
      },
      "source_version_ref": {
        "description": "Optional upstream revision label. Requires source_kind/source_ref.",
        "maxLength": 512,
        "minLength": 1,
        "type": "string"
      },
      "tags": {
        "description": "Optional registered tags (name or tag_id) to add to the document. Call list_tags to see which exist.",
        "items": {
          "maxLength": 512,
          "minLength": 1,
          "type": "string"
        },
        "maxItems": 64,
        "type": "array",
        "uniqueItems": true
      },
      "text": {
        "description": "UTF-8 document body. Mutually exclusive with path and content_base64. Requires filename.",
        "minLength": 1,
        "type": "string"
      },
      "title": {
        "description": "Optional human title forwarded to the engine.",
        "maxLength": 512,
        "type": "string"
      },
      "version_key": {
        "description": "Optional immutable name for this version, unique within the document (e.g. an edition id). A new key always creates a version; an existing key is refused unless it re-sends the latest version's bytes. Requires source_kind/source_ref.",
        "maxLength": 512,
        "minLength": 1,
        "type": "string"
      },
      "versioning_mode": {
        "default": "snapshot",
        "description": "Requires source_kind/source_ref when not snapshot.",
        "enum": [
          "snapshot",
          "living"
        ],
        "type": "string"
      }
    },
    "type": "object"
  },
  "projectArgument": {
    "description": "Which project's memory to use, by id or name. Omit it to use the default project.",
    "maxLength": 200,
    "minLength": 1,
    "type": "string"
  },
  "tools": [
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Store a document into this deployment's memory (E0 write). Returns a version_id immediately; indexing is asynchronous and may take minutes. Do NOT call assured recall expecting indexed content until pipeline_readiness reports ready=true (except files_only or parked=\"no_route\", which do not wait on conversion). Prefer source_kind + stable source_ref for durable memory; omit both only for one-shot ingest. Supply exactly one body: text, content_base64, or path (only when offered and REMEMBERSTACK_MCP_INGEST_ROOTS is configured; symlink escapes and non-regular files are rejected). Empty or oversized bodies map to empty_body / body_too_large. version_key and effective_from/effective_until require source_kind/source_ref (UTC offset timestamps). tags adds registered tags (unregistered tags fail with unknown_tag). document_forgotten means the content was forgotten: tell the user and set allow_forgotten=true only after the user confirms. processing optionally selects \"files_only\" (read-only mount without conversion/AI), \"sources\" (passage search without claims/facts), or \"full\" (all stages); omit for the deployment default or existing named-source policy.",
      "destructive": false,
      "http_route": "POST /ingest",
      "input_schema": {
        "additionalProperties": false,
        "oneOf": [
          {
            "not": {
              "anyOf": [
                {
                  "required": [
                    "text"
                  ]
                },
                {
                  "required": [
                    "content_base64"
                  ]
                }
              ]
            },
            "required": [
              "path"
            ]
          },
          {
            "not": {
              "anyOf": [
                {
                  "required": [
                    "path"
                  ]
                },
                {
                  "required": [
                    "content_base64"
                  ]
                }
              ]
            },
            "required": [
              "text",
              "filename"
            ]
          },
          {
            "not": {
              "anyOf": [
                {
                  "required": [
                    "path"
                  ]
                },
                {
                  "required": [
                    "text"
                  ]
                }
              ]
            },
            "required": [
              "content_base64",
              "filename"
            ]
          }
        ],
        "properties": {
          "allow_forgotten": {
            "default": false,
            "description": "Add back content of a forgotten document. Set it only after the user confirms; without it such content is refused with document_forgotten.",
            "type": "boolean"
          },
          "content_base64": {
            "description": "Standard base64-encoded bytes (no data: URL prefix). Mutually exclusive with path and text. Requires filename. Use for binary; for plain text prefer text.",
            "minLength": 1,
            "type": "string"
          },
          "effective_from": {
            "description": "Optional start (inclusive) of the period this version's text is in force. Requires source_kind/source_ref and versioning_mode snapshot. Include a UTC offset.",
            "format": "date-time",
            "type": "string"
          },
          "effective_until": {
            "description": "Optional end (exclusive) of that period with a UTC offset. Requires effective_from. Omit it to last until the next declared start.",
            "format": "date-time",
            "type": "string"
          },
          "filename": {
            "description": "Required when text or content_base64 is used. Optional with path (defaults to the path basename). Does not change mime inference for path mode \u2014 mime follows the real path name unless mime is set.",
            "maxLength": 512,
            "minLength": 1,
            "type": "string"
          },
          "mime": {
            "description": "Optional; an explicit value always wins. Default: for path, inferred from the real path name; for content_base64, inferred from filename (.md \u2192 text/markdown, .pdf \u2192 application/pdf, .png \u2192 image/png, \u2026), else application/octet-stream; for text, a text/* type inferred from filename, else text/plain.",
            "maxLength": 255,
            "minLength": 1,
            "type": "string"
          },
          "path": {
            "description": "Local filesystem path readable by this MCP process, only when REMEMBERSTACK_MCP_INGEST_ROOTS is configured. Mutually exclusive with text and content_base64. Path is resolved fully; symlink escape outside a configured root is rejected. Must be a regular file (not a directory, FIFO, or device). Size is checked before read. Filename defaults to the path basename; mime is inferred from the real path name unless mime is supplied (SDK parity).",
            "minLength": 1,
            "type": "string"
          },
          "processing": {
            "description": "Optional level: files_only (mount original without conversion/AI), sources (passage search), or full (all stages).",
            "enum": [
              "files_only",
              "sources",
              "full"
            ],
            "type": "string"
          },
          "source_kind": {
            "description": "Lineage class (e.g. agent, cli, feeder). Must be paired with source_ref. Prefer setting this for durable agent memory.",
            "maxLength": 128,
            "minLength": 1,
            "type": "string"
          },
          "source_modified_at": {
            "description": "Optional ISO 8601 timestamp with a UTC offset. Requires source_kind/source_ref.",
            "type": "string"
          },
          "source_ref": {
            "description": "Stable id within source_kind. Reuse creates a new version of the same document when bytes change (engine D55 / SDK contract).",
            "maxLength": 512,
            "minLength": 1,
            "type": "string"
          },
          "source_version_ref": {
            "description": "Optional upstream revision label. Requires source_kind/source_ref.",
            "maxLength": 512,
            "minLength": 1,
            "type": "string"
          },
          "tags": {
            "description": "Optional registered tags (name or tag_id) to add to the document. Call list_tags to see which exist.",
            "items": {
              "maxLength": 512,
              "minLength": 1,
              "type": "string"
            },
            "maxItems": 64,
            "type": "array",
            "uniqueItems": true
          },
          "text": {
            "description": "UTF-8 document body. Mutually exclusive with path and content_base64. Requires filename.",
            "minLength": 1,
            "type": "string"
          },
          "title": {
            "description": "Optional human title forwarded to the engine.",
            "maxLength": 512,
            "type": "string"
          },
          "version_key": {
            "description": "Optional immutable name for this version, unique within the document (e.g. an edition id). A new key always creates a version; an existing key is refused unless it re-sends the latest version's bytes. Requires source_kind/source_ref.",
            "maxLength": 512,
            "minLength": 1,
            "type": "string"
          },
          "versioning_mode": {
            "default": "snapshot",
            "description": "Requires source_kind/source_ref when not snapshot.",
            "enum": [
              "snapshot",
              "living"
            ],
            "type": "string"
          }
        },
        "type": "object"
      },
      "name": "ingest",
      "permission": "memory:write",
      "title": "Save a document",
      "tool_version": 5
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Inspect whether one or more document version_ids have finished the requested pipeline and serving capabilities and are safe to recall. Call after ingest with the returned version_id. ready=true means assured recall operations may see the content (subject to retrieval relevance). require must explicitly name all four capabilities: pipeline, p1, live_graph, and p3. For ordinary recall polling require pipeline, p1, and live_graph, but set p3=false unless a published CorpusFS snapshot is part of the caller's contract. The live graph is PostgreSQL state and never waits for a projection build. Terminal stop: if any stages[].status is dead_letter, STOP polling and report the version_id and that stage to the user \u2014 a dead-lettered stage has used all its retries and never becomes ready by waiting. status=failed is NOT terminal: the last attempt failed and a retry is scheduled with back-off, so keep polling and describe it as retrying. Bounded poll: wait ~30s after ingest, then poll every 30\u201360s with mild back-off (floor ~15s). After ~20\u201330 minutes without ready=true and without a dead_letter stage, stop and escalate to the operator (include version_id and last stages[]). An ingest that returned created=false started no new run, but an earlier run of the same bytes may still be processing: poll that version_id the same way.",
      "destructive": false,
      "http_route": "POST /readiness",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "require": {
            "additionalProperties": false,
            "description": "Exhaustive capability request. Ordinary recall polling uses pipeline=true, p1=true, live_graph=true, p3=false.",
            "properties": {
              "live_graph": {
                "type": "boolean"
              },
              "p1": {
                "type": "boolean"
              },
              "p3": {
                "type": "boolean"
              },
              "pipeline": {
                "type": "boolean"
              }
            },
            "required": [
              "pipeline",
              "p1",
              "live_graph",
              "p3"
            ],
            "type": "object"
          },
          "version_ids": {
            "description": "Document version UUIDs from ingest.",
            "items": {
              "minLength": 1,
              "type": "string"
            },
            "maxItems": 1000,
            "minItems": 1,
            "type": "array"
          }
        },
        "required": [
          "version_ids",
          "require"
        ],
        "type": "object"
      },
      "name": "pipeline_readiness",
      "permission": "memory:read",
      "title": "Check document readiness",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Archive one document: the memory stops believing it but keeps it readable as history. Use when the user says a document no longer holds (a dead plan, an outdated policy, a replaced price list) \u2014 never to tidy up, and never to change one fact (ingest a correcting document instead). Takes the doc_id that ingest returned or that a claim or source cites. The effect is immediate: its claims stop counting as evidence and facts that no other document supports are closed; facts other documents also support stay. The document leaves search, context and the document list unless a call sets include_archived; it is not erased. unarchive_document undoes it exactly, and a changed version of the document brings it back. Returns archived_at, claims_retired, relations_closed and observations_closed; a repeat returns the same archived_at with zero counts. A document_not_found error means the id is unknown: do not retry it.",
      "destructive": false,
      "http_route": "POST /documents/{doc_id}/archive",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "doc_id": {
            "description": "The document's UUID (doc_id), as ingest returned it.",
            "minLength": 1,
            "type": "string"
          }
        },
        "required": [
          "doc_id"
        ],
        "type": "object"
      },
      "name": "archive_document",
      "permission": "memory:write",
      "title": "Archive a document",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Undo an archive exactly: the document's claims count as evidence again and the facts its archive closed reopen when they have support again. Use only when the user says an archived document holds again. Takes the archived document's doc_id. Its only model call is a best-effort refresh of the entity profiles whose facts changed. Returns claims_restored and facts_reopened; a document that is not archived returns zero counts. A document_not_found error means the id is unknown: do not retry it.",
      "destructive": false,
      "http_route": "POST /documents/{doc_id}/unarchive",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "doc_id": {
            "description": "The document's UUID (doc_id), as ingest returned it.",
            "minLength": 1,
            "type": "string"
          }
        },
        "required": [
          "doc_id"
        ],
        "type": "object"
      },
      "name": "unarchive_document",
      "permission": "memory:write",
      "title": "Restore an archived document",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": true,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Forget one document: erase it and everything derived only from it, for good. Use only when the user asks to forget or erase a specific document (it should never have been stored, or must not be kept). Before calling, confirm with the user, naming the document; then pass confirm=true. Never use it to tidy up or to correct a fact (ingest a correcting document instead). Takes the doc_id that ingest returned or that a claim or source cites. The effect is immediate: the document leaves every search, fact, list and SQL result and its doc_id answers as unknown. Copies derived from it are then erased in the background; facts other documents also support stay, reworded from what survives. There is no undo. Returns the forget record: forget_id, doc_id, status (erasing, waiting_for_redaction while an authored knowledge page still cites it, then complete) and requested_at; forgetting the same document again returns the same record. A document_not_found error means the id is unknown: do not retry it.",
      "destructive": true,
      "http_route": "POST /documents/{doc_id}/forget",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "confirm": {
            "const": true,
            "description": "Must be true: set it only after the user confirmed that this document is to be forgotten."
          },
          "doc_id": {
            "description": "The document's UUID (doc_id), as ingest returned it.",
            "minLength": 1,
            "type": "string"
          }
        },
        "required": [
          "doc_id",
          "confirm"
        ],
        "type": "object"
      },
      "name": "forget_document",
      "permission": "memory:write",
      "title": "Erase a document",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Find files: documents by name, metadata and content. Use it when the user names or describes a file (\"find Q3_sales_2025.xlsx\", \"the audit report from last spring\", \"emails from Alice\") rather than asking about its content. query matches every name a document was stored under (file name, title, source path; old names too after a rename; partial and misspelled names work) and its text. Filters narrow by family (text, markdown, html, pdf, image, audio, video, office, other), authors, recipients (a name or an address; \"alice\" matches \"Alice Novak\"), created/modified date ranges, language, thread_ref, doc_ids and tags (registered caller tags: {\"all\": [...], \"any\": [...], \"none\": [...]}; call list_tags to see which exist). Archived documents are left out unless include_archived is true; each one returned has archived_at. Each result is a document judged by its current version (versions=\"all\" searches every live version and returns the newest match); it carries doc_id, version_id, file_name, title, family, processing status, authors, recipients, dates and a short overview when one exists. p3_path is the relative corpus folder only when this version is served and its current export has a matching publication marker; otherwise null, including historical, raw-only, updating or failed publications. served_version describes authority currency independently of publication. Resolve with doc_ids again after type/topic/title moves. Offline, compute sha256(UUID(doc_id).bytes).hexdigest()[:24], then run find <root> -type d -name '*--<suffix>'; only the suffix is stable. Verify doc_id and displayed version in document.json. For historical or no-edition-in-force selections retain exact version_id/representation_id source handles; there is no public source_open RPC. A suffix match does not override temporal selection. When a people filter matches several different people, people_matched lists each with a document count: narrow the filter (for example by address) instead of guessing. Without query, results are newest first and limit/cursor page them (next_cursor continues; null ends). With query, k ranks and truncated discloses a cap.",
      "destructive": false,
      "http_route": "POST /documents/search",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "authors": {
            "description": "Any of these authors.",
            "items": {
              "minLength": 1,
              "type": "string"
            },
            "type": "array"
          },
          "created_from": {
            "description": "An ISO 8601 instant with a timezone, inclusive.",
            "format": "date-time",
            "type": "string"
          },
          "created_to": {
            "description": "An ISO 8601 instant with a timezone, inclusive.",
            "format": "date-time",
            "type": "string"
          },
          "cursor": {
            "description": "Pass the previous page's next_cursor; only without query.",
            "minLength": 1,
            "type": "string"
          },
          "doc_ids": {
            "description": "Only these documents (UUIDs).",
            "items": {
              "minLength": 1,
              "type": "string"
            },
            "type": "array"
          },
          "family": {
            "description": "Keep these format families.",
            "items": {
              "minLength": 1,
              "type": "string"
            },
            "type": "array"
          },
          "include_archived": {
            "default": false,
            "description": "Also consider archived documents (history, hidden by default); each result from one is marked archived.",
            "type": "boolean"
          },
          "k": {
            "default": 20,
            "description": "Ranked top-k when query is set.",
            "maximum": 200,
            "minimum": 1,
            "type": "integer"
          },
          "language": {
            "minLength": 1,
            "type": "string"
          },
          "limit": {
            "default": 50,
            "description": "Browse page size when query is omitted.",
            "maximum": 200,
            "minimum": 1,
            "type": "integer"
          },
          "modified_from": {
            "description": "An ISO 8601 instant with a timezone, inclusive.",
            "format": "date-time",
            "type": "string"
          },
          "modified_to": {
            "description": "An ISO 8601 instant with a timezone, inclusive.",
            "format": "date-time",
            "type": "string"
          },
          "query": {
            "description": "Words from the file's name, title, path or text.",
            "maxLength": 4096,
            "minLength": 1,
            "type": "string"
          },
          "recipients": {
            "description": "Any of these recipients.",
            "items": {
              "minLength": 1,
              "type": "string"
            },
            "type": "array"
          },
          "tags": {
            "additionalProperties": false,
            "description": "Registered tags (name or tag_id; call list_tags first). Lists combine with AND; an unknown tag is unknown_tag.",
            "minProperties": 1,
            "properties": {
              "all": {
                "description": "The document has every one of these tags.",
                "items": {
                  "maxLength": 512,
                  "minLength": 1,
                  "type": "string"
                },
                "maxItems": 32,
                "type": "array",
                "uniqueItems": true
              },
              "any": {
                "description": "The document has at least one of these tags.",
                "items": {
                  "maxLength": 512,
                  "minLength": 1,
                  "type": "string"
                },
                "maxItems": 32,
                "type": "array",
                "uniqueItems": true
              },
              "none": {
                "description": "The document has none of these tags.",
                "items": {
                  "maxLength": 512,
                  "minLength": 1,
                  "type": "string"
                },
                "maxItems": 32,
                "type": "array",
                "uniqueItems": true
              }
            },
            "type": "object"
          },
          "thread_ref": {
            "minLength": 1,
            "type": "string"
          },
          "time": {
            "default": {
              "mode": "current"
            },
            "description": "For a document with declared effective periods, which editions are candidates: current (default, in force now), at an instant, overlap a window, or history. Other documents are unaffected.",
            "oneOf": [
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "current"
                  }
                },
                "required": [
                  "mode"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "at": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "at"
                  }
                },
                "required": [
                  "mode",
                  "at"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "from": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "overlap"
                  },
                  "to": {
                    "format": "date-time",
                    "type": "string"
                  }
                },
                "required": [
                  "mode",
                  "from",
                  "to"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "history"
                  }
                },
                "required": [
                  "mode"
                ]
              }
            ],
            "type": "object"
          },
          "versions": {
            "description": "current (default) or all live versions.",
            "enum": [
              "current",
              "all"
            ],
            "type": "string"
          }
        },
        "type": "object"
      },
      "name": "search_documents",
      "permission": "memory:read",
      "title": "Find documents",
      "tool_version": 5
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Follow one section of a document across its versions. A section key is the stable id a heading carries in the source ({#per-diem} in \"## Per-diem allowance {#per-diem}\"). Returns one row per version the time scope selects (default time: history): version_id, version_no, version_key, the version's in-force intervals (effective), and status. status=present carries the section: title, own_content_hash (its own text), subtree_content_hash (including subsections), changed and own_changed against the previous row that held the key (null for the first), and first_chunk_ids to read it. status=absent means that version has no such section (removed); not_indexed means the version has not been indexed for keys yet, so absence is unknown; processing means the version is not readable yet. Rows are ordered by effective start when the document declares effective periods (periodised=true), otherwise by version number. The first page also lists amendments: live references of kind amends that target this section, with change_effective_from and change_date_known. Page with limit/cursor; continue via next_cursor.",
      "destructive": false,
      "http_route": "GET /documents/{doc_id}/sections/{section_key}/history",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "cursor": {
            "description": "Pass the previous page's next_cursor.",
            "minLength": 1,
            "type": "string"
          },
          "doc_id": {
            "description": "The document's UUID (doc_id).",
            "minLength": 1,
            "type": "string"
          },
          "limit": {
            "default": 50,
            "maximum": 200,
            "minimum": 1,
            "type": "integer"
          },
          "section_key": {
            "description": "The section key, without the leading #.",
            "maxLength": 200,
            "minLength": 1,
            "pattern": "^[A-Za-z0-9_.:/-]+$",
            "type": "string"
          },
          "time": {
            "default": {
              "mode": "history"
            },
            "description": "Which versions: history (default, every version in force up to now), current, at an instant, or overlap a window.",
            "oneOf": [
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "current"
                  }
                },
                "required": [
                  "mode"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "at": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "at"
                  }
                },
                "required": [
                  "mode",
                  "at"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "from": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "overlap"
                  },
                  "to": {
                    "format": "date-time",
                    "type": "string"
                  }
                },
                "required": [
                  "mode",
                  "from",
                  "to"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "history"
                  }
                },
                "required": [
                  "mode"
                ]
              }
            ],
            "type": "object"
          }
        },
        "required": [
          "doc_id",
          "section_key"
        ],
        "type": "object"
      },
      "name": "section_history",
      "permission": "memory:read",
      "title": "Read a section's history",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "List what a passage, section or document references and what references it, across versions and time. Give chunk_id (a passage: its version and section are the source) or doc_id with an optional section_key (the section and its subsections). direction: outgoing, incoming or both (default). time selects the source versions in force (default: current; with chunk_id, the chunk version's own in-force time up to now). Each row is one reference in one source window: kind (refers_to, amends, implements, cites, links_to, attaches, replies_to), binding (floating: whichever target versions are in force; pinned: one named version), source (doc, version, section, window), named_target (the target exactly as the source names it), status and target. A floating reference to a document with effective periods yields one row per target version in force during the source window, with applies_during and concurrent (true when two target versions apply at once). status: resolved (target section readable: first_chunk_ids to read it), target_processing (the version in force is not readable yet), target_unavailable (not ingested, deleted or forgotten), target_not_in_force, section_not_in_version, section_not_indexed, pinned_version_unavailable. too_broad means the section has too many subsections: ask about a narrower one. Page with limit/cursor; a short page with next_cursor means keep paging.",
      "destructive": false,
      "http_route": "POST /documents/references",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "chunk_id": {
            "description": "A passage's chunk id; or give doc_id instead.",
            "minLength": 1,
            "type": "string"
          },
          "cursor": {
            "description": "Pass the previous page's next_cursor.",
            "minLength": 1,
            "type": "string"
          },
          "direction": {
            "default": "both",
            "enum": [
              "outgoing",
              "incoming",
              "both"
            ],
            "type": "string"
          },
          "doc_id": {
            "description": "The document's UUID (doc_id); or give chunk_id.",
            "minLength": 1,
            "type": "string"
          },
          "kinds": {
            "description": "Only these reference kinds.",
            "items": {
              "enum": [
                "cites",
                "links_to",
                "attaches",
                "replies_to",
                "refers_to",
                "amends",
                "implements"
              ],
              "type": "string"
            },
            "maxItems": 7,
            "minItems": 1,
            "type": "array"
          },
          "limit": {
            "default": 50,
            "maximum": 200,
            "minimum": 1,
            "type": "integer"
          },
          "section_key": {
            "description": "With doc_id: the section key, without the leading #.",
            "maxLength": 200,
            "minLength": 1,
            "pattern": "^[A-Za-z0-9_.:/-]+$",
            "type": "string"
          },
          "time": {
            "default": {
              "mode": "current"
            },
            "description": "Which source versions: current (default; with chunk_id, the chunk version's in-force time up to now), at an instant, overlap a window, or history (every version in force up to now).",
            "oneOf": [
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "current"
                  }
                },
                "required": [
                  "mode"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "at": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "at"
                  }
                },
                "required": [
                  "mode",
                  "at"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "from": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "overlap"
                  },
                  "to": {
                    "format": "date-time",
                    "type": "string"
                  }
                },
                "required": [
                  "mode",
                  "from",
                  "to"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "history"
                  }
                },
                "required": [
                  "mode"
                ]
              }
            ],
            "type": "object"
          }
        },
        "type": "object"
      },
      "name": "document_references",
      "permission": "memory:read",
      "title": "List what a document cites",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "List this deployment's registered document tags with their tag_id, name and description. Tags label documents by how the user organizes them (for example project:autoboard or kind:decision); read the descriptions to choose the right one. query keeps tags whose name or description contains it. Use it before tagging a document, and before creating a tag so you reuse an existing one instead of inventing a near-duplicate.",
      "destructive": false,
      "http_route": "GET /tags",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "query": {
            "description": "Keep tags whose name or description contains this.",
            "maxLength": 200,
            "minLength": 1,
            "type": "string"
          }
        },
        "type": "object"
      },
      "name": "list_tags",
      "permission": "memory:read",
      "title": "List tags",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Register a new document tag. Tags must exist before documents can carry them. Check list_tags first and reuse an existing tag when one fits. Prefer a key:value name such as project:autoboard. A name already registered in any letter case is refused with conflict.",
      "destructive": false,
      "http_route": "POST /tags",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "description": {
            "description": "What the tag means and when to apply it, written for agents who will choose it later.",
            "maxLength": 2000,
            "type": "string"
          },
          "name": {
            "description": "The tag name: no spaces or control characters, such as project:autoboard. Unique ignoring letter case.",
            "maxLength": 512,
            "minLength": 1,
            "type": "string"
          }
        },
        "required": [
          "name",
          "description"
        ],
        "type": "object"
      },
      "name": "create_tag",
      "permission": "memory:write",
      "title": "Create a tag",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Rename or re-describe one tag (by name or tag_id). Documents keep the tag. The old name stops working at once, so only rename when the user asks.",
      "destructive": false,
      "http_route": "PATCH /tags/{tag_id}",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "description": {
            "description": "The new description.",
            "maxLength": 2000,
            "type": "string"
          },
          "name": {
            "description": "The new name.",
            "maxLength": 512,
            "minLength": 1,
            "type": "string"
          },
          "tag": {
            "description": "The tag's name (any letter case) or its tag_id.",
            "maxLength": 512,
            "minLength": 1,
            "type": "string"
          }
        },
        "required": [
          "tag"
        ],
        "type": "object"
      },
      "name": "update_tag",
      "permission": "memory:write",
      "title": "Rename or describe a tag",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": true,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Delete one tag (by name or tag_id) and remove it from every document that carries it. Use only when the user asks; it cannot be undone.",
      "destructive": true,
      "http_route": "DELETE /tags/{tag_id}",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "tag": {
            "description": "The tag's name (any letter case) or its tag_id.",
            "maxLength": 512,
            "minLength": 1,
            "type": "string"
          }
        },
        "required": [
          "tag"
        ],
        "type": "object"
      },
      "name": "delete_tag",
      "permission": "memory:write",
      "title": "Delete a tag",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Change one document's tags: add and/or remove tags, or set to replace the whole set (an empty set clears it). Tags must be registered (see list_tags); any unknown tag refuses the whole call with unknown_tag. Removing a tag the document does not have is fine. Changing tags never reprocesses the document. Returns the document's tags afterwards.",
      "destructive": false,
      "http_route": "POST /documents/{doc_id}/tags",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "add": {
            "description": "Tags to add (name or tag_id).",
            "items": {
              "maxLength": 512,
              "minLength": 1,
              "type": "string"
            },
            "maxItems": 64,
            "type": "array",
            "uniqueItems": true
          },
          "doc_id": {
            "description": "The document's UUID (doc_id).",
            "minLength": 1,
            "type": "string"
          },
          "remove": {
            "description": "Tags to remove (name or tag_id).",
            "items": {
              "maxLength": 512,
              "minLength": 1,
              "type": "string"
            },
            "maxItems": 64,
            "type": "array",
            "uniqueItems": true
          },
          "set": {
            "description": "The document's complete tag set; excludes add and remove. An empty list clears the tags.",
            "items": {
              "maxLength": 512,
              "minLength": 1,
              "type": "string"
            },
            "maxItems": 64,
            "type": "array",
            "uniqueItems": true
          }
        },
        "required": [
          "doc_id"
        ],
        "type": "object"
      },
      "name": "update_document_tags",
      "permission": "memory:write",
      "title": "Change a document's tags",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Entity merges, newest first, with reversals.",
      "destructive": false,
      "http_route": "GET /identity/merges",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "cursor": {
            "type": "string"
          },
          "limit": {
            "maximum": 200,
            "minimum": 1,
            "type": "integer"
          }
        },
        "type": "object"
      },
      "name": "list_identity_merges",
      "permission": "memory:read",
      "title": "List merged entities",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Undo one entity merge. Retries are safe.",
      "destructive": false,
      "http_route": "POST /identity/merges/{merge_id}/unmerge",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "merge_id": {
            "type": "string"
          }
        },
        "required": [
          "merge_id"
        ],
        "type": "object"
      },
      "name": "unmerge_identity",
      "permission": "memory:write",
      "title": "Undo an entity merge",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": false
      },
      "description": "Merge two entities or keep them apart; already_merged lists merges to undo.",
      "destructive": false,
      "http_route": "POST /identity/pairs/decision",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "decision": {
            "enum": [
              "merge",
              "keep_apart"
            ]
          },
          "entity_a": {
            "type": "string"
          },
          "entity_b": {
            "type": "string"
          }
        },
        "required": [
          "entity_a",
          "entity_b",
          "decision"
        ],
        "type": "object"
      },
      "name": "decide_identity_pair",
      "permission": "memory:write",
      "title": "Decide if two entities are the same",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Resolve a name to ranked current survivor candidates; never silently guess.",
      "destructive": false,
      "http_route": "POST /operations/resolve_entity",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "name": {
            "minLength": 1,
            "type": "string"
          }
        },
        "required": [
          "name"
        ],
        "type": "object"
      },
      "name": "resolve_entity",
      "permission": "memory:read",
      "title": "Resolve a name",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "High-recall current claims and confirmed source passages. documents limits both to what matching documents say; call list_tags before filtering by tag.",
      "destructive": false,
      "http_route": "POST /operations/claims_and_sources_context",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "candidate_k": {
            "description": "Internal candidates per search channel; omitted means max(4*k, 60). Must be at least k.",
            "maximum": 400,
            "minimum": 1,
            "type": "integer"
          },
          "documents": {
            "additionalProperties": false,
            "description": "Only read what these documents say: the search_documents filters (family, authors, recipients, created/modified ranges, language, thread_ref, doc_ids) and tags. Call list_tags before filtering by tag; an unknown tag is unknown_tag. include_archived also reads archived documents, whose claims never count as current support.",
            "properties": {
              "authors": {
                "description": "Any of these authors.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "created_from": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "created_to": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "doc_ids": {
                "description": "Only these documents (UUIDs).",
                "items": {
                  "format": "uuid",
                  "type": "string"
                },
                "type": "array"
              },
              "family": {
                "description": "Keep these format families.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "include_archived": {
                "default": false,
                "description": "Also consider archived documents (history, hidden by default); each result from one is marked archived.",
                "type": "boolean"
              },
              "language": {
                "minLength": 1,
                "type": "string"
              },
              "modified_from": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "modified_to": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "recipients": {
                "description": "Any of these recipients.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "tags": {
                "additionalProperties": false,
                "description": "Registered tags (name or tag_id; call list_tags first). Lists combine with AND; an unknown tag is unknown_tag.",
                "minProperties": 1,
                "properties": {
                  "all": {
                    "description": "The document has every one of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  },
                  "any": {
                    "description": "The document has at least one of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  },
                  "none": {
                    "description": "The document has none of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  }
                },
                "type": "object"
              },
              "thread_ref": {
                "minLength": 1,
                "type": "string"
              }
            },
            "type": "object"
          },
          "entity_ids": {
            "items": {
              "format": "uuid",
              "type": "string"
            },
            "maxItems": 20,
            "minItems": 1,
            "type": "array",
            "uniqueItems": true
          },
          "k": {
            "default": 50,
            "description": "Maximum confirmed results per evidence type.",
            "maximum": 100,
            "minimum": 1,
            "type": "integer"
          },
          "query": {
            "maxLength": 8192,
            "minLength": 1,
            "type": "string"
          },
          "time": {
            "default": {
              "mode": "current"
            },
            "oneOf": [
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "current"
                  }
                },
                "required": [
                  "mode"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "at": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "at"
                  }
                },
                "required": [
                  "mode",
                  "at"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "from": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "overlap"
                  },
                  "to": {
                    "format": "date-time",
                    "type": "string"
                  }
                },
                "required": [
                  "mode",
                  "from",
                  "to"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "history"
                  }
                },
                "required": [
                  "mode"
                ]
              }
            ],
            "type": "object"
          }
        },
        "required": [
          "query"
        ],
        "type": "object"
      },
      "name": "claims_and_sources_context",
      "permission": "memory:read",
      "title": "Search claims and sources",
      "tool_version": 6
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Adjudicated relations and observations under an explicit world-time scope, with bounded live-graph expansion for current or point-in-time entity anchors. documents keeps facts supported by matching documents; their contradictions and competing facts from other documents stay in the answer, marked in_documents_filter=false. Call list_tags before filtering by tag.",
      "destructive": false,
      "http_route": "POST /operations/facts_context",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "candidate_k": {
            "description": "Internal candidates per search channel; omitted means max(4*k, 60). Must be at least k.",
            "maximum": 400,
            "minimum": 1,
            "type": "integer"
          },
          "documents": {
            "additionalProperties": false,
            "description": "Only read what these documents say: the search_documents filters (family, authors, recipients, created/modified ranges, language, thread_ref, doc_ids) and tags. Call list_tags before filtering by tag; an unknown tag is unknown_tag. include_archived also reads archived documents, whose claims never count as current support.",
            "properties": {
              "authors": {
                "description": "Any of these authors.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "created_from": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "created_to": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "doc_ids": {
                "description": "Only these documents (UUIDs).",
                "items": {
                  "format": "uuid",
                  "type": "string"
                },
                "type": "array"
              },
              "family": {
                "description": "Keep these format families.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "include_archived": {
                "default": false,
                "description": "Also consider archived documents (history, hidden by default); each result from one is marked archived.",
                "type": "boolean"
              },
              "language": {
                "minLength": 1,
                "type": "string"
              },
              "modified_from": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "modified_to": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "recipients": {
                "description": "Any of these recipients.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "tags": {
                "additionalProperties": false,
                "description": "Registered tags (name or tag_id; call list_tags first). Lists combine with AND; an unknown tag is unknown_tag.",
                "minProperties": 1,
                "properties": {
                  "all": {
                    "description": "The document has every one of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  },
                  "any": {
                    "description": "The document has at least one of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  },
                  "none": {
                    "description": "The document has none of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  }
                },
                "type": "object"
              },
              "thread_ref": {
                "minLength": 1,
                "type": "string"
              }
            },
            "type": "object"
          },
          "entity_ids": {
            "items": {
              "format": "uuid",
              "type": "string"
            },
            "maxItems": 19,
            "minItems": 1,
            "type": "array",
            "uniqueItems": true
          },
          "evidence_per_fact": {
            "default": 3,
            "maximum": 5,
            "minimum": 1,
            "type": "integer"
          },
          "hops": {
            "default": 1,
            "maximum": 2,
            "minimum": 1,
            "type": "integer"
          },
          "k": {
            "default": 50,
            "description": "Maximum confirmed results per evidence type.",
            "maximum": 100,
            "minimum": 1,
            "type": "integer"
          },
          "predicate": {
            "maxLength": 200,
            "minLength": 1,
            "type": "string"
          },
          "query": {
            "maxLength": 8192,
            "minLength": 1,
            "type": "string"
          },
          "time": {
            "default": {
              "mode": "current"
            },
            "oneOf": [
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "current"
                  }
                },
                "required": [
                  "mode"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "at": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "at"
                  }
                },
                "required": [
                  "mode",
                  "at"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "from": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "overlap"
                  },
                  "to": {
                    "format": "date-time",
                    "type": "string"
                  }
                },
                "required": [
                  "mode",
                  "from",
                  "to"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "history"
                  }
                },
                "required": [
                  "mode"
                ]
              }
            ],
            "type": "object"
          }
        },
        "required": [
          "query"
        ],
        "type": "object"
      },
      "name": "facts_context",
      "permission": "memory:read",
      "title": "Search facts",
      "tool_version": 6
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Complete claims-and-sources and neighborhood-aware fact responses side by side in ContextBundle/v2. documents applies to both; call list_tags before filtering by tag.",
      "destructive": false,
      "http_route": "POST /operations/combined_context",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "candidate_k": {
            "description": "Internal candidates per search channel; omitted means max(4*k, 60). Must be at least k.",
            "maximum": 400,
            "minimum": 1,
            "type": "integer"
          },
          "documents": {
            "additionalProperties": false,
            "description": "Only read what these documents say: the search_documents filters (family, authors, recipients, created/modified ranges, language, thread_ref, doc_ids) and tags. Call list_tags before filtering by tag; an unknown tag is unknown_tag. include_archived also reads archived documents, whose claims never count as current support.",
            "properties": {
              "authors": {
                "description": "Any of these authors.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "created_from": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "created_to": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "doc_ids": {
                "description": "Only these documents (UUIDs).",
                "items": {
                  "format": "uuid",
                  "type": "string"
                },
                "type": "array"
              },
              "family": {
                "description": "Keep these format families.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "include_archived": {
                "default": false,
                "description": "Also consider archived documents (history, hidden by default); each result from one is marked archived.",
                "type": "boolean"
              },
              "language": {
                "minLength": 1,
                "type": "string"
              },
              "modified_from": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "modified_to": {
                "description": "An ISO 8601 instant with a timezone, inclusive.",
                "format": "date-time",
                "type": "string"
              },
              "recipients": {
                "description": "Any of these recipients.",
                "items": {
                  "minLength": 1,
                  "type": "string"
                },
                "type": "array"
              },
              "tags": {
                "additionalProperties": false,
                "description": "Registered tags (name or tag_id; call list_tags first). Lists combine with AND; an unknown tag is unknown_tag.",
                "minProperties": 1,
                "properties": {
                  "all": {
                    "description": "The document has every one of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  },
                  "any": {
                    "description": "The document has at least one of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  },
                  "none": {
                    "description": "The document has none of these tags.",
                    "items": {
                      "maxLength": 512,
                      "minLength": 1,
                      "type": "string"
                    },
                    "maxItems": 32,
                    "type": "array",
                    "uniqueItems": true
                  }
                },
                "type": "object"
              },
              "thread_ref": {
                "minLength": 1,
                "type": "string"
              }
            },
            "type": "object"
          },
          "entity_ids": {
            "items": {
              "format": "uuid",
              "type": "string"
            },
            "maxItems": 19,
            "minItems": 1,
            "type": "array",
            "uniqueItems": true
          },
          "hops": {
            "default": 1,
            "maximum": 2,
            "minimum": 1,
            "type": "integer"
          },
          "k": {
            "default": 50,
            "description": "Maximum confirmed results per evidence type.",
            "maximum": 100,
            "minimum": 1,
            "type": "integer"
          },
          "predicate": {
            "maxLength": 200,
            "minLength": 1,
            "type": "string"
          },
          "query": {
            "maxLength": 8192,
            "minLength": 1,
            "type": "string"
          },
          "time": {
            "default": {
              "mode": "current"
            },
            "oneOf": [
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "current"
                  }
                },
                "required": [
                  "mode"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "at": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "at"
                  }
                },
                "required": [
                  "mode",
                  "at"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "from": {
                    "format": "date-time",
                    "type": "string"
                  },
                  "mode": {
                    "const": "overlap"
                  },
                  "to": {
                    "format": "date-time",
                    "type": "string"
                  }
                },
                "required": [
                  "mode",
                  "from",
                  "to"
                ]
              },
              {
                "additionalProperties": false,
                "properties": {
                  "mode": {
                    "const": "history"
                  }
                },
                "required": [
                  "mode"
                ]
              }
            ],
            "type": "object"
          }
        },
        "required": [
          "query"
        ],
        "type": "object"
      },
      "name": "combined_context",
      "permission": "memory:read",
      "title": "Search claims and facts",
      "tool_version": 7
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Retrieve neighbouring chunks preceding and succeeding a target chunk within the same document to expand conversational or narrative context.",
      "destructive": false,
      "http_route": "GET /chunks/{chunk_id}/adjacent",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "chunk_id": {
            "description": "UUID of the target chunk to expand around.",
            "type": "string"
          },
          "window": {
            "default": 1,
            "description": "Number of neighbouring chunks to retrieve on each side (1 or 2, default 1).",
            "maximum": 2,
            "minimum": 1,
            "type": "integer"
          }
        },
        "required": [
          "chunk_id"
        ],
        "type": "object"
      },
      "name": "adjacent_chunks",
      "permission": "memory:read",
      "title": "Read neighbouring passages",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Run one sandboxed read-only SQL statement over the memory_v1 query space. Returns QueryResult/v1 (exploratory_tabular).",
      "destructive": false,
      "http_route": "POST /query/sql",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "max_rows": {
            "description": "Safety row cap; values above 1000 are rejected (D154).",
            "maximum": 1000,
            "minimum": 0,
            "type": "integer"
          },
          "parameters": {
            "description": "Positional bound parameters ($1, $2, \u2026)",
            "items": {},
            "type": "array"
          },
          "sql": {
            "type": "string"
          }
        },
        "required": [
          "sql"
        ],
        "type": "object"
      },
      "name": "query_sql",
      "permission": "memory:read",
      "title": "Query memory with SQL",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "EXPLAIN (FORMAT JSON) one SQL statement without executing it; same parser, relation, function, and operator gates.",
      "destructive": false,
      "http_route": "POST /query/sql/explain",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "parameters": {
            "items": {},
            "type": "array"
          },
          "sql": {
            "type": "string"
          }
        },
        "required": [
          "sql"
        ],
        "type": "object"
      },
      "name": "explain_sql",
      "permission": "memory:read",
      "title": "Explain a SQL query",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Manifest-backed exact schema, functions, comments, versions, hashes, and limits. Opens with the bound two-layer headline.",
      "destructive": false,
      "http_route": "GET /query/space",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "include_examples": {
            "default": false,
            "description": "When true, list shipped examples.* names",
            "type": "boolean"
          },
          "pattern": {
            "description": "Optional fnmatch filter over view names",
            "type": "string"
          }
        },
        "type": "object"
      },
      "name": "describe_query_space",
      "permission": "memory:read",
      "title": "Describe the query schema",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Search checked-in manifest text (names, comments, tags, examples); never tenant content. k in 1..25.",
      "destructive": false,
      "http_route": "GET /query/space/search",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "k": {
            "default": 10,
            "maximum": 25,
            "minimum": 1,
            "type": "integer"
          },
          "query": {
            "type": "string"
          }
        },
        "required": [
          "query"
        ],
        "type": "object"
      },
      "name": "search_query_space",
      "permission": "memory:read",
      "title": "Search the query schema",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "List saved-query registry metadata. Default lists active versions only; drafts require an explicit status filter.",
      "destructive": false,
      "http_route": "GET /query/saved",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "namespace": {
            "type": "string"
          },
          "status": {
            "type": "string"
          }
        },
        "type": "object"
      },
      "name": "list_saved_queries",
      "permission": "memory:read",
      "title": "List saved queries",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Describe one saved-query version: parameters, declared columns, validation state, and hashes.",
      "destructive": false,
      "http_route": "GET /query/saved/{namespace}/{name}",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "name": {
            "type": "string"
          },
          "namespace": {
            "type": "string"
          },
          "version": {
            "minimum": 1,
            "type": "integer"
          }
        },
        "required": [
          "namespace",
          "name"
        ],
        "type": "object"
      },
      "name": "describe_saved_query",
      "permission": "memory:read",
      "title": "Describe a saved query",
      "tool_version": 1
    },
    {
      "annotations": {
        "destructiveHint": false,
        "openWorldHint": false,
        "readOnlyHint": true
      },
      "description": "Execute one active saved query through the same SQL sandbox. Not a top-level intent operation; returns QueryResult/v1.",
      "destructive": false,
      "http_route": "POST /query/saved/{namespace}/{name}/run",
      "input_schema": {
        "additionalProperties": false,
        "properties": {
          "max_rows": {
            "description": "Safety row cap; values above 1000 are rejected (D154).",
            "maximum": 1000,
            "minimum": 0,
            "type": "integer"
          },
          "name": {
            "type": "string"
          },
          "namespace": {
            "type": "string"
          },
          "parameters": {
            "items": {},
            "type": "array"
          },
          "version": {
            "minimum": 1,
            "type": "integer"
          }
        },
        "required": [
          "namespace",
          "name"
        ],
        "type": "object"
      },
      "name": "run_saved_query",
      "permission": "memory:read",
      "title": "Run a saved query",
      "tool_version": 1
    }
  ]
};
