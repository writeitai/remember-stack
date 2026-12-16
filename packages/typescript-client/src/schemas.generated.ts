/* Generated from Python; regenerate with npm run generate. */
export default {
  "$defs": {
    "AdjacentChunksRequest": {
      "additionalProperties": false,
      "properties": {
        "chunk_id": {
          "format": "uuid",
          "title": "Chunk Id",
          "type": "string"
        },
        "window": {
          "default": 1,
          "maximum": 2,
          "minimum": 1,
          "title": "Window",
          "type": "integer"
        }
      },
      "required": [
        "chunk_id"
      ],
      "title": "AdjacentChunksRequest",
      "type": "object",
      "x-extra": "forbid"
    },
    "AggregateBucket": {
      "additionalProperties": false,
      "properties": {
        "count": {
          "minimum": 0,
          "title": "Count",
          "type": "integer"
        },
        "entity_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Entity Id"
        },
        "key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Key"
        }
      },
      "required": [
        "key",
        "count"
      ],
      "title": "AggregateBucket",
      "type": "object",
      "x-extra": "forbid"
    },
    "AggregateReport": {
      "additionalProperties": false,
      "properties": {
        "bounded_by": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Bounded By"
        },
        "buckets": {
          "default": [],
          "items": {
            "$ref": "#/$defs/AggregateBucket"
          },
          "title": "Buckets",
          "type": "array"
        },
        "form": {
          "title": "Form",
          "type": "string"
        },
        "total": {
          "minimum": 0,
          "title": "Total",
          "type": "integer"
        }
      },
      "required": [
        "form",
        "total"
      ],
      "title": "AggregateReport",
      "type": "object",
      "x-extra": "forbid"
    },
    "AsOfTemporalScope": {
      "additionalProperties": false,
      "properties": {
        "believed_at": {
          "format": "date-time",
          "title": "Believed At",
          "type": "string",
          "x-utc": true
        },
        "evaluated_at": {
          "format": "date-time",
          "title": "Evaluated At",
          "type": "string",
          "x-utc": true
        },
        "identity_regime": {
          "$ref": "#/$defs/IdentityRegime",
          "default": "current"
        },
        "mode": {
          "const": "as_of",
          "default": "as_of",
          "title": "Mode",
          "type": "string"
        },
        "valid_at": {
          "format": "date-time",
          "title": "Valid At",
          "type": "string",
          "x-utc": true
        }
      },
      "required": [
        "valid_at",
        "evaluated_at",
        "believed_at"
      ],
      "title": "AsOfTemporalScope",
      "type": "object",
      "x-extra": "forbid"
    },
    "AtReadTime": {
      "additionalProperties": false,
      "description": "Text in force at one instant.",
      "properties": {
        "at": {
          "format": "date-time",
          "title": "At",
          "type": "string",
          "x-normalize-utc": true
        },
        "mode": {
          "const": "at",
          "default": "at",
          "title": "Mode",
          "type": "string"
        }
      },
      "required": [
        "at"
      ],
      "title": "AtReadTime",
      "type": "object"
    },
    "AtTemporalScope": {
      "additionalProperties": false,
      "properties": {
        "at": {
          "format": "date-time",
          "title": "At",
          "type": "string",
          "x-utc": true
        },
        "believed_at": {
          "format": "date-time",
          "title": "Believed At",
          "type": "string",
          "x-utc": true
        },
        "evaluated_at": {
          "format": "date-time",
          "title": "Evaluated At",
          "type": "string",
          "x-utc": true
        },
        "identity_regime": {
          "$ref": "#/$defs/IdentityRegime",
          "default": "current"
        },
        "mode": {
          "const": "at",
          "default": "at",
          "title": "Mode",
          "type": "string"
        }
      },
      "required": [
        "at",
        "evaluated_at",
        "believed_at"
      ],
      "title": "AtTemporalScope",
      "type": "object",
      "x-extra": "forbid"
    },
    "CapabilityReadiness": {
      "additionalProperties": false,
      "properties": {
        "built_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Null for p3: the live corpus has no global build time.",
          "title": "Built At"
        },
        "checked_at": {
          "format": "date-time",
          "title": "Checked At",
          "type": "string"
        },
        "published_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Null for p3: the live corpus has no global publication time.",
          "title": "Published At"
        },
        "ready": {
          "title": "Ready",
          "type": "boolean"
        },
        "reason": {
          "title": "Reason",
          "type": "string"
        },
        "required": {
          "title": "Required",
          "type": "boolean"
        },
        "version": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "For p3, the export digest of one ready requested version; null for multiple versions or incomplete publication.",
          "title": "Version"
        }
      },
      "required": [
        "required",
        "ready",
        "checked_at",
        "reason"
      ],
      "title": "CapabilityReadiness",
      "type": "object",
      "x-extra": "forbid"
    },
    "ChangeRecord": {
      "additionalProperties": false,
      "properties": {
        "at": {
          "format": "date-time",
          "title": "At",
          "type": "string",
          "x-utc": true
        },
        "change": {
          "title": "Change",
          "type": "string"
        },
        "id": {
          "format": "uuid",
          "title": "Id",
          "type": "string"
        },
        "kind": {
          "title": "Kind",
          "type": "string"
        },
        "label": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Label"
        }
      },
      "required": [
        "kind",
        "change",
        "id",
        "label",
        "at"
      ],
      "title": "ChangeRecord",
      "type": "object",
      "x-extra": "forbid"
    },
    "ChunkEvidenceResult": {
      "additionalProperties": false,
      "properties": {
        "archived": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Archived",
          "x-exclude-if-none": true
        },
        "char_end": {
          "title": "Char End",
          "type": "integer"
        },
        "char_start": {
          "title": "Char Start",
          "type": "integer"
        },
        "chunk_id": {
          "format": "uuid",
          "title": "Chunk Id",
          "type": "string"
        },
        "chunk_text": {
          "title": "Chunk Text",
          "type": "string"
        },
        "context_prefix": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Context Prefix"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "document_title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Document Title"
        },
        "effective": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EffectiveInterval"
          },
          "title": "Effective",
          "type": "array"
        },
        "published_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Published At",
          "x-utc": true
        },
        "representation_id": {
          "format": "uuid",
          "title": "Representation Id",
          "type": "string"
        },
        "section_role": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Section Role"
        },
        "served_version": {
          "default": true,
          "title": "Served Version",
          "type": "boolean"
        },
        "source_kind": {
          "title": "Source Kind",
          "type": "string"
        },
        "source_modified_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Modified At",
          "x-utc": true
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        }
      },
      "required": [
        "chunk_id",
        "doc_id",
        "version_id",
        "representation_id",
        "chunk_text",
        "char_start",
        "char_end",
        "section_role",
        "source_kind"
      ],
      "title": "ChunkEvidenceResult",
      "type": "object",
      "x-extra": "forbid"
    },
    "ClaimOccurrence": {
      "additionalProperties": false,
      "description": "Where a claim occurs in one selected version (D140 \u00a73.4).",
      "properties": {
        "char_end": {
          "title": "Char End",
          "type": "integer"
        },
        "char_start": {
          "title": "Char Start",
          "type": "integer"
        },
        "chunk_id": {
          "format": "uuid",
          "title": "Chunk Id",
          "type": "string"
        },
        "effective": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EffectiveInterval"
          },
          "title": "Effective",
          "type": "array"
        },
        "evidence_spans": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EvidenceSpan"
          },
          "title": "Evidence Spans",
          "type": "array"
        },
        "representation_id": {
          "format": "uuid",
          "title": "Representation Id",
          "type": "string"
        },
        "served_version": {
          "default": true,
          "title": "Served Version",
          "type": "boolean"
        },
        "source_locators": {
          "$ref": "#/$defs/JsonValue",
          "default": null
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        }
      },
      "required": [
        "chunk_id",
        "version_id",
        "representation_id",
        "char_start",
        "char_end"
      ],
      "title": "ClaimOccurrence",
      "type": "object",
      "x-extra": "forbid"
    },
    "ClaimValidPrecision": {
      "description": "How narrow an author's stated validity window was (D48).",
      "enum": [
        "unknown",
        "instant",
        "day",
        "month",
        "quarter",
        "year",
        "open"
      ],
      "title": "ClaimValidPrecision",
      "type": "string"
    },
    "CoMember": {
      "additionalProperties": false,
      "properties": {
        "evidence_count": {
          "title": "Evidence Count",
          "type": "integer"
        },
        "fact_id": {
          "format": "uuid",
          "title": "Fact Id",
          "type": "string"
        },
        "in_documents_filter": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "In Documents Filter",
          "x-exclude-if-none": true
        },
        "label": {
          "title": "Label",
          "type": "string"
        },
        "validity": {
          "$ref": "#/$defs/Validity"
        }
      },
      "required": [
        "fact_id",
        "label",
        "evidence_count",
        "validity"
      ],
      "title": "CoMember",
      "type": "object",
      "x-extra": "forbid"
    },
    "ConnectorCreate": {
      "additionalProperties": false,
      "properties": {
        "configuration": {
          "additionalProperties": {
            "$ref": "#/$defs/JsonValue"
          },
          "default": {},
          "title": "Configuration",
          "type": "object"
        },
        "credential_ref": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Credential Ref"
        },
        "kind": {
          "minLength": 1,
          "title": "Kind",
          "type": "string"
        },
        "name": {
          "minLength": 1,
          "title": "Name",
          "type": "string"
        }
      },
      "required": [
        "kind",
        "name"
      ],
      "title": "ConnectorCreate",
      "type": "object",
      "x-extra": "forbid"
    },
    "ConnectorDescriptor": {
      "additionalProperties": false,
      "properties": {
        "configuration": {
          "additionalProperties": {
            "$ref": "#/$defs/JsonValue"
          },
          "default": {},
          "title": "Configuration",
          "type": "object"
        },
        "connector_id": {
          "format": "uuid",
          "title": "Connector Id",
          "type": "string"
        },
        "credential_ref": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Credential Ref"
        },
        "kind": {
          "title": "Kind",
          "type": "string"
        },
        "message": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Message"
        },
        "name": {
          "title": "Name",
          "type": "string"
        },
        "status": {
          "enum": [
            "active",
            "paused",
            "error"
          ],
          "title": "Status",
          "type": "string"
        }
      },
      "required": [
        "connector_id",
        "kind",
        "name",
        "status"
      ],
      "title": "ConnectorDescriptor",
      "type": "object",
      "x-extra": "forbid"
    },
    "ContextBundleV2": {
      "additionalProperties": false,
      "properties": {
        "claims_and_sources": {
          "$ref": "#/$defs/Envelope"
        },
        "contract": {
          "const": "ContextBundle/v2",
          "default": "ContextBundle/v2",
          "title": "Contract",
          "type": "string"
        },
        "facts": {
          "$ref": "#/$defs/Envelope"
        }
      },
      "required": [
        "claims_and_sources",
        "facts"
      ],
      "title": "ContextBundleV2",
      "type": "object",
      "x-extra": "forbid"
    },
    "Contradiction": {
      "additionalProperties": false,
      "properties": {
        "co_members": {
          "default": [],
          "items": {
            "$ref": "#/$defs/CoMember"
          },
          "title": "Co Members",
          "type": "array"
        },
        "group_id": {
          "format": "uuid",
          "title": "Group Id",
          "type": "string"
        },
        "returned": {
          "minimum": 0,
          "title": "Returned",
          "type": "integer"
        },
        "total": {
          "minimum": 0,
          "title": "Total",
          "type": "integer"
        }
      },
      "required": [
        "group_id",
        "returned",
        "total"
      ],
      "title": "Contradiction",
      "type": "object",
      "x-extra": "forbid"
    },
    "CurrentReadTime": {
      "additionalProperties": false,
      "description": "Text in force now.",
      "properties": {
        "mode": {
          "const": "current",
          "default": "current",
          "title": "Mode",
          "type": "string"
        }
      },
      "title": "CurrentReadTime",
      "type": "object"
    },
    "CurrentTemporalScope": {
      "additionalProperties": false,
      "properties": {
        "believed_at": {
          "format": "date-time",
          "title": "Believed At",
          "type": "string",
          "x-utc": true
        },
        "evaluated_at": {
          "format": "date-time",
          "title": "Evaluated At",
          "type": "string",
          "x-utc": true
        },
        "identity_regime": {
          "$ref": "#/$defs/IdentityRegime",
          "default": "current"
        },
        "mode": {
          "const": "current",
          "default": "current",
          "title": "Mode",
          "type": "string"
        }
      },
      "required": [
        "evaluated_at",
        "believed_at"
      ],
      "title": "CurrentTemporalScope",
      "type": "object",
      "x-extra": "forbid"
    },
    "DeclaredEffectivePeriod": {
      "additionalProperties": false,
      "description": "One live declaration of a version, exactly as it was declared.",
      "properties": {
        "declared_at": {
          "format": "date-time",
          "title": "Declared At",
          "type": "string"
        },
        "effective_from": {
          "format": "date-time",
          "title": "Effective From",
          "type": "string"
        },
        "effective_until": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Effective Until"
        },
        "period_id": {
          "format": "uuid",
          "title": "Period Id",
          "type": "string"
        }
      },
      "required": [
        "period_id",
        "effective_from",
        "effective_until",
        "declared_at"
      ],
      "title": "DeclaredEffectivePeriod",
      "type": "object",
      "x-extra": "forbid"
    },
    "DeploymentBuildInfo": {
      "additionalProperties": false,
      "properties": {
        "build_revision": {
          "default": "",
          "title": "Build Revision",
          "type": "string"
        },
        "document_binding_generation": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Document Binding Generation"
        },
        "model_bindings": {
          "additionalProperties": {
            "type": "string"
          },
          "default": {},
          "title": "Model Bindings",
          "type": "object"
        },
        "tools": {
          "additionalProperties": {
            "type": "integer"
          },
          "default": {},
          "title": "Tools",
          "type": "object"
        }
      },
      "title": "DeploymentBuildInfo",
      "type": "object",
      "x-extra": "forbid"
    },
    "DeviceAuthorization": {
      "description": "The device authorization response (RFC 8628 \u00a73.2).",
      "properties": {
        "device_code": {
          "format": "password",
          "title": "Device Code",
          "type": "string",
          "writeOnly": true
        },
        "expires_in": {
          "exclusiveMinimum": 0,
          "title": "Expires In",
          "type": "integer"
        },
        "interval": {
          "default": 5,
          "minimum": 1,
          "title": "Interval",
          "type": "integer"
        },
        "user_code": {
          "title": "User Code",
          "type": "string"
        },
        "verification_uri": {
          "title": "Verification Uri",
          "type": "string"
        },
        "verification_uri_complete": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Verification Uri Complete"
        }
      },
      "required": [
        "device_code",
        "user_code",
        "verification_uri",
        "expires_in"
      ],
      "title": "DeviceAuthorization",
      "type": "object",
      "x-extra": "ignore"
    },
    "DiscoveryHit": {
      "additionalProperties": false,
      "description": "Exact wire contract for one query-space search result.",
      "properties": {
        "kind": {
          "enum": [
            "view",
            "function",
            "core_operation",
            "example"
          ],
          "title": "Kind",
          "type": "string"
        },
        "name": {
          "minLength": 1,
          "title": "Name",
          "type": "string"
        },
        "purpose": {
          "title": "Purpose",
          "type": "string"
        },
        "score": {
          "title": "Score",
          "type": "number"
        },
        "tags": {
          "items": {
            "type": "string"
          },
          "title": "Tags",
          "type": "array"
        }
      },
      "required": [
        "kind",
        "name",
        "score",
        "purpose",
        "tags"
      ],
      "title": "_DiscoveryHit",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentArchive": {
      "additionalProperties": false,
      "description": "What archiving one document changed in the live memory (D159 \u00a72.1).\n\nThe document stays readable as history. The counts describe this call: a\nrepeat answers the same ``archived_at`` with zero counts, and a call that\nfinishes an archive another path started reports only what it finished.",
      "properties": {
        "archived_at": {
          "format": "date-time",
          "title": "Archived At",
          "type": "string"
        },
        "claims_retired": {
          "minimum": 0,
          "title": "Claims Retired",
          "type": "integer"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "observations_closed": {
          "minimum": 0,
          "title": "Observations Closed",
          "type": "integer"
        },
        "relations_closed": {
          "minimum": 0,
          "title": "Relations Closed",
          "type": "integer"
        }
      },
      "required": [
        "doc_id",
        "archived_at",
        "claims_retired",
        "relations_closed",
        "observations_closed"
      ],
      "title": "DocumentArchive",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentPage": {
      "additionalProperties": false,
      "properties": {
        "documents": {
          "items": {
            "$ref": "#/$defs/DocumentSummary"
          },
          "title": "Documents",
          "type": "array"
        },
        "next_cursor": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Next Cursor"
        }
      },
      "required": [
        "documents"
      ],
      "title": "DocumentPage",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentPeopleMatch": {
      "additionalProperties": false,
      "description": "One distinct person an authors/recipients filter matched.",
      "properties": {
        "address": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Address"
        },
        "documents": {
          "minimum": 0,
          "title": "Documents",
          "type": "integer"
        },
        "name": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Name"
        },
        "role": {
          "enum": [
            "author",
            "recipient"
          ],
          "title": "Role",
          "type": "string"
        }
      },
      "required": [
        "role",
        "documents"
      ],
      "title": "DocumentPeopleMatch",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentReference": {
      "additionalProperties": false,
      "description": "One reference, resolved against one source window and target version.",
      "properties": {
        "binding": {
          "enum": [
            "floating",
            "pinned"
          ],
          "title": "Binding",
          "type": "string"
        },
        "change_date_known": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Change Date Known"
        },
        "change_effective_from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Change Effective From"
        },
        "context": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Context"
        },
        "crossref_id": {
          "format": "uuid",
          "title": "Crossref Id",
          "type": "string"
        },
        "direction": {
          "enum": [
            "outgoing",
            "incoming"
          ],
          "title": "Direction",
          "type": "string"
        },
        "kind": {
          "enum": [
            "cites",
            "links_to",
            "attaches",
            "replies_to",
            "refers_to",
            "amends",
            "implements"
          ],
          "title": "Kind",
          "type": "string"
        },
        "named_target": {
          "$ref": "#/$defs/NamedReferenceTarget"
        },
        "origin": {
          "enum": [
            "supplied",
            "extracted"
          ],
          "title": "Origin",
          "type": "string"
        },
        "source": {
          "$ref": "#/$defs/DocumentReferenceSource"
        },
        "source_label": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Label"
        },
        "status": {
          "enum": [
            "resolved",
            "target_processing",
            "target_unavailable",
            "target_not_in_force",
            "section_not_in_version",
            "section_not_indexed",
            "pinned_version_unavailable"
          ],
          "title": "Status",
          "type": "string"
        },
        "target": {
          "anyOf": [
            {
              "$ref": "#/$defs/DocumentReferenceTarget"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        }
      },
      "required": [
        "direction",
        "crossref_id",
        "kind",
        "origin",
        "binding",
        "source",
        "named_target",
        "status"
      ],
      "title": "DocumentReference",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentReferenceSource": {
      "additionalProperties": false,
      "description": "The source side of one reference row.",
      "properties": {
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "section_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Section Key"
        },
        "section_title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Section Title"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        },
        "version_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Key"
        },
        "window": {
          "$ref": "#/$defs/ReferenceWindow"
        }
      },
      "required": [
        "doc_id",
        "version_id",
        "window"
      ],
      "title": "DocumentReferenceSource",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentReferenceTarget": {
      "additionalProperties": false,
      "description": "The resolved target side of one reference row.\n\nOnly what the row's status allows is set: the lineage for\n``target_not_in_force`` and ``pinned_version_unavailable``; the version\nand ``applies_during`` for ``target_processing``; the section and its\nfirst chunks for ``resolved``.",
      "properties": {
        "applies_during": {
          "anyOf": [
            {
              "$ref": "#/$defs/ReferenceWindow"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "concurrent": {
          "default": false,
          "title": "Concurrent",
          "type": "boolean"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "effective": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EffectiveInterval"
          },
          "title": "Effective",
          "type": "array"
        },
        "first_chunk_ids": {
          "default": [],
          "items": {
            "format": "uuid",
            "type": "string"
          },
          "title": "First Chunk Ids",
          "type": "array"
        },
        "representation_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Representation Id"
        },
        "section_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Section Key"
        },
        "section_title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Section Title"
        },
        "version_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Id"
        },
        "version_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Key"
        }
      },
      "required": [
        "doc_id"
      ],
      "title": "DocumentReferenceTarget",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentReferencesPage": {
      "additionalProperties": false,
      "description": "A page of ``document_references`` rows.\n\nOrdered by direction (outgoing first), source document, source version,\nreference, window start and target version. ``next_cursor`` pins\n``evaluated_at`` and ``believed_at``; a page may be short when the scan\nbound was reached and still carry a non-null ``next_cursor``. Null means\nthe end. ``too_broad`` is set (and ``rows`` empty) when the section has\ntoo many descendant keys.",
      "properties": {
        "believed_at": {
          "format": "date-time",
          "title": "Believed At",
          "type": "string"
        },
        "evaluated_at": {
          "format": "date-time",
          "title": "Evaluated At",
          "type": "string"
        },
        "next_cursor": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Next Cursor"
        },
        "rows": {
          "items": {
            "$ref": "#/$defs/DocumentReference"
          },
          "title": "Rows",
          "type": "array"
        },
        "too_broad": {
          "anyOf": [
            {
              "$ref": "#/$defs/DocumentReferencesTooBroad"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        }
      },
      "required": [
        "rows",
        "evaluated_at",
        "believed_at"
      ],
      "title": "DocumentReferencesPage",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentReferencesRequest": {
      "additionalProperties": false,
      "description": "One ``document_references`` call (D140 \u00a76.2).\n\nExactly one of ``chunk_id`` (the chunk's version and section are the\nsource) or ``doc_id`` (with an optional ``section_key``). ``time``\nselects source versions; omitted, it is ``current`` \u2014 except with a\n``chunk_id``, where it is the chunk version's in-force time up to now.",
      "properties": {
        "chunk_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Chunk Id"
        },
        "cursor": {
          "anyOf": [
            {
              "minLength": 1,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Cursor"
        },
        "direction": {
          "default": "both",
          "enum": [
            "outgoing",
            "incoming",
            "both"
          ],
          "title": "Direction",
          "type": "string"
        },
        "doc_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Doc Id"
        },
        "kinds": {
          "anyOf": [
            {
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
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Kinds"
        },
        "limit": {
          "default": 50,
          "maximum": 200,
          "minimum": 1,
          "title": "Limit",
          "type": "integer"
        },
        "section_key": {
          "anyOf": [
            {
              "maxLength": 200,
              "minLength": 1,
              "pattern": "^[A-Za-z0-9_.:/-]+$",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Section Key"
        },
        "time": {
          "anyOf": [
            {
              "discriminator": {
                "mapping": {
                  "at": "#/$defs/AtReadTime",
                  "current": "#/$defs/CurrentReadTime",
                  "history": "#/$defs/HistoryReadTime",
                  "overlap": "#/$defs/OverlapReadTime"
                },
                "propertyName": "mode"
              },
              "oneOf": [
                {
                  "$ref": "#/$defs/CurrentReadTime"
                },
                {
                  "$ref": "#/$defs/AtReadTime"
                },
                {
                  "$ref": "#/$defs/OverlapReadTime"
                },
                {
                  "$ref": "#/$defs/HistoryReadTime"
                }
              ]
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Time"
        }
      },
      "title": "DocumentReferencesRequest",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentReferencesTooBroad": {
      "additionalProperties": false,
      "description": "The section resolves to more descendant keys than one call follows.",
      "properties": {
        "descendant_keys": {
          "title": "Descendant Keys",
          "type": "integer"
        },
        "explanation": {
          "title": "Explanation",
          "type": "string"
        },
        "limit": {
          "default": 1000,
          "title": "Limit",
          "type": "integer"
        },
        "reason": {
          "const": "too_broad",
          "default": "too_broad",
          "title": "Reason",
          "type": "string"
        }
      },
      "required": [
        "descendant_keys",
        "explanation"
      ],
      "title": "DocumentReferencesTooBroad",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentSearchFilters": {
      "additionalProperties": false,
      "description": "General document metadata filters (D134 \u00a73); every one given must hold.\n\n``authors`` and ``recipients`` match a person when any listed term equals\ntheir normalized address or appears as whole words in their normalized\nname (lower case, accents removed): ``\"alice\"`` matches \"Alice Nov\u00e1k\".\nDate ranges are inclusive and exclude documents that do not declare the\ndate.",
      "properties": {
        "authors": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Authors",
          "type": "array"
        },
        "created_from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string",
              "x-normalize-utc": true
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Created From"
        },
        "created_to": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string",
              "x-normalize-utc": true
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Created To"
        },
        "doc_ids": {
          "default": [],
          "items": {
            "format": "uuid",
            "type": "string"
          },
          "title": "Doc Ids",
          "type": "array"
        },
        "family": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Family",
          "type": "array"
        },
        "include_archived": {
          "default": false,
          "title": "Include Archived",
          "type": "boolean"
        },
        "language": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Language"
        },
        "modified_from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string",
              "x-normalize-utc": true
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Modified From"
        },
        "modified_to": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string",
              "x-normalize-utc": true
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Modified To"
        },
        "recipients": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Recipients",
          "type": "array"
        },
        "tags": {
          "anyOf": [
            {
              "$ref": "#/$defs/DocumentTagFilter"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "thread_ref": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Thread Ref"
        }
      },
      "title": "DocumentSearchFilters",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentSearchPage": {
      "additionalProperties": false,
      "description": "A page of ``search_documents`` results.",
      "properties": {
        "as_of": {
          "format": "date-time",
          "title": "As Of",
          "type": "string"
        },
        "documents": {
          "items": {
            "$ref": "#/$defs/DocumentSearchResult"
          },
          "title": "Documents",
          "type": "array"
        },
        "next_cursor": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Next Cursor"
        },
        "people_matched": {
          "default": [],
          "items": {
            "$ref": "#/$defs/DocumentPeopleMatch"
          },
          "title": "People Matched",
          "type": "array"
        },
        "scope_pending": {
          "anyOf": [
            {
              "$ref": "#/$defs/ScopePending"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "truncated": {
          "default": false,
          "title": "Truncated",
          "type": "boolean"
        }
      },
      "required": [
        "documents",
        "as_of"
      ],
      "title": "DocumentSearchPage",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentSearchPerson": {
      "additionalProperties": false,
      "description": "One author or recipient as the document declares them.",
      "properties": {
        "address": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Address"
        },
        "name": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Name"
        }
      },
      "title": "DocumentSearchPerson",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentSearchRequest": {
      "additionalProperties": false,
      "description": "One ``search_documents`` call.\n\nWith a ``query`` the results are ranked by name and content matches (top\n``k``); there is no cursor. Without a query they are every document the\nfilters match, newest judged-version ingest time first, paged by\n``limit`` and ``cursor`` (D154).",
      "properties": {
        "cursor": {
          "anyOf": [
            {
              "minLength": 1,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Cursor"
        },
        "filters": {
          "$ref": "#/$defs/DocumentSearchFilters",
          "default": {
            "authors": [],
            "created_from": null,
            "created_to": null,
            "doc_ids": [],
            "family": [],
            "include_archived": false,
            "language": null,
            "modified_from": null,
            "modified_to": null,
            "recipients": [],
            "tags": null,
            "thread_ref": null
          }
        },
        "k": {
          "default": 20,
          "maximum": 200,
          "minimum": 1,
          "title": "K",
          "type": "integer"
        },
        "limit": {
          "default": 50,
          "maximum": 200,
          "minimum": 1,
          "title": "Limit",
          "type": "integer"
        },
        "query": {
          "anyOf": [
            {
              "maxLength": 4096,
              "minLength": 1,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Query"
        },
        "time": {
          "anyOf": [
            {
              "discriminator": {
                "mapping": {
                  "at": "#/$defs/AtReadTime",
                  "current": "#/$defs/CurrentReadTime",
                  "history": "#/$defs/HistoryReadTime",
                  "overlap": "#/$defs/OverlapReadTime"
                },
                "propertyName": "mode"
              },
              "oneOf": [
                {
                  "$ref": "#/$defs/CurrentReadTime"
                },
                {
                  "$ref": "#/$defs/AtReadTime"
                },
                {
                  "$ref": "#/$defs/OverlapReadTime"
                },
                {
                  "$ref": "#/$defs/HistoryReadTime"
                }
              ]
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Time"
        },
        "versions": {
          "default": "current",
          "enum": [
            "current",
            "all"
          ],
          "title": "Versions",
          "type": "string"
        }
      },
      "title": "DocumentSearchRequest",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentSearchResult": {
      "additionalProperties": false,
      "description": "One matching document, described by the version it was judged by.",
      "properties": {
        "archived_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Archived At"
        },
        "authors": {
          "default": [],
          "items": {
            "$ref": "#/$defs/DocumentSearchPerson"
          },
          "title": "Authors",
          "type": "array"
        },
        "created_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Created At"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "effective": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EffectiveInterval"
          },
          "title": "Effective",
          "type": "array"
        },
        "extra": {
          "additionalProperties": {
            "$ref": "#/$defs/JsonValue"
          },
          "default": {},
          "title": "Extra",
          "type": "object"
        },
        "family": {
          "title": "Family",
          "type": "string"
        },
        "file_name": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "File Name"
        },
        "language": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Language"
        },
        "lineage_title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Lineage Title"
        },
        "matched_by": {
          "default": [],
          "items": {
            "enum": [
              "name",
              "content"
            ],
            "type": "string"
          },
          "title": "Matched By",
          "type": "array"
        },
        "matching_editions": {
          "default": [],
          "items": {
            "$ref": "#/$defs/MatchingEdition"
          },
          "title": "Matching Editions",
          "type": "array"
        },
        "modified_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Modified At"
        },
        "other_matching_version_ids": {
          "default": [],
          "items": {
            "format": "uuid",
            "type": "string"
          },
          "title": "Other Matching Version Ids",
          "type": "array"
        },
        "overview": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Overview"
        },
        "p3_path": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Relative corpus folder only for the served selected version with a matching nullable publication marker. Null for historical, raw-only, unpublished, updating or failed publications. Type/topic/title changes move it: re-resolve by doc_id; only the folder suffix is stable. Retain version_id and representation_id for exact source identity.",
          "title": "P3 Path"
        },
        "recipients": {
          "default": [],
          "items": {
            "$ref": "#/$defs/DocumentSearchPerson"
          },
          "title": "Recipients",
          "type": "array"
        },
        "representation_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Representation Id"
        },
        "score": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Score"
        },
        "served_version": {
          "default": true,
          "description": "Whether version_id is served, independently of corpus publication.",
          "title": "Served Version",
          "type": "boolean"
        },
        "source_path": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Path"
        },
        "status": {
          "enum": [
            "ingesting",
            "converting",
            "structuring",
            "ready",
            "failed",
            "deleted"
          ],
          "title": "Status",
          "type": "string"
        },
        "tags": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Tags",
          "type": "array"
        },
        "thread_ref": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Thread Ref"
        },
        "title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Title"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        },
        "version_no": {
          "title": "Version No",
          "type": "integer"
        }
      },
      "required": [
        "doc_id",
        "version_id",
        "version_no",
        "status",
        "family"
      ],
      "title": "DocumentSearchResult",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentStatusFilter": {
      "enum": [
        "ingesting",
        "converting",
        "structuring",
        "ready",
        "failed"
      ],
      "type": "string"
    },
    "DocumentSummary": {
      "additionalProperties": false,
      "properties": {
        "archived_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Archived At"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "first_seen_at": {
          "format": "date-time",
          "title": "First Seen At",
          "type": "string"
        },
        "latest": {
          "$ref": "#/$defs/DocumentVersionSummary"
        },
        "serving": {
          "title": "Serving",
          "type": "boolean"
        },
        "source_kind": {
          "title": "Source Kind",
          "type": "string"
        },
        "source_uri": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Uri"
        },
        "tags": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Tags",
          "type": "array"
        },
        "title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Title"
        }
      },
      "required": [
        "doc_id",
        "source_kind",
        "first_seen_at",
        "latest",
        "serving"
      ],
      "title": "DocumentSummary",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentTagFilter": {
      "additionalProperties": false,
      "description": "Caller tags a document must carry (D156 \u00a74.1); every list given must hold.\n\n``all``: the document has every listed tag; ``any``: at least one;\n``none``: none of them. A tag is a registered name (matched ignoring case)\nor a ``tag_id``; an unregistered tag fails the read with ``unknown_tag``\nbefore anything is searched. Tags are the document's (lineage's) current\ntags, also when a time scope reads an older version. An untagged document\nmatches ``none`` and fails ``all`` and ``any``.",
      "properties": {
        "all": {
          "default": [],
          "items": {
            "type": "string"
          },
          "maxItems": 32,
          "title": "All",
          "type": "array"
        },
        "any": {
          "default": [],
          "items": {
            "type": "string"
          },
          "maxItems": 32,
          "title": "Any",
          "type": "array"
        },
        "none": {
          "default": [],
          "items": {
            "type": "string"
          },
          "maxItems": 32,
          "title": "None",
          "type": "array"
        }
      },
      "title": "DocumentTagFilter",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentTags": {
      "additionalProperties": false,
      "description": "A document's tag names after a tag write.",
      "properties": {
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "tags": {
          "items": {
            "type": "string"
          },
          "title": "Tags",
          "type": "array"
        }
      },
      "required": [
        "doc_id",
        "tags"
      ],
      "title": "DocumentTags",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentTagsUpdate": {
      "additionalProperties": false,
      "description": "Change one document's tags atomically: ``add``/``remove``, or ``set``.\n\n``set`` replaces the whole set and excludes ``add`` and ``remove``; an\nempty ``set`` clears the document's tags. Removing a tag the document\ndoes not have is not an error.",
      "properties": {
        "add": {
          "default": [],
          "items": {
            "type": "string"
          },
          "maxItems": 64,
          "title": "Add",
          "type": "array"
        },
        "remove": {
          "default": [],
          "items": {
            "type": "string"
          },
          "maxItems": 64,
          "title": "Remove",
          "type": "array"
        },
        "set": {
          "anyOf": [
            {
              "items": {
                "type": "string"
              },
              "maxItems": 64,
              "type": "array"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Set"
        }
      },
      "title": "DocumentTagsUpdate",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentUnarchive": {
      "additionalProperties": false,
      "description": "What unarchiving one document restored (D159 \u00a72.3).\n\nUnarchive is the exact undo of the archive: the testimony it ended is\ncurrent again and the facts it closed that have support again are\nreopened. Unarchiving a live document answers zero counts.",
      "properties": {
        "claims_restored": {
          "minimum": 0,
          "title": "Claims Restored",
          "type": "integer"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "facts_reopened": {
          "minimum": 0,
          "title": "Facts Reopened",
          "type": "integer"
        }
      },
      "required": [
        "doc_id",
        "claims_restored",
        "facts_reopened"
      ],
      "title": "DocumentUnarchive",
      "type": "object",
      "x-extra": "forbid"
    },
    "DocumentVersionSummary": {
      "additionalProperties": false,
      "properties": {
        "error": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Error"
        },
        "ingested_at": {
          "format": "date-time",
          "title": "Ingested At",
          "type": "string"
        },
        "pending_processing_quote": {
          "anyOf": [
            {
              "$ref": "#/$defs/PendingProcessingQuote"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "x-exclude-if-none": true
        },
        "processing": {
          "anyOf": [
            {
              "enum": [
                "files_only",
                "sources",
                "full"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Processing",
          "x-exclude-if-none": true
        },
        "status": {
          "enum": [
            "ingesting",
            "converting",
            "structuring",
            "ready",
            "failed",
            "deleted"
          ],
          "title": "Status",
          "type": "string"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        },
        "version_no": {
          "title": "Version No",
          "type": "integer"
        }
      },
      "required": [
        "version_id",
        "version_no",
        "status",
        "ingested_at"
      ],
      "title": "DocumentVersionSummary",
      "type": "object",
      "x-extra": "forbid"
    },
    "EffectiveInterval": {
      "additionalProperties": false,
      "description": "One in-force interval ``[from, until)``; null bounds are open.",
      "properties": {
        "from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "From"
        },
        "until": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Until"
        },
        "until_declared": {
          "default": false,
          "title": "Until Declared",
          "type": "boolean"
        }
      },
      "required": [
        "from"
      ],
      "title": "EffectiveInterval",
      "type": "object",
      "x-extra": "forbid"
    },
    "EffectivePeriodInput": {
      "additionalProperties": false,
      "description": "One declared period during which a version's text is in force (D140).\n\nThe period is half-open: ``effective_from`` is included and\n``effective_until`` is not. Without ``effective_until`` the period lasts\nuntil the next declared start in the document's lineage, so declaring a\nnew edition ends its predecessor without touching it.",
      "properties": {
        "effective_from": {
          "format": "date-time",
          "title": "Effective From",
          "type": "string",
          "x-normalize-utc": true
        },
        "effective_until": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string",
              "x-normalize-utc": true
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Effective Until"
        }
      },
      "required": [
        "effective_from"
      ],
      "title": "EffectivePeriodInput",
      "type": "object",
      "x-extra": "forbid"
    },
    "EffectivePeriodsRequest": {
      "additionalProperties": false,
      "description": "The complete set of periods one version is in force for (D140).\n\nIt replaces the version's current declarations: periods not listed are\nretracted and new ones are declared, atomically. An empty set is allowed\nand leaves the version with no in-force period; the document keeps its\ndeclared effective time.",
      "properties": {
        "periods": {
          "items": {
            "$ref": "#/$defs/EffectivePeriodInput"
          },
          "maxItems": 1000,
          "title": "Periods",
          "type": "array"
        }
      },
      "required": [
        "periods"
      ],
      "title": "EffectivePeriodsRequest",
      "type": "object",
      "x-extra": "forbid"
    },
    "EffectivePeriodsSet": {
      "additionalProperties": false,
      "description": "What replacing one version's declared periods left in force.",
      "properties": {
        "declared": {
          "minimum": 0,
          "title": "Declared",
          "type": "integer"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "periods": {
          "items": {
            "$ref": "#/$defs/DeclaredEffectivePeriod"
          },
          "title": "Periods",
          "type": "array"
        },
        "retracted": {
          "minimum": 0,
          "title": "Retracted",
          "type": "integer"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        }
      },
      "required": [
        "doc_id",
        "version_id",
        "periods",
        "declared",
        "retracted"
      ],
      "title": "EffectivePeriodsSet",
      "type": "object",
      "x-extra": "forbid"
    },
    "EffectiveTimeCleared": {
      "additionalProperties": false,
      "description": "What leaving effective time did to one document (D140).\n\nEvery live declaration of the document is retracted and, when it had\ndeclared effective time, the document returns to \"the newest processed\nversion is current\" for every reader believing after ``cleared_at``.",
      "properties": {
        "cleared_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Cleared At"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "retracted": {
          "minimum": 0,
          "title": "Retracted",
          "type": "integer"
        }
      },
      "required": [
        "doc_id",
        "retracted",
        "cleared_at"
      ],
      "title": "EffectiveTimeCleared",
      "type": "object",
      "x-extra": "forbid"
    },
    "EntityCandidate": {
      "additionalProperties": false,
      "properties": {
        "canonical_name": {
          "title": "Canonical Name",
          "type": "string"
        },
        "context_hits": {
          "default": 0,
          "title": "Context Hits",
          "type": "integer"
        },
        "entity_id": {
          "format": "uuid",
          "title": "Entity Id",
          "type": "string"
        },
        "tier": {
          "title": "Tier",
          "type": "string"
        }
      },
      "required": [
        "entity_id",
        "canonical_name",
        "tier"
      ],
      "title": "EntityCandidate",
      "type": "object",
      "x-extra": "forbid"
    },
    "Envelope": {
      "additionalProperties": false,
      "properties": {
        "aggregate": {
          "anyOf": [
            {
              "$ref": "#/$defs/AggregateReport"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "changes": {
          "default": [],
          "items": {
            "$ref": "#/$defs/ChangeRecord"
          },
          "title": "Changes",
          "type": "array"
        },
        "chunks": {
          "default": [],
          "items": {
            "$ref": "#/$defs/ChunkEvidenceResult"
          },
          "title": "Chunks",
          "type": "array"
        },
        "dropped_by_hydration": {
          "default": 0,
          "title": "Dropped By Hydration",
          "type": "integer"
        },
        "edges": {
          "default": [],
          "items": {
            "$ref": "#/$defs/GraphEdge"
          },
          "title": "Edges",
          "type": "array"
        },
        "entities": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EntityCandidate"
          },
          "title": "Entities",
          "type": "array"
        },
        "evidence": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EvidenceResult"
          },
          "title": "Evidence",
          "type": "array"
        },
        "evidence_totals": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EvidenceTotal"
          },
          "title": "Evidence Totals",
          "type": "array"
        },
        "excluded_unstamped": {
          "default": 0,
          "minimum": 0,
          "title": "Excluded Unstamped",
          "type": "integer"
        },
        "fact_evidence": {
          "default": [],
          "items": {
            "$ref": "#/$defs/FactEvidence"
          },
          "title": "Fact Evidence",
          "type": "array"
        },
        "facts": {
          "default": [],
          "items": {
            "$ref": "#/$defs/FactResult"
          },
          "title": "Facts",
          "type": "array"
        },
        "freshness": {
          "$ref": "#/$defs/Freshness"
        },
        "grain": {
          "$ref": "#/$defs/Grain"
        },
        "negative": {
          "anyOf": [
            {
              "$ref": "#/$defs/Negative"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "next_cursor": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Next Cursor"
        },
        "nodes": {
          "default": [],
          "items": {
            "$ref": "#/$defs/GraphNode"
          },
          "title": "Nodes",
          "type": "array"
        },
        "pages": {
          "default": [],
          "items": {
            "$ref": "#/$defs/PageRef"
          },
          "title": "Pages",
          "type": "array"
        },
        "paths": {
          "default": [],
          "items": {
            "$ref": "#/$defs/GraphPath"
          },
          "title": "Paths",
          "type": "array"
        },
        "ranking": {
          "default": [],
          "items": {
            "$ref": "#/$defs/RankedItem"
          },
          "title": "Ranking",
          "type": "array"
        },
        "sources": {
          "default": [],
          "items": {
            "$ref": "#/$defs/SourceRecord"
          },
          "title": "Sources",
          "type": "array"
        },
        "temporal_scope": {
          "discriminator": {
            "mapping": {
              "as_of": "#/$defs/AsOfTemporalScope",
              "at": "#/$defs/AtTemporalScope",
              "current": "#/$defs/CurrentTemporalScope",
              "history": "#/$defs/HistoryTemporalScope",
              "overlap": "#/$defs/OverlapTemporalScope"
            },
            "propertyName": "mode"
          },
          "oneOf": [
            {
              "$ref": "#/$defs/CurrentTemporalScope"
            },
            {
              "$ref": "#/$defs/AtTemporalScope"
            },
            {
              "$ref": "#/$defs/OverlapTemporalScope"
            },
            {
              "$ref": "#/$defs/HistoryTemporalScope"
            },
            {
              "$ref": "#/$defs/AsOfTemporalScope"
            }
          ],
          "title": "Temporal Scope"
        },
        "transcript": {
          "default": [],
          "items": {
            "$ref": "#/$defs/TranscriptEntry"
          },
          "title": "Transcript",
          "type": "array"
        },
        "truncation": {
          "anyOf": [
            {
              "$ref": "#/$defs/Truncation"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        }
      },
      "required": [
        "grain",
        "temporal_scope",
        "freshness"
      ],
      "title": "Envelope",
      "type": "object",
      "x-extra": "forbid"
    },
    "EvidenceResult": {
      "additionalProperties": false,
      "properties": {
        "archived": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Archived",
          "x-exclude-if-none": true
        },
        "asserted_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Asserted At",
          "x-utc": true
        },
        "char_end": {
          "title": "Char End",
          "type": "integer"
        },
        "char_start": {
          "title": "Char Start",
          "type": "integer"
        },
        "chunk_id": {
          "format": "uuid",
          "title": "Chunk Id",
          "type": "string"
        },
        "claim_id": {
          "format": "uuid",
          "title": "Claim Id",
          "type": "string"
        },
        "claim_text": {
          "title": "Claim Text",
          "type": "string"
        },
        "claim_valid_from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Claim Valid From",
          "x-utc": true
        },
        "claim_valid_kind": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Claim Valid Kind"
        },
        "claim_valid_precision": {
          "default": "unknown",
          "title": "Claim Valid Precision",
          "type": "string"
        },
        "claim_valid_until": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Claim Valid Until",
          "x-utc": true
        },
        "corroboration_count": {
          "anyOf": [
            {
              "minimum": 1,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Corroboration Count"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "document_title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Document Title"
        },
        "effective": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EffectiveInterval"
          },
          "title": "Effective",
          "type": "array"
        },
        "evidence_spans": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EvidenceSpan"
          },
          "title": "Evidence Spans",
          "type": "array"
        },
        "grouped_claim_ids": {
          "default": [],
          "items": {
            "format": "uuid",
            "type": "string"
          },
          "title": "Grouped Claim Ids",
          "type": "array"
        },
        "is_attributed": {
          "title": "Is Attributed",
          "type": "boolean"
        },
        "is_current_testimony": {
          "title": "Is Current Testimony",
          "type": "boolean"
        },
        "occurrences": {
          "default": [],
          "items": {
            "$ref": "#/$defs/ClaimOccurrence"
          },
          "title": "Occurrences",
          "type": "array"
        },
        "representation_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Representation Id"
        },
        "source_kind": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Kind"
        },
        "source_span": {
          "title": "Source Span",
          "type": "string"
        },
        "version_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Id"
        }
      },
      "required": [
        "claim_id",
        "doc_id",
        "chunk_id",
        "claim_text",
        "source_span",
        "char_start",
        "char_end",
        "is_attributed",
        "is_current_testimony"
      ],
      "title": "EvidenceResult",
      "type": "object",
      "x-extra": "forbid"
    },
    "EvidenceSpan": {
      "additionalProperties": false,
      "description": "One half-open supporting range on the selected occurrence (D119).",
      "properties": {
        "char_end": {
          "minimum": 0,
          "title": "Char End",
          "type": "integer"
        },
        "char_start": {
          "minimum": 0,
          "title": "Char Start",
          "type": "integer"
        }
      },
      "required": [
        "char_start",
        "char_end"
      ],
      "title": "EvidenceSpan",
      "type": "object",
      "x-extra": "forbid"
    },
    "EvidenceTotal": {
      "additionalProperties": false,
      "properties": {
        "fact_id": {
          "format": "uuid",
          "title": "Fact Id",
          "type": "string"
        },
        "fact_kind": {
          "enum": [
            "relation",
            "observation"
          ],
          "title": "Fact Kind",
          "type": "string"
        },
        "in_documents_filter_total": {
          "anyOf": [
            {
              "minimum": 0,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "In Documents Filter Total",
          "x-exclude-if-none": true
        },
        "returned": {
          "minimum": 0,
          "title": "Returned",
          "type": "integer"
        },
        "stance": {
          "enum": [
            "supports",
            "contradicts"
          ],
          "title": "Stance",
          "type": "string"
        },
        "total": {
          "minimum": 0,
          "title": "Total",
          "type": "integer"
        }
      },
      "required": [
        "fact_kind",
        "fact_id",
        "stance",
        "returned",
        "total"
      ],
      "title": "EvidenceTotal",
      "type": "object",
      "x-extra": "forbid"
    },
    "FactEvidence": {
      "additionalProperties": false,
      "properties": {
        "claim_id": {
          "format": "uuid",
          "title": "Claim Id",
          "type": "string"
        },
        "fact_id": {
          "format": "uuid",
          "title": "Fact Id",
          "type": "string"
        },
        "fact_kind": {
          "enum": [
            "relation",
            "observation"
          ],
          "title": "Fact Kind",
          "type": "string"
        },
        "in_documents_filter": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "In Documents Filter",
          "x-exclude-if-none": true
        },
        "stance": {
          "enum": [
            "supports",
            "contradicts"
          ],
          "title": "Stance",
          "type": "string"
        }
      },
      "required": [
        "fact_kind",
        "fact_id",
        "claim_id",
        "stance"
      ],
      "title": "FactEvidence",
      "type": "object",
      "x-extra": "forbid"
    },
    "FactResult": {
      "additionalProperties": false,
      "properties": {
        "contradiction": {
          "anyOf": [
            {
              "$ref": "#/$defs/Contradiction"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "contradiction_group": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Contradiction Group"
        },
        "evidence_count": {
          "title": "Evidence Count",
          "type": "integer"
        },
        "fact_id": {
          "format": "uuid",
          "title": "Fact Id",
          "type": "string"
        },
        "kind": {
          "title": "Kind",
          "type": "string"
        },
        "label": {
          "title": "Label",
          "type": "string"
        },
        "support": {
          "$ref": "#/$defs/FactSupport",
          "default": "current"
        },
        "temporal_match": {
          "$ref": "#/$defs/TemporalMatch",
          "default": "possible"
        },
        "validity": {
          "$ref": "#/$defs/Validity"
        }
      },
      "required": [
        "fact_id",
        "kind",
        "label",
        "evidence_count",
        "validity"
      ],
      "title": "FactResult",
      "type": "object",
      "x-extra": "forbid"
    },
    "FactSupport": {
      "enum": [
        "current",
        "withdrawn"
      ],
      "title": "FactSupport",
      "type": "string"
    },
    "Forget": {
      "additionalProperties": false,
      "description": "One forget record (D159 \u00a73.5): IDs and progress, never content.\n\nFrom the request on, the document is gone from every read; ``status``\nsays how far erasing what was derived from it has come.\n``blocking_k_paths`` lists the authored knowledge pages whose owner must\nremove their citation of the document before the forget completes, and\n``last_error`` the code of the last failed sweep, which is retried.",
      "properties": {
        "blocking_k_paths": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Blocking K Paths",
          "type": "array"
        },
        "completed_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Completed At"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "forget_id": {
          "format": "uuid",
          "title": "Forget Id",
          "type": "string"
        },
        "last_error": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Last Error"
        },
        "requested_at": {
          "format": "date-time",
          "title": "Requested At",
          "type": "string"
        },
        "status": {
          "enum": [
            "erasing",
            "waiting_for_redaction",
            "complete"
          ],
          "title": "Status",
          "type": "string"
        }
      },
      "required": [
        "forget_id",
        "doc_id",
        "status",
        "requested_at"
      ],
      "title": "Forget",
      "type": "object",
      "x-extra": "forbid"
    },
    "ForgetList": {
      "additionalProperties": false,
      "description": "The deployment's forget records, oldest first.",
      "properties": {
        "forgets": {
          "items": {
            "$ref": "#/$defs/Forget"
          },
          "title": "Forgets",
          "type": "array"
        }
      },
      "required": [
        "forgets"
      ],
      "title": "ForgetList",
      "type": "object",
      "x-extra": "forbid"
    },
    "Freshness": {
      "additionalProperties": false,
      "properties": {
        "k": {
          "anyOf": [
            {
              "$ref": "#/$defs/KFreshness"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "p1_believed_at_horizon": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "P1 Believed At Horizon",
          "x-utc": true
        },
        "p1_written_inline": {
          "default": true,
          "title": "P1 Written Inline",
          "type": "boolean"
        },
        "pg_live_ts": {
          "format": "date-time",
          "title": "Pg Live Ts",
          "type": "string",
          "x-utc": true
        },
        "scope_pending": {
          "anyOf": [
            {
              "$ref": "#/$defs/ScopePending"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        }
      },
      "required": [
        "pg_live_ts"
      ],
      "title": "Freshness",
      "type": "object",
      "x-extra": "forbid"
    },
    "Grain": {
      "enum": [
        "fact",
        "evidence",
        "compiled",
        "composite"
      ],
      "title": "Grain",
      "type": "string"
    },
    "GraphEdge": {
      "additionalProperties": false,
      "description": "One traversed relation; on a citation path, a document reference.\n\n``bindings`` and ``source_labels`` are the distinct, sorted ``binding`` and\nnon-null ``source_label`` values of the references a citation edge stands\nfor. Both are empty on entity edges.",
      "properties": {
        "bindings": {
          "default": [],
          "items": {
            "enum": [
              "floating",
              "pinned"
            ],
            "type": "string"
          },
          "title": "Bindings",
          "type": "array"
        },
        "evidence_count": {
          "title": "Evidence Count",
          "type": "integer"
        },
        "fact": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Fact"
        },
        "ingested_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Ingested At",
          "x-utc": true
        },
        "invalidated_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Invalidated At",
          "x-utc": true
        },
        "object_id": {
          "format": "uuid",
          "title": "Object Id",
          "type": "string"
        },
        "predicate": {
          "title": "Predicate",
          "type": "string"
        },
        "relation_id": {
          "format": "uuid",
          "title": "Relation Id",
          "type": "string"
        },
        "source_labels": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Source Labels",
          "type": "array"
        },
        "subject_id": {
          "format": "uuid",
          "title": "Subject Id",
          "type": "string"
        },
        "support": {
          "$ref": "#/$defs/FactSupport",
          "default": "current"
        },
        "valid_from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Valid From",
          "x-utc": true
        },
        "valid_precision": {
          "$ref": "#/$defs/ClaimValidPrecision",
          "default": "unknown"
        },
        "valid_until": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Valid Until",
          "x-utc": true
        }
      },
      "required": [
        "relation_id",
        "subject_id",
        "object_id",
        "predicate",
        "fact",
        "evidence_count",
        "valid_from",
        "valid_until",
        "ingested_at",
        "invalidated_at"
      ],
      "title": "GraphEdge",
      "type": "object",
      "x-extra": "forbid"
    },
    "GraphInvocation": {
      "additionalProperties": false,
      "description": "One graph helper's terminal work and truncation disclosure.",
      "properties": {
        "applied_believed_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Applied Believed At"
        },
        "applied_valid_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Applied Valid At"
        },
        "effective_depth": {
          "minimum": 1,
          "title": "Effective Depth",
          "type": "integer"
        },
        "effective_expansion_budget": {
          "minimum": 1,
          "title": "Effective Expansion Budget",
          "type": "integer"
        },
        "effective_frontier_budget": {
          "minimum": 1,
          "title": "Effective Frontier Budget",
          "type": "integer"
        },
        "effective_result_budget": {
          "minimum": 1,
          "title": "Effective Result Budget",
          "type": "integer"
        },
        "effective_time_budget_ms": {
          "minimum": 1,
          "title": "Effective Time Budget Ms",
          "type": "integer"
        },
        "evaluated_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Evaluated At"
        },
        "examined_edges": {
          "minimum": 0,
          "title": "Examined Edges",
          "type": "integer"
        },
        "function": {
          "enum": [
            "graph_neighborhood",
            "graph_path",
            "graph_citation_path"
          ],
          "title": "Function",
          "type": "string"
        },
        "ordinal": {
          "minimum": 0,
          "title": "Ordinal",
          "type": "integer"
        },
        "returned_paths": {
          "minimum": 0,
          "title": "Returned Paths",
          "type": "integer"
        },
        "truncated": {
          "title": "Truncated",
          "type": "boolean"
        },
        "truncation_reason": {
          "anyOf": [
            {
              "enum": [
                "depth_budget",
                "expansion_budget",
                "frontier_budget",
                "result_budget",
                "time_budget"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Truncation Reason"
        }
      },
      "required": [
        "ordinal",
        "function",
        "truncated",
        "examined_edges",
        "returned_paths",
        "effective_depth",
        "effective_expansion_budget",
        "effective_frontier_budget",
        "effective_result_budget",
        "effective_time_budget_ms"
      ],
      "title": "GraphInvocation",
      "type": "object",
      "x-extra": "forbid"
    },
    "GraphNode": {
      "additionalProperties": false,
      "properties": {
        "entity_id": {
          "format": "uuid",
          "title": "Entity Id",
          "type": "string"
        },
        "hops": {
          "minimum": 0,
          "title": "Hops",
          "type": "integer"
        },
        "name": {
          "title": "Name",
          "type": "string"
        }
      },
      "required": [
        "entity_id",
        "name",
        "hops"
      ],
      "title": "GraphNode",
      "type": "object",
      "x-extra": "forbid"
    },
    "GraphPath": {
      "additionalProperties": false,
      "properties": {
        "edges": {
          "items": {
            "$ref": "#/$defs/GraphEdge"
          },
          "minItems": 1,
          "title": "Edges",
          "type": "array"
        },
        "length": {
          "minimum": 1,
          "title": "Length",
          "type": "integer"
        },
        "nodes": {
          "items": {
            "$ref": "#/$defs/GraphNode"
          },
          "minItems": 2,
          "title": "Nodes",
          "type": "array"
        }
      },
      "required": [
        "length",
        "nodes",
        "edges"
      ],
      "title": "GraphPath",
      "type": "object",
      "x-extra": "forbid"
    },
    "HistoryReadTime": {
      "additionalProperties": false,
      "description": "Every text in force at any instant up to now.",
      "properties": {
        "mode": {
          "const": "history",
          "default": "history",
          "title": "Mode",
          "type": "string"
        }
      },
      "title": "HistoryReadTime",
      "type": "object"
    },
    "HistoryTemporalScope": {
      "additionalProperties": false,
      "properties": {
        "believed_at": {
          "format": "date-time",
          "title": "Believed At",
          "type": "string",
          "x-utc": true
        },
        "evaluated_at": {
          "format": "date-time",
          "title": "Evaluated At",
          "type": "string",
          "x-utc": true
        },
        "identity_regime": {
          "$ref": "#/$defs/IdentityRegime",
          "default": "current"
        },
        "mode": {
          "const": "history",
          "default": "history",
          "title": "Mode",
          "type": "string"
        }
      },
      "required": [
        "evaluated_at",
        "believed_at"
      ],
      "title": "HistoryTemporalScope",
      "type": "object",
      "x-extra": "forbid"
    },
    "IdentityMerge": {
      "additionalProperties": false,
      "description": "One merge of two entities: ids, names, who decided it, and its reversal.\n\n``decided_by`` is ``auto`` for the identity job and ``human`` for an\nexplicit decision. ``p_same`` and ``guard`` describe an automatic merge\nand are null for an explicit one. ``reversal`` is set once the merge was\nunmerged.",
      "properties": {
        "absorbed_id": {
          "format": "uuid",
          "title": "Absorbed Id",
          "type": "string"
        },
        "absorbed_name": {
          "title": "Absorbed Name",
          "type": "string"
        },
        "decided_at": {
          "format": "date-time",
          "title": "Decided At",
          "type": "string"
        },
        "decided_by": {
          "enum": [
            "auto",
            "human"
          ],
          "title": "Decided By",
          "type": "string"
        },
        "guard": {
          "anyOf": [
            {
              "$ref": "#/$defs/IdentityMergeGuard"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "merge_id": {
          "format": "uuid",
          "title": "Merge Id",
          "type": "string"
        },
        "p_same": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "P Same"
        },
        "reversal": {
          "anyOf": [
            {
              "$ref": "#/$defs/IdentityMergeReversal"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "survivor_id": {
          "format": "uuid",
          "title": "Survivor Id",
          "type": "string"
        },
        "survivor_name": {
          "title": "Survivor Name",
          "type": "string"
        }
      },
      "required": [
        "merge_id",
        "survivor_id",
        "survivor_name",
        "absorbed_id",
        "absorbed_name",
        "decided_by",
        "decided_at"
      ],
      "title": "IdentityMerge",
      "type": "object",
      "x-extra": "forbid"
    },
    "IdentityMergeGuard": {
      "additionalProperties": false,
      "description": "The guard that fired on an automatic merge (D166 \u00a78.2).\n\n``kind`` is ``hub`` (independent documents mentioning each side) or\n``closure`` (members of each side). ``survivor_value`` and\n``absorbed_value`` are those counts, ``cap`` the guard's limit and ``bar``\nthe ``p_same`` a guarded pair needed to merge.",
      "properties": {
        "absorbed_value": {
          "title": "Absorbed Value",
          "type": "integer"
        },
        "bar": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Bar"
        },
        "cap": {
          "title": "Cap",
          "type": "integer"
        },
        "kind": {
          "enum": [
            "hub",
            "closure"
          ],
          "title": "Kind",
          "type": "string"
        },
        "survivor_value": {
          "title": "Survivor Value",
          "type": "integer"
        }
      },
      "required": [
        "kind",
        "survivor_value",
        "absorbed_value",
        "cap"
      ],
      "title": "IdentityMergeGuard",
      "type": "object",
      "x-extra": "forbid"
    },
    "IdentityMergePage": {
      "additionalProperties": false,
      "description": "One page of merges, newest first; pass ``next_cursor`` for the next.",
      "properties": {
        "merges": {
          "items": {
            "$ref": "#/$defs/IdentityMerge"
          },
          "title": "Merges",
          "type": "array"
        },
        "next_cursor": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Next Cursor"
        }
      },
      "required": [
        "merges"
      ],
      "title": "IdentityMergePage",
      "type": "object",
      "x-extra": "forbid"
    },
    "IdentityMergeReversal": {
      "additionalProperties": false,
      "description": "The unmerge that reversed a merge (D166 \u00a78.4).",
      "properties": {
        "reversal_id": {
          "format": "uuid",
          "title": "Reversal Id",
          "type": "string"
        },
        "reversed_at": {
          "format": "date-time",
          "title": "Reversed At",
          "type": "string"
        }
      },
      "required": [
        "reversal_id",
        "reversed_at"
      ],
      "title": "IdentityMergeReversal",
      "type": "object",
      "x-extra": "forbid"
    },
    "IdentityPairDecision": {
      "additionalProperties": false,
      "description": "The state a pair decision left: the current roots of the two ids.\n\nOne root after ``merge``, two after ``keep_apart``. ``merge_id`` is the\nmerge this call made; null when there was nothing to merge.",
      "properties": {
        "decision": {
          "enum": [
            "merge",
            "keep_apart"
          ],
          "title": "Decision",
          "type": "string"
        },
        "merge_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Merge Id"
        },
        "roots": {
          "items": {
            "format": "uuid",
            "type": "string"
          },
          "title": "Roots",
          "type": "array"
        }
      },
      "required": [
        "decision",
        "roots"
      ],
      "title": "IdentityPairDecision",
      "type": "object",
      "x-extra": "forbid"
    },
    "IdentityPairDecisionRequest": {
      "additionalProperties": false,
      "description": "An explicit decision that two entities are, or are not, the same.\n\nNo other field is accepted: an explicit decision carries no free text.",
      "properties": {
        "decision": {
          "enum": [
            "merge",
            "keep_apart"
          ],
          "title": "Decision",
          "type": "string"
        },
        "entity_a": {
          "format": "uuid",
          "title": "Entity A",
          "type": "string"
        },
        "entity_b": {
          "format": "uuid",
          "title": "Entity B",
          "type": "string"
        }
      },
      "required": [
        "entity_a",
        "entity_b",
        "decision"
      ],
      "title": "IdentityPairDecisionRequest",
      "type": "object",
      "x-extra": "forbid"
    },
    "IdentityRegime": {
      "enum": [
        "current",
        "as_of"
      ],
      "title": "IdentityRegime",
      "type": "string"
    },
    "IdentityUnmerge": {
      "additionalProperties": false,
      "description": "What one unmerge left in place (D166 \u00a78.4).\n\n``already_reversed`` is true when the merge had been reversed before; the\nreversal is then the existing one. ``snapshot_erased`` is true when a\nforget had erased the merge's membership snapshot, so mentions decided\nelsewhere after the merge stayed there.",
      "properties": {
        "already_reversed": {
          "title": "Already Reversed",
          "type": "boolean"
        },
        "reversal_id": {
          "format": "uuid",
          "title": "Reversal Id",
          "type": "string"
        },
        "snapshot_erased": {
          "title": "Snapshot Erased",
          "type": "boolean"
        }
      },
      "required": [
        "reversal_id",
        "already_reversed",
        "snapshot_erased"
      ],
      "title": "IdentityUnmerge",
      "type": "object",
      "x-extra": "forbid"
    },
    "IngestProcessingLevels": {
      "additionalProperties": false,
      "description": "Per-file processing levels accepted by this deployment and its default (D185).",
      "properties": {
        "default": {
          "enum": [
            "files_only",
            "sources",
            "full"
          ],
          "title": "Default",
          "type": "string"
        },
        "levels": {
          "items": {
            "enum": [
              "files_only",
              "sources",
              "full"
            ],
            "type": "string"
          },
          "title": "Levels",
          "type": "array"
        }
      },
      "required": [
        "levels",
        "default"
      ],
      "title": "IngestProcessingLevels",
      "type": "object",
      "x-extra": "forbid"
    },
    "IngestedVersion": {
      "additionalProperties": false,
      "properties": {
        "byte_size": {
          "anyOf": [
            {
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Byte Size",
          "x-exclude": true
        },
        "content_hash": {
          "title": "Content Hash",
          "type": "string"
        },
        "created": {
          "title": "Created",
          "type": "boolean"
        },
        "deployment_id": {
          "format": "uuid",
          "title": "Deployment Id",
          "type": "string"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "mime": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Mime"
        },
        "opaque_lineage_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Opaque Lineage Id",
          "x-exclude": true
        },
        "opaque_source_version_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Opaque Source Version Id",
          "x-exclude": true
        },
        "parked": {
          "anyOf": [
            {
              "const": "no_route",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Parked"
        },
        "processing": {
          "anyOf": [
            {
              "enum": [
                "files_only",
                "sources",
                "full"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Processing",
          "x-exclude-if-none": true
        },
        "processing_admission": {
          "default": "not_required",
          "enum": [
            "not_required",
            "pending"
          ],
          "title": "Processing Admission",
          "type": "string",
          "x-exclude": true
        },
        "registered_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Registered At",
          "x-exclude": true
        },
        "storage_registration_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Storage Registration Id",
          "x-exclude": true
        },
        "title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Title"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        },
        "version_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Key"
        },
        "versioning_mode": {
          "anyOf": [
            {
              "enum": [
                "snapshot",
                "living"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Versioning Mode"
        }
      },
      "required": [
        "deployment_id",
        "doc_id",
        "version_id",
        "content_hash",
        "created"
      ],
      "title": "IngestedVersion",
      "type": "object",
      "x-extra": "forbid"
    },
    "IssuedKey": {
      "description": "The key a successful device grant returns, with what the client stores.",
      "properties": {
        "default_project": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Default Project"
        },
        "expires_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Expires At"
        },
        "key": {
          "format": "password",
          "title": "Key",
          "type": "string",
          "writeOnly": true
        },
        "key_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Key Id"
        }
      },
      "required": [
        "key",
        "key_id",
        "expires_at",
        "default_project"
      ],
      "title": "IssuedKey",
      "type": "object",
      "x-extra": "ignore"
    },
    "IssuerMetadata": {
      "description": "The fields of the issuer's authorization-server metadata the client uses.",
      "properties": {
        "device_authorization_endpoint": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Device Authorization Endpoint"
        },
        "issuer": {
          "title": "Issuer",
          "type": "string"
        },
        "jwks_uri": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Jwks Uri"
        },
        "remember_account_endpoint": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Remember Account Endpoint"
        },
        "remember_mcp_endpoint": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Remember Mcp Endpoint"
        },
        "remember_project_endpoint": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Remember Project Endpoint"
        },
        "revocation_endpoint": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Revocation Endpoint"
        },
        "token_endpoint": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Token Endpoint"
        }
      },
      "required": [
        "issuer"
      ],
      "title": "IssuerMetadata",
      "type": "object",
      "x-extra": "ignore"
    },
    "JsonValue": {
      "anyOf": [
        {
          "additionalProperties": {
            "$ref": "#/$defs/JsonValue"
          },
          "type": "object"
        },
        {
          "items": {
            "$ref": "#/$defs/JsonValue"
          },
          "type": "array"
        },
        {
          "type": "string"
        },
        {
          "type": "number"
        },
        {
          "type": "boolean"
        },
        {
          "type": "null"
        }
      ]
    },
    "KFreshness": {
      "additionalProperties": false,
      "properties": {
        "compiled_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Compiled At",
          "x-utc": true
        },
        "open_flags": {
          "default": 0,
          "minimum": 0,
          "title": "Open Flags",
          "type": "integer"
        },
        "stale": {
          "default": false,
          "title": "Stale",
          "type": "boolean"
        }
      },
      "title": "KFreshness",
      "type": "object",
      "x-extra": "forbid"
    },
    "KeyClaims": {
      "description": "The claims of a signed key, read **without verifying the signature**.\n\nOnly for routing and display: the engine perimeter verifies every key.",
      "properties": {
        "exp": {
          "anyOf": [
            {
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Exp"
        },
        "iss": {
          "minLength": 1,
          "title": "Iss",
          "type": "string"
        },
        "jti": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Jti"
        },
        "org": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Org"
        },
        "permissions": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Permissions",
          "type": "array"
        },
        "projects": {
          "anyOf": [
            {
              "items": {
                "type": "string"
              },
              "type": "array"
            },
            {
              "const": "org:*",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Projects"
        },
        "sub": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Sub"
        }
      },
      "required": [
        "iss"
      ],
      "title": "KeyClaims",
      "type": "object",
      "x-extra": "ignore"
    },
    "MatchingEdition": {
      "additionalProperties": false,
      "description": "One candidate edition of a periodised document that matched (D140 \u00a73.5).\n\n``version_id`` with ``representation_id`` is the ``source_open`` handle\nthat opens exactly this edition.",
      "properties": {
        "effective": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EffectiveInterval"
          },
          "title": "Effective",
          "type": "array"
        },
        "representation_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Representation Id"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        },
        "version_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Key"
        },
        "version_no": {
          "title": "Version No",
          "type": "integer"
        }
      },
      "required": [
        "version_id",
        "version_no"
      ],
      "title": "MatchingEdition",
      "type": "object",
      "x-extra": "forbid"
    },
    "NamedReferenceTarget": {
      "additionalProperties": false,
      "description": "The target exactly as the source names it (source content).",
      "properties": {
        "section_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Section Key"
        },
        "source_kind": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Kind"
        },
        "source_ref": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Ref"
        },
        "version_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Key"
        }
      },
      "title": "NamedReferenceTarget",
      "type": "object",
      "x-extra": "forbid"
    },
    "Negative": {
      "additionalProperties": false,
      "properties": {
        "explanation": {
          "minLength": 1,
          "title": "Explanation",
          "type": "string"
        },
        "kind": {
          "$ref": "#/$defs/NegativeKind"
        },
        "workaround": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Workaround"
        }
      },
      "required": [
        "kind",
        "explanation"
      ],
      "title": "Negative",
      "type": "object",
      "x-extra": "forbid"
    },
    "NegativeKind": {
      "enum": [
        "unknown_entity",
        "known_empty",
        "boundary"
      ],
      "title": "NegativeKind",
      "type": "string"
    },
    "OverlapReadTime": {
      "additionalProperties": false,
      "description": "Text in force at any instant of an inclusive window.",
      "properties": {
        "from": {
          "format": "date-time",
          "title": "From",
          "type": "string",
          "x-normalize-utc": true
        },
        "mode": {
          "const": "overlap",
          "default": "overlap",
          "title": "Mode",
          "type": "string"
        },
        "to": {
          "format": "date-time",
          "title": "To",
          "type": "string",
          "x-normalize-utc": true
        }
      },
      "required": [
        "from",
        "to"
      ],
      "title": "OverlapReadTime",
      "type": "object"
    },
    "OverlapTemporalScope": {
      "additionalProperties": false,
      "properties": {
        "believed_at": {
          "format": "date-time",
          "title": "Believed At",
          "type": "string",
          "x-utc": true
        },
        "evaluated_at": {
          "format": "date-time",
          "title": "Evaluated At",
          "type": "string",
          "x-utc": true
        },
        "from": {
          "format": "date-time",
          "title": "From",
          "type": "string",
          "x-utc": true
        },
        "identity_regime": {
          "$ref": "#/$defs/IdentityRegime",
          "default": "current"
        },
        "mode": {
          "const": "overlap",
          "default": "overlap",
          "title": "Mode",
          "type": "string"
        },
        "to": {
          "format": "date-time",
          "title": "To",
          "type": "string",
          "x-utc": true
        }
      },
      "required": [
        "from",
        "to",
        "evaluated_at",
        "believed_at"
      ],
      "title": "OverlapTemporalScope",
      "type": "object",
      "x-extra": "forbid"
    },
    "PageRef": {
      "additionalProperties": false,
      "properties": {
        "artifact_id": {
          "format": "uuid",
          "title": "Artifact Id",
          "type": "string"
        },
        "git_path": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Git Path"
        },
        "last_compiled_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Last Compiled At",
          "x-utc": true
        },
        "open_review_flags": {
          "default": 0,
          "minimum": 0,
          "title": "Open Review Flags",
          "type": "integer"
        },
        "page_kind": {
          "title": "Page Kind",
          "type": "string"
        },
        "page_summary": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Page Summary"
        },
        "redaction_required": {
          "default": false,
          "title": "Redaction Required",
          "type": "boolean"
        },
        "stale": {
          "default": false,
          "title": "Stale",
          "type": "boolean"
        },
        "status": {
          "title": "Status",
          "type": "string"
        }
      },
      "required": [
        "artifact_id",
        "page_kind",
        "git_path",
        "page_summary",
        "last_compiled_at",
        "status"
      ],
      "title": "PageRef",
      "type": "object",
      "x-extra": "forbid"
    },
    "PendingProcessingQuote": {
      "additionalProperties": false,
      "description": "Reference to the frozen processing quote for the enclosing version.",
      "properties": {
        "expires_at": {
          "format": "date-time",
          "title": "Expires At",
          "type": "string"
        },
        "quote_digest": {
          "pattern": "^[0-9a-f]{64}$",
          "title": "Quote Digest",
          "type": "string"
        },
        "quote_id": {
          "format": "uuid",
          "title": "Quote Id",
          "type": "string"
        }
      },
      "required": [
        "quote_id",
        "quote_digest",
        "expires_at"
      ],
      "title": "PendingProcessingQuote",
      "type": "object",
      "x-extra": "forbid"
    },
    "PendingRevocation": {
      "additionalProperties": false,
      "description": "One replaced key whose revocation the issuer has not yet confirmed.",
      "properties": {
        "issuer": {
          "title": "Issuer",
          "type": "string"
        },
        "key": {
          "format": "password",
          "title": "Key",
          "type": "string",
          "writeOnly": true
        },
        "key_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Key Id"
        }
      },
      "required": [
        "issuer",
        "key"
      ],
      "title": "PendingRevocation",
      "type": "object",
      "x-extra": "forbid"
    },
    "PendingRevocations": {
      "additionalProperties": false,
      "description": "Every key still awaiting revocation, oldest first.",
      "properties": {
        "entries": {
          "default": [],
          "items": {
            "$ref": "#/$defs/PendingRevocation"
          },
          "title": "Entries",
          "type": "array"
        },
        "version": {
          "const": 2,
          "title": "Version",
          "type": "integer"
        }
      },
      "required": [
        "version"
      ],
      "title": "PendingRevocations",
      "type": "object",
      "x-extra": "forbid"
    },
    "PipelineReadinessReport": {
      "additionalProperties": false,
      "properties": {
        "build_revision": {
          "default": "",
          "title": "Build Revision",
          "type": "string"
        },
        "capabilities": {
          "additionalProperties": {
            "$ref": "#/$defs/CapabilityReadiness"
          },
          "propertyNames": {
            "enum": [
              "pipeline",
              "p1",
              "live_graph",
              "p3"
            ]
          },
          "title": "Capabilities",
          "type": "object"
        },
        "document_binding_generation": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Document Binding Generation"
        },
        "model_bindings": {
          "additionalProperties": {
            "type": "string"
          },
          "default": {},
          "title": "Model Bindings",
          "type": "object"
        },
        "ready": {
          "title": "Ready",
          "type": "boolean"
        },
        "versions": {
          "items": {
            "$ref": "#/$defs/VersionPipelineReadiness"
          },
          "title": "Versions",
          "type": "array"
        }
      },
      "required": [
        "ready",
        "versions",
        "capabilities"
      ],
      "title": "PipelineReadinessReport",
      "type": "object",
      "x-extra": "forbid"
    },
    "PipelineStageReadiness": {
      "additionalProperties": false,
      "properties": {
        "blocked_by": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "description": "Dead-lettered prerequisite preventing this missing stage from running.",
          "title": "Blocked By",
          "x-exclude-if-none": true
        },
        "component_version": {
          "title": "Component Version",
          "type": "string"
        },
        "defer_reason": {
          "anyOf": [
            {
              "enum": [
                "scheduled",
                "retry_backoff",
                "budget",
                "no_route",
                "admission"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Defer Reason"
        },
        "finished_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Finished At"
        },
        "stage": {
          "title": "Stage",
          "type": "string"
        },
        "status": {
          "enum": [
            "missing",
            "pending",
            "running",
            "succeeded",
            "failed",
            "dead_letter",
            "skipped"
          ],
          "title": "Status",
          "type": "string"
        }
      },
      "required": [
        "stage",
        "component_version",
        "status"
      ],
      "title": "PipelineStageReadiness",
      "type": "object",
      "x-extra": "forbid"
    },
    "ProcessingLayerStates": {
      "additionalProperties": false,
      "description": "What ``GET /processing-layers`` reports for the two switchable layers.\n\n``backfilling`` means the layer is enabled but some versions processed\nwhile it was off have not been processed by it yet.",
      "properties": {
        "claims": {
          "enum": [
            "enabled",
            "backfilling",
            "disabled"
          ],
          "title": "Claims",
          "type": "string"
        },
        "facts": {
          "enum": [
            "enabled",
            "backfilling",
            "disabled"
          ],
          "title": "Facts",
          "type": "string"
        }
      },
      "required": [
        "claims",
        "facts"
      ],
      "title": "ProcessingLayerStates",
      "type": "object",
      "x-extra": "forbid"
    },
    "ProcessingLevel": {
      "enum": [
        "files_only",
        "sources",
        "full"
      ],
      "type": "string"
    },
    "QueryErrorCode": {
      "description": "Every public failure code, exactly as bound in design \u00a74.1.",
      "enum": [
        "parse_error",
        "multiple_statements",
        "statement_not_allowed",
        "relation_not_allowed",
        "function_not_allowed",
        "function_placement_not_allowed",
        "operator_not_allowed",
        "invalid_parameter",
        "schema_version_mismatch",
        "unbounded_recursion",
        "quota_exceeded",
        "concurrency_exceeded",
        "saved_query_not_found",
        "saved_query_disabled",
        "saved_query_incompatible",
        "saved_query_revalidation_pending",
        "statement_timeout",
        "lock_timeout",
        "cancelled",
        "resource_limit",
        "execution_error",
        "pg_unavailable",
        "p1_unavailable",
        "graph_unavailable",
        "corpus_body_unavailable",
        "generation_unavailable",
        "confirmation_failed"
      ],
      "title": "QueryErrorCode",
      "type": "string"
    },
    "QueryResult": {
      "additionalProperties": false,
      "description": "One complete `QueryResult/v1` response.",
      "properties": {
        "columns": {
          "default": [],
          "items": {
            "$ref": "#/$defs/ResultColumn"
          },
          "title": "Columns",
          "type": "array"
        },
        "contract": {
          "const": "QueryResult/v1",
          "default": "QueryResult/v1",
          "title": "Contract",
          "type": "string"
        },
        "deployment_id": {
          "format": "uuid",
          "title": "Deployment Id",
          "type": "string"
        },
        "elapsed_ms": {
          "minimum": 0,
          "title": "Elapsed Ms",
          "type": "number"
        },
        "empty_result": {
          "default": false,
          "title": "Empty Result",
          "type": "boolean"
        },
        "error_code": {
          "anyOf": [
            {
              "$ref": "#/$defs/QueryErrorCode"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "error_message": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Error Message"
        },
        "evaluated_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Evaluated At"
        },
        "execution_started_at": {
          "format": "date-time",
          "title": "Execution Started At",
          "type": "string"
        },
        "grade": {
          "const": "exploratory_tabular",
          "default": "exploratory_tabular",
          "title": "Grade",
          "type": "string"
        },
        "graph_invocations": {
          "default": [],
          "items": {
            "$ref": "#/$defs/GraphInvocation"
          },
          "title": "Graph Invocations",
          "type": "array"
        },
        "limits": {
          "$ref": "#/$defs/ResultLimits"
        },
        "negative_kind": {
          "default": null,
          "title": "Negative Kind",
          "type": "null"
        },
        "ordered_result": {
          "default": false,
          "title": "Ordered Result",
          "type": "boolean"
        },
        "pg_snapshot_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Pg Snapshot At"
        },
        "query_hash": {
          "title": "Query Hash",
          "type": "string"
        },
        "query_language": {
          "const": "sql",
          "default": "sql",
          "title": "Query Language",
          "type": "string"
        },
        "query_space_schema": {
          "const": "memory_v1",
          "default": "memory_v1",
          "title": "Query Space Schema",
          "type": "string"
        },
        "referenced_functions": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Referenced Functions",
          "type": "array"
        },
        "referenced_views": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Referenced Views",
          "type": "array"
        },
        "request_id": {
          "format": "uuid",
          "title": "Request Id",
          "type": "string"
        },
        "returned_byte_count": {
          "default": 0,
          "minimum": 0,
          "title": "Returned Byte Count",
          "type": "integer"
        },
        "returned_row_count": {
          "default": 0,
          "minimum": 0,
          "title": "Returned Row Count",
          "type": "integer"
        },
        "rows": {
          "default": [],
          "items": {
            "items": {},
            "type": "array"
          },
          "title": "Rows",
          "type": "array"
        },
        "saved_query": {
          "anyOf": [
            {
              "additionalProperties": {
                "type": "string"
              },
              "type": "object"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Saved Query"
        },
        "semantic_invocations": {
          "default": [],
          "items": {
            "$ref": "#/$defs/SemanticInvocation"
          },
          "title": "Semantic Invocations",
          "type": "array"
        },
        "source_grain_tags": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Source Grain Tags",
          "type": "array"
        },
        "surface_manifest_hash": {
          "title": "Surface Manifest Hash",
          "type": "string"
        },
        "termination_reason": {
          "default": "completed",
          "enum": [
            "completed",
            "rejected",
            "failed"
          ],
          "title": "Termination Reason",
          "type": "string"
        },
        "truncated": {
          "default": false,
          "title": "Truncated",
          "type": "boolean"
        },
        "truncation_reason": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Truncation Reason"
        },
        "warnings": {
          "default": [],
          "items": {
            "type": "string"
          },
          "title": "Warnings",
          "type": "array"
        }
      },
      "required": [
        "request_id",
        "deployment_id",
        "surface_manifest_hash",
        "query_hash",
        "limits",
        "execution_started_at",
        "elapsed_ms"
      ],
      "title": "QueryResult",
      "type": "object",
      "x-extra": "forbid"
    },
    "RankedItem": {
      "additionalProperties": false,
      "properties": {
        "item_id": {
          "format": "uuid",
          "title": "Item Id",
          "type": "string"
        },
        "score": {
          "title": "Score",
          "type": "number"
        },
        "signals": {
          "additionalProperties": {
            "type": "number"
          },
          "default": {},
          "title": "Signals",
          "type": "object"
        }
      },
      "required": [
        "item_id",
        "score"
      ],
      "title": "RankedItem",
      "type": "object",
      "x-extra": "forbid"
    },
    "ReadTime": {
      "discriminator": {
        "mapping": {
          "at": "#/$defs/AtReadTime",
          "current": "#/$defs/CurrentReadTime",
          "history": "#/$defs/HistoryReadTime",
          "overlap": "#/$defs/OverlapReadTime"
        },
        "propertyName": "mode"
      },
      "oneOf": [
        {
          "$ref": "#/$defs/CurrentReadTime"
        },
        {
          "$ref": "#/$defs/AtReadTime"
        },
        {
          "$ref": "#/$defs/OverlapReadTime"
        },
        {
          "$ref": "#/$defs/HistoryReadTime"
        }
      ]
    },
    "ReadinessRequirements": {
      "additionalProperties": false,
      "properties": {
        "live_graph": {
          "title": "Live Graph",
          "type": "boolean"
        },
        "p1": {
          "title": "P1",
          "type": "boolean"
        },
        "p3": {
          "title": "P3",
          "type": "boolean"
        },
        "pipeline": {
          "title": "Pipeline",
          "type": "boolean"
        }
      },
      "required": [
        "pipeline",
        "p1",
        "live_graph",
        "p3"
      ],
      "title": "ReadinessRequirements",
      "type": "object",
      "x-extra": "forbid"
    },
    "ReferenceGeneration": {
      "additionalProperties": false,
      "description": "One production of a version's references (D140 \u00a76.1).\n\nRows of a generation are visible only while it is ``active``; a version\nhas at most one active generation per origin. A supplied generation is\n``pending`` until the E0 crossref worker validates and activates it,\n``rejected`` (with ``errors``) when it names an unknown source section,\nand ``superseded`` once a later PUT or generation replaced it.",
      "properties": {
        "activated_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Activated At"
        },
        "created_at": {
          "format": "date-time",
          "title": "Created At",
          "type": "string"
        },
        "crossref_version": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Crossref Version"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "errors": {
          "default": [],
          "items": {
            "$ref": "#/$defs/ReferenceItemError"
          },
          "title": "Errors",
          "type": "array"
        },
        "generation_id": {
          "format": "uuid",
          "title": "Generation Id",
          "type": "string"
        },
        "input_hash": {
          "title": "Input Hash",
          "type": "string"
        },
        "item_count": {
          "anyOf": [
            {
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Item Count"
        },
        "origin": {
          "enum": [
            "supplied",
            "extracted"
          ],
          "title": "Origin",
          "type": "string"
        },
        "representation_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Representation Id"
        },
        "request_seq": {
          "anyOf": [
            {
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Request Seq"
        },
        "status": {
          "enum": [
            "pending",
            "active",
            "rejected",
            "superseded"
          ],
          "title": "Status",
          "type": "string"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        }
      },
      "required": [
        "generation_id",
        "doc_id",
        "version_id",
        "origin",
        "status",
        "input_hash",
        "created_at"
      ],
      "title": "ReferenceGeneration",
      "type": "object",
      "x-extra": "forbid"
    },
    "ReferenceGenerations": {
      "additionalProperties": false,
      "description": "A version's reference generations, newest first.",
      "properties": {
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "generations": {
          "items": {
            "$ref": "#/$defs/ReferenceGeneration"
          },
          "title": "Generations",
          "type": "array"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        }
      },
      "required": [
        "doc_id",
        "version_id",
        "generations"
      ],
      "title": "ReferenceGenerations",
      "type": "object",
      "x-extra": "forbid"
    },
    "ReferenceInput": {
      "additionalProperties": false,
      "description": "One line of a supplied NDJSON reference set (D140 \u00a76.3).\n\n``from_section_key`` is the section of the source version the reference\nis made from (omitted: the whole document). A ``pinned`` reference names\nthe target's ``version_key``. ``amends`` must say whether its date is\nknown: ``change_date_known = true`` with ``change_effective_from``, or\n``false`` without it; other kinds carry neither.",
      "properties": {
        "binding": {
          "default": "floating",
          "enum": [
            "floating",
            "pinned"
          ],
          "title": "Binding",
          "type": "string"
        },
        "change_date_known": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Change Date Known"
        },
        "change_effective_from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string",
              "x-normalize-utc": true
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Change Effective From"
        },
        "context": {
          "anyOf": [
            {
              "maxLength": 2000,
              "minLength": 1,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Context"
        },
        "from_section_key": {
          "anyOf": [
            {
              "maxLength": 200,
              "minLength": 1,
              "pattern": "^[A-Za-z0-9_.:/-]+$",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "From Section Key"
        },
        "kind": {
          "enum": [
            "cites",
            "links_to",
            "attaches",
            "replies_to",
            "refers_to",
            "amends",
            "implements"
          ],
          "title": "Kind",
          "type": "string"
        },
        "source_label": {
          "anyOf": [
            {
              "maxLength": 200,
              "minLength": 1,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Label"
        },
        "target": {
          "$ref": "#/$defs/ReferenceTarget"
        }
      },
      "required": [
        "kind",
        "target"
      ],
      "title": "ReferenceInput",
      "type": "object",
      "x-extra": "forbid",
      "x-field-order": [
        "kind",
        "from_section_key",
        "target",
        "binding",
        "change_effective_from",
        "change_date_known",
        "source_label",
        "context"
      ]
    },
    "ReferenceItemError": {
      "additionalProperties": false,
      "description": "Why one item of a reference set was rejected.",
      "properties": {
        "field": {
          "title": "Field",
          "type": "string"
        },
        "item": {
          "minimum": 1,
          "title": "Item",
          "type": "integer"
        },
        "reason": {
          "title": "Reason",
          "type": "string"
        }
      },
      "required": [
        "item",
        "field",
        "reason"
      ],
      "title": "ReferenceItemError",
      "type": "object",
      "x-extra": "forbid"
    },
    "ReferenceKind": {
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
    "ReferenceTarget": {
      "additionalProperties": false,
      "description": "The document a supplied reference points at, named by its source identity.\n\n``source_kind``/``source_ref`` are the target lineage's identity (the\nvalues it was or will be ingested with), so a reference may name a\ndocument that is not ingested yet. ``version_key`` pins one version\n(with ``binding = pinned``); ``section_key`` names a section, else the\nwhole document.",
      "properties": {
        "section_key": {
          "anyOf": [
            {
              "maxLength": 200,
              "minLength": 1,
              "pattern": "^[A-Za-z0-9_.:/-]+$",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Section Key"
        },
        "source_kind": {
          "maxLength": 128,
          "minLength": 1,
          "title": "Source Kind",
          "type": "string"
        },
        "source_ref": {
          "maxLength": 512,
          "minLength": 1,
          "title": "Source Ref",
          "type": "string"
        },
        "version_key": {
          "anyOf": [
            {
              "maxLength": 512,
              "minLength": 1,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Key"
        }
      },
      "required": [
        "source_kind",
        "source_ref"
      ],
      "title": "ReferenceTarget",
      "type": "object",
      "x-extra": "forbid",
      "x-field-order": [
        "source_kind",
        "source_ref",
        "version_key",
        "section_key"
      ]
    },
    "ReferenceWindow": {
      "additionalProperties": false,
      "description": "A time window: from ``from`` (inclusive; null = unbounded) to ``until``.\n\n``until`` is exclusive unless ``until_inclusive`` (an instant window has\n``from == until`` and ``until_inclusive = true``); null is unbounded.",
      "properties": {
        "from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "From"
        },
        "until": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Until"
        },
        "until_inclusive": {
          "default": false,
          "title": "Until Inclusive",
          "type": "boolean"
        }
      },
      "required": [
        "from"
      ],
      "title": "ReferenceWindow",
      "type": "object",
      "x-extra": "forbid"
    },
    "ReferencesSet": {
      "additionalProperties": false,
      "description": "What one ``PUT \u2026/references`` did.\n\n``outcome``: ``created`` \u2014 a new generation was recorded (``pending``,\nor ``rejected`` when the version's structure already showed an unknown\nsource section); ``unchanged`` \u2014 the body equals the version's current\nintent (a retry); ``pending_cancelled`` \u2014 the body equals the active\nset, so the newer pending generation was cancelled. ``generation`` is\nthe generation the caller's intent now names.",
      "properties": {
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "generation": {
          "$ref": "#/$defs/ReferenceGeneration"
        },
        "outcome": {
          "enum": [
            "created",
            "unchanged",
            "pending_cancelled"
          ],
          "title": "Outcome",
          "type": "string"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        }
      },
      "required": [
        "doc_id",
        "version_id",
        "outcome",
        "generation"
      ],
      "title": "ReferencesSet",
      "type": "object",
      "x-extra": "forbid"
    },
    "ResolvedProject": {
      "description": "The issuer's answer: which deployment serves one project for this key.",
      "properties": {
        "api_url": {
          "minLength": 1,
          "title": "Api Url",
          "type": "string"
        },
        "name": {
          "title": "Name",
          "type": "string"
        },
        "project": {
          "minLength": 1,
          "title": "Project",
          "type": "string"
        }
      },
      "required": [
        "project",
        "name",
        "api_url"
      ],
      "title": "ResolvedProject",
      "type": "object",
      "x-extra": "ignore"
    },
    "ResultColumn": {
      "additionalProperties": false,
      "description": "One projected column: name, SQL type, nullability.",
      "properties": {
        "name": {
          "title": "Name",
          "type": "string"
        },
        "nullable": {
          "title": "Nullable",
          "type": "boolean"
        },
        "type": {
          "title": "Type",
          "type": "string"
        }
      },
      "required": [
        "name",
        "type",
        "nullable"
      ],
      "title": "ResultColumn",
      "type": "object",
      "x-extra": "forbid"
    },
    "ResultLimits": {
      "additionalProperties": false,
      "description": "The caps this request actually ran under.",
      "properties": {
        "analytical_tier": {
          "title": "Analytical Tier",
          "type": "boolean"
        },
        "byte_cap": {
          "title": "Byte Cap",
          "type": "integer"
        },
        "row_cap": {
          "title": "Row Cap",
          "type": "integer"
        },
        "statement_timeout_ms": {
          "title": "Statement Timeout Ms",
          "type": "integer"
        }
      },
      "required": [
        "row_cap",
        "byte_cap",
        "statement_timeout_ms",
        "analytical_tier"
      ],
      "title": "ResultLimits",
      "type": "object",
      "x-extra": "forbid"
    },
    "SavedQuerySummary": {
      "additionalProperties": false,
      "description": "Exact wire contract for one saved-query discovery row.",
      "properties": {
        "assurance": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Assurance"
        },
        "description": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Description"
        },
        "name": {
          "minLength": 1,
          "title": "Name",
          "type": "string"
        },
        "namespace": {
          "minLength": 1,
          "title": "Namespace",
          "type": "string"
        },
        "origin": {
          "minLength": 1,
          "title": "Origin",
          "type": "string"
        },
        "query_hash": {
          "minLength": 1,
          "title": "Query Hash",
          "type": "string"
        },
        "query_id": {
          "format": "uuid",
          "title": "Query Id",
          "type": "string"
        },
        "status": {
          "minLength": 1,
          "title": "Status",
          "type": "string"
        },
        "validated_surface_manifest_hash": {
          "minLength": 1,
          "title": "Validated Surface Manifest Hash",
          "type": "string"
        },
        "version": {
          "minimum": 1,
          "title": "Version",
          "type": "integer"
        }
      },
      "required": [
        "query_id",
        "namespace",
        "name",
        "version",
        "status",
        "description",
        "origin",
        "assurance",
        "query_hash",
        "validated_surface_manifest_hash"
      ],
      "title": "_SavedQuerySummary",
      "type": "object",
      "x-extra": "forbid"
    },
    "ScanRow": {
      "additionalProperties": false,
      "properties": {
        "at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "At",
          "x-utc": true
        },
        "id": {
          "format": "uuid",
          "title": "Id",
          "type": "string"
        },
        "kind": {
          "title": "Kind",
          "type": "string"
        },
        "label": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Label"
        }
      },
      "required": [
        "kind",
        "id",
        "label"
      ],
      "title": "ScanRow",
      "type": "object",
      "x-extra": "forbid"
    },
    "ScopePending": {
      "additionalProperties": false,
      "description": "Documents whose in-force text for the scope is still processing (D140 \u00a73.7).",
      "properties": {
        "complete": {
          "default": true,
          "title": "Complete",
          "type": "boolean"
        },
        "count": {
          "minimum": 0,
          "title": "Count",
          "type": "integer"
        },
        "doc_ids": {
          "items": {
            "format": "uuid",
            "type": "string"
          },
          "maxItems": 50,
          "title": "Doc Ids",
          "type": "array"
        }
      },
      "required": [
        "doc_ids",
        "count"
      ],
      "title": "ScopePending",
      "type": "object",
      "x-extra": "forbid"
    },
    "SearchRequest": {
      "additionalProperties": false,
      "properties": {
        "channel": {
          "default": "semantic",
          "enum": [
            "semantic",
            "bm25"
          ],
          "title": "Channel",
          "type": "string"
        },
        "documents": {
          "anyOf": [
            {
              "$ref": "#/$defs/DocumentSearchFilters"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "k": {
          "default": 10,
          "maximum": 400,
          "minimum": 1,
          "title": "K",
          "type": "integer"
        },
        "query": {
          "maxLength": 4096,
          "minLength": 1,
          "title": "Query",
          "type": "string"
        },
        "time": {
          "anyOf": [
            {
              "discriminator": {
                "mapping": {
                  "at": "#/$defs/AtReadTime",
                  "current": "#/$defs/CurrentReadTime",
                  "history": "#/$defs/HistoryReadTime",
                  "overlap": "#/$defs/OverlapReadTime"
                },
                "propertyName": "mode"
              },
              "oneOf": [
                {
                  "$ref": "#/$defs/CurrentReadTime"
                },
                {
                  "$ref": "#/$defs/AtReadTime"
                },
                {
                  "$ref": "#/$defs/OverlapReadTime"
                },
                {
                  "$ref": "#/$defs/HistoryReadTime"
                }
              ]
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Time"
        }
      },
      "required": [
        "query"
      ],
      "title": "SearchRequest",
      "type": "object",
      "x-extra": "forbid"
    },
    "SectionAmendment": {
      "additionalProperties": false,
      "description": "One live ``amends`` reference that targets the keyed section.",
      "properties": {
        "binding": {
          "enum": [
            "floating",
            "pinned"
          ],
          "title": "Binding",
          "type": "string"
        },
        "change_date_known": {
          "title": "Change Date Known",
          "type": "boolean"
        },
        "change_effective_from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Change Effective From"
        },
        "crossref_id": {
          "format": "uuid",
          "title": "Crossref Id",
          "type": "string"
        },
        "from_doc_id": {
          "format": "uuid",
          "title": "From Doc Id",
          "type": "string"
        },
        "from_section_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "From Section Key"
        },
        "from_version_id": {
          "format": "uuid",
          "title": "From Version Id",
          "type": "string"
        },
        "source_label": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Source Label"
        },
        "to_version_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "To Version Key"
        }
      },
      "required": [
        "crossref_id",
        "from_doc_id",
        "from_version_id",
        "binding",
        "change_date_known"
      ],
      "title": "SectionAmendment",
      "type": "object",
      "x-extra": "forbid"
    },
    "SectionHistoryPage": {
      "additionalProperties": false,
      "description": "A page of ``section_history`` rows.\n\nRows are ordered by effective start for a lineage with declared effective\nperiods (``periodised``) and by ``version_no`` otherwise. ``amendments``\nis filled on the first page only. ``next_cursor`` pins ``evaluated_at``\nand ``believed_at`` for the following pages; null exactly at the end.",
      "properties": {
        "amendments": {
          "default": [],
          "items": {
            "$ref": "#/$defs/SectionAmendment"
          },
          "title": "Amendments",
          "type": "array"
        },
        "believed_at": {
          "format": "date-time",
          "title": "Believed At",
          "type": "string"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "evaluated_at": {
          "format": "date-time",
          "title": "Evaluated At",
          "type": "string"
        },
        "next_cursor": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Next Cursor"
        },
        "periodised": {
          "title": "Periodised",
          "type": "boolean"
        },
        "rows": {
          "items": {
            "$ref": "#/$defs/SectionHistoryRow"
          },
          "title": "Rows",
          "type": "array"
        },
        "section_key": {
          "title": "Section Key",
          "type": "string"
        }
      },
      "required": [
        "doc_id",
        "section_key",
        "periodised",
        "rows",
        "evaluated_at",
        "believed_at"
      ],
      "title": "SectionHistoryPage",
      "type": "object",
      "x-extra": "forbid"
    },
    "SectionHistoryRequest": {
      "additionalProperties": false,
      "description": "One ``section_history`` call (D140 \u00a76.2).",
      "properties": {
        "cursor": {
          "anyOf": [
            {
              "minLength": 1,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Cursor"
        },
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "limit": {
          "default": 50,
          "maximum": 200,
          "minimum": 1,
          "title": "Limit",
          "type": "integer"
        },
        "section_key": {
          "maxLength": 200,
          "minLength": 1,
          "pattern": "^[A-Za-z0-9_.:/-]+$",
          "title": "Section Key",
          "type": "string"
        },
        "time": {
          "default": {
            "mode": "history"
          },
          "discriminator": {
            "mapping": {
              "at": "#/$defs/AtReadTime",
              "current": "#/$defs/CurrentReadTime",
              "history": "#/$defs/HistoryReadTime",
              "overlap": "#/$defs/OverlapReadTime"
            },
            "propertyName": "mode"
          },
          "oneOf": [
            {
              "$ref": "#/$defs/CurrentReadTime"
            },
            {
              "$ref": "#/$defs/AtReadTime"
            },
            {
              "$ref": "#/$defs/OverlapReadTime"
            },
            {
              "$ref": "#/$defs/HistoryReadTime"
            }
          ],
          "title": "Time"
        }
      },
      "required": [
        "doc_id",
        "section_key"
      ],
      "title": "SectionHistoryRequest",
      "type": "object",
      "x-extra": "forbid"
    },
    "SectionHistoryRow": {
      "additionalProperties": false,
      "description": "One selected version of the lineage and what it holds under the key.\n\n``status``: ``present`` (``section`` is set), ``absent`` (the version is\nindexed and lacks the key \u2014 a removed section), ``not_indexed`` (its\nsections predate section keys and are not backfilled yet, so absence\ncannot be told) or ``processing`` (the version is not readable yet).",
      "properties": {
        "effective": {
          "default": [],
          "items": {
            "$ref": "#/$defs/EffectiveInterval"
          },
          "title": "Effective",
          "type": "array"
        },
        "section": {
          "anyOf": [
            {
              "$ref": "#/$defs/SectionHistorySection"
            },
            {
              "type": "null"
            }
          ],
          "default": null
        },
        "status": {
          "enum": [
            "present",
            "absent",
            "not_indexed",
            "processing"
          ],
          "title": "Status",
          "type": "string"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        },
        "version_key": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version Key"
        },
        "version_no": {
          "title": "Version No",
          "type": "integer"
        }
      },
      "required": [
        "version_id",
        "version_no",
        "status"
      ],
      "title": "SectionHistoryRow",
      "type": "object",
      "x-extra": "forbid"
    },
    "SectionHistorySection": {
      "additionalProperties": false,
      "description": "The keyed section as one version holds it.",
      "properties": {
        "changed": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Changed"
        },
        "first_chunk_ids": {
          "default": [],
          "items": {
            "format": "uuid",
            "type": "string"
          },
          "title": "First Chunk Ids",
          "type": "array"
        },
        "node_path": {
          "title": "Node Path",
          "type": "string"
        },
        "own_changed": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Own Changed"
        },
        "own_content_hash": {
          "title": "Own Content Hash",
          "type": "string"
        },
        "section_id": {
          "format": "uuid",
          "title": "Section Id",
          "type": "string"
        },
        "subtree_content_hash": {
          "title": "Subtree Content Hash",
          "type": "string"
        },
        "title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Title"
        }
      },
      "required": [
        "section_id",
        "node_path",
        "own_content_hash",
        "subtree_content_hash"
      ],
      "title": "SectionHistorySection",
      "type": "object",
      "x-extra": "forbid"
    },
    "SemanticInvocation": {
      "additionalProperties": false,
      "description": "One \u00a73.4 nomination invocation's disclosure (populated by Batch C).",
      "properties": {
        "confirmed": {
          "title": "Confirmed",
          "type": "integer"
        },
        "dropped_absent": {
          "default": 0,
          "title": "Dropped Absent",
          "type": "integer"
        },
        "dropped_absent_current": {
          "default": 0,
          "title": "Dropped Absent Current",
          "type": "integer"
        },
        "dropped_absent_projection": {
          "default": 0,
          "title": "Dropped Absent Projection",
          "type": "integer"
        },
        "dropped_ambiguous": {
          "default": 0,
          "title": "Dropped Ambiguous",
          "type": "integer"
        },
        "dropped_body_mismatch": {
          "default": 0,
          "title": "Dropped Body Mismatch",
          "type": "integer"
        },
        "dropped_filtered": {
          "default": 0,
          "title": "Dropped Filtered",
          "type": "integer"
        },
        "dropped_hash_mismatch": {
          "default": 0,
          "title": "Dropped Hash Mismatch",
          "type": "integer"
        },
        "dropped_stale": {
          "title": "Dropped Stale",
          "type": "integer"
        },
        "embedder_generation": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Embedder Generation"
        },
        "fetched": {
          "default": 0,
          "title": "Fetched",
          "type": "integer"
        },
        "function": {
          "title": "Function",
          "type": "string"
        },
        "generation": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Generation"
        },
        "nominated": {
          "title": "Nominated",
          "type": "integer"
        },
        "pg_confirmed_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Pg Confirmed At"
        },
        "policy_generation": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Policy Generation"
        },
        "rejected": {
          "default": 0,
          "title": "Rejected",
          "type": "integer"
        },
        "termination_reason": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Termination Reason"
        }
      },
      "required": [
        "function",
        "nominated",
        "confirmed",
        "dropped_stale"
      ],
      "title": "SemanticInvocation",
      "type": "object",
      "x-extra": "forbid"
    },
    "SourceRecord": {
      "additionalProperties": false,
      "properties": {
        "doc_id": {
          "format": "uuid",
          "title": "Doc Id",
          "type": "string"
        },
        "first_mentioned_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "First Mentioned At",
          "x-utc": true
        },
        "last_mentioned_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Last Mentioned At",
          "x-utc": true
        },
        "markdown_uri": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Markdown Uri"
        },
        "mention_count": {
          "anyOf": [
            {
              "minimum": 0,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Mention Count"
        },
        "source_kind": {
          "title": "Source Kind",
          "type": "string"
        },
        "title": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Title"
        }
      },
      "required": [
        "doc_id",
        "title",
        "source_kind",
        "markdown_uri"
      ],
      "title": "SourceRecord",
      "type": "object",
      "x-extra": "forbid"
    },
    "StoredCredentials": {
      "additionalProperties": false,
      "description": "``credentials.json`` version 2: one key.\n\n- An **issuer key** (``remember login``): ``issuer`` and ``key`` are set,\n  ``api_url`` is not \u2014 the engine is resolved from the key.\n- A **self-hosted entry** (``remember setup --self-hosted``): ``api_url``\n  is set, ``issuer`` is not, and ``key`` is the engine's shared secret (or\n  absent for an engine without authentication).\n\n``extra=\"forbid\"``: this program writes the file, so an unknown field is\ncorruption, and \"run ``remember login``\" is a recoverable answer.",
      "properties": {
        "api_url": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Api Url"
        },
        "default_project": {
          "anyOf": [
            {
              "maxLength": 200,
              "minLength": 1,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Default Project"
        },
        "expires_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Expires At"
        },
        "issuer": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Issuer"
        },
        "key": {
          "anyOf": [
            {
              "format": "password",
              "type": "string",
              "writeOnly": true
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Key"
        },
        "key_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Key Id"
        },
        "version": {
          "const": 2,
          "title": "Version",
          "type": "integer"
        }
      },
      "required": [
        "version"
      ],
      "title": "StoredCredentials",
      "type": "object",
      "x-extra": "forbid"
    },
    "Tag": {
      "additionalProperties": false,
      "description": "One registered tag: a name callers and agents use, and what it means.",
      "properties": {
        "created_at": {
          "format": "date-time",
          "title": "Created At",
          "type": "string"
        },
        "description": {
          "title": "Description",
          "type": "string"
        },
        "name": {
          "title": "Name",
          "type": "string"
        },
        "tag_id": {
          "format": "uuid",
          "title": "Tag Id",
          "type": "string"
        },
        "updated_at": {
          "format": "date-time",
          "title": "Updated At",
          "type": "string"
        }
      },
      "required": [
        "tag_id",
        "name",
        "description",
        "created_at",
        "updated_at"
      ],
      "title": "Tag",
      "type": "object",
      "x-extra": "forbid"
    },
    "TagCreate": {
      "additionalProperties": false,
      "description": "Register one tag. A name already registered, in any case, is refused.",
      "properties": {
        "description": {
          "maxLength": 2000,
          "title": "Description",
          "type": "string"
        },
        "name": {
          "title": "Name",
          "type": "string"
        }
      },
      "required": [
        "name",
        "description"
      ],
      "title": "TagCreate",
      "type": "object",
      "x-extra": "forbid"
    },
    "TagList": {
      "additionalProperties": false,
      "description": "The deployment's registered tags, by name (``list_tags``).",
      "properties": {
        "tags": {
          "items": {
            "$ref": "#/$defs/Tag"
          },
          "title": "Tags",
          "type": "array"
        }
      },
      "required": [
        "tags"
      ],
      "title": "TagList",
      "type": "object",
      "x-extra": "forbid"
    },
    "TagUpdate": {
      "additionalProperties": false,
      "description": "Rename or re-describe one tag; its assignments are unaffected.",
      "properties": {
        "description": {
          "anyOf": [
            {
              "maxLength": 2000,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Description"
        },
        "name": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Name"
        }
      },
      "title": "TagUpdate",
      "type": "object",
      "x-extra": "forbid"
    },
    "TemporalMatch": {
      "description": "Whether a fact definitely or possibly overlapped the query window.",
      "enum": [
        "confirmed",
        "possible"
      ],
      "title": "TemporalMatch",
      "type": "string"
    },
    "TokenResponse": {
      "description": "The token response (RFC 6749 \u00a75.1) plus the issuer's non-secret extras.",
      "properties": {
        "access_token": {
          "format": "password",
          "title": "Access Token",
          "type": "string",
          "writeOnly": true
        },
        "default_project": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Default Project"
        },
        "expires_in": {
          "anyOf": [
            {
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Expires In"
        },
        "key_id": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Key Id"
        },
        "token_type": {
          "title": "Token Type",
          "type": "string"
        }
      },
      "required": [
        "access_token",
        "token_type"
      ],
      "title": "_TokenResponse",
      "type": "object",
      "x-extra": "ignore"
    },
    "ToolDescriptor": {
      "additionalProperties": false,
      "properties": {
        "answer_intent": {
          "title": "Answer Intent",
          "type": "string"
        },
        "description": {
          "title": "Description",
          "type": "string"
        },
        "implementation_plan_hash": {
          "anyOf": [
            {
              "maxLength": 64,
              "minLength": 64,
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Implementation Plan Hash"
        },
        "input_schema": {
          "additionalProperties": true,
          "title": "Input Schema",
          "type": "object"
        },
        "mutates": {
          "anyOf": [
            {
              "type": "boolean"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Mutates"
        },
        "name": {
          "title": "Name",
          "type": "string"
        },
        "output_grain": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Output Grain"
        },
        "result_contract": {
          "minLength": 1,
          "title": "Result Contract",
          "type": "string"
        },
        "result_schema": {
          "additionalProperties": true,
          "title": "Result Schema",
          "type": "object"
        },
        "version": {
          "anyOf": [
            {
              "minimum": 1,
              "type": "integer"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Version"
        }
      },
      "required": [
        "name",
        "description",
        "input_schema",
        "result_schema",
        "result_contract",
        "output_grain",
        "answer_intent"
      ],
      "title": "ToolDescriptor",
      "type": "object",
      "x-extra": "forbid"
    },
    "TranscriptEntry": {
      "additionalProperties": false,
      "properties": {
        "confidence": {
          "anyOf": [
            {
              "type": "number"
            },
            {
              "type": "null"
            }
          ],
          "title": "Confidence"
        },
        "decided_at": {
          "format": "date-time",
          "title": "Decided At",
          "type": "string",
          "x-utc": true
        },
        "decided_by": {
          "title": "Decided By",
          "type": "string"
        },
        "features": {
          "anyOf": [
            {
              "additionalProperties": true,
              "type": "object"
            },
            {
              "type": "null"
            }
          ],
          "title": "Features"
        },
        "method": {
          "title": "Method",
          "type": "string"
        },
        "outcome": {
          "title": "Outcome",
          "type": "string"
        },
        "related_id": {
          "anyOf": [
            {
              "format": "uuid",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Related Id"
        },
        "subject_kind": {
          "title": "Subject Kind",
          "type": "string"
        }
      },
      "required": [
        "subject_kind",
        "outcome",
        "method",
        "confidence",
        "related_id",
        "decided_by",
        "decided_at",
        "features"
      ],
      "title": "TranscriptEntry",
      "type": "object",
      "x-extra": "forbid"
    },
    "Truncation": {
      "additionalProperties": false,
      "description": "Disclosure that a ranked or safety cap applied (D154).",
      "properties": {
        "estimated_total": {
          "minimum": 0,
          "title": "Estimated Total",
          "type": "integer"
        },
        "reason": {
          "anyOf": [
            {
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Reason"
        },
        "returned": {
          "minimum": 0,
          "title": "Returned",
          "type": "integer"
        },
        "total_is_exact": {
          "default": true,
          "title": "Total Is Exact",
          "type": "boolean"
        },
        "truncated": {
          "title": "Truncated",
          "type": "boolean"
        }
      },
      "required": [
        "truncated",
        "returned",
        "estimated_total"
      ],
      "title": "Truncation",
      "type": "object",
      "x-extra": "forbid"
    },
    "Validity": {
      "additionalProperties": false,
      "properties": {
        "ingested_at": {
          "format": "date-time",
          "title": "Ingested At",
          "type": "string",
          "x-utc": true
        },
        "invalidated_at": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Invalidated At",
          "x-utc": true
        },
        "valid_from": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Valid From",
          "x-utc": true
        },
        "valid_precision": {
          "$ref": "#/$defs/ClaimValidPrecision",
          "default": "unknown"
        },
        "valid_until": {
          "anyOf": [
            {
              "format": "date-time",
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "title": "Valid Until",
          "x-utc": true
        }
      },
      "required": [
        "valid_from",
        "valid_until",
        "ingested_at",
        "invalidated_at"
      ],
      "title": "Validity",
      "type": "object",
      "x-extra": "forbid"
    },
    "VersionPipelineReadiness": {
      "additionalProperties": false,
      "properties": {
        "pending_processing_quote": {
          "anyOf": [
            {
              "$ref": "#/$defs/PendingProcessingQuote"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "x-exclude-if-none": true
        },
        "processing": {
          "anyOf": [
            {
              "enum": [
                "files_only",
                "sources",
                "full"
              ],
              "type": "string"
            },
            {
              "type": "null"
            }
          ],
          "default": null,
          "title": "Processing",
          "x-exclude-if-none": true
        },
        "ready": {
          "title": "Ready",
          "type": "boolean"
        },
        "stages": {
          "items": {
            "$ref": "#/$defs/PipelineStageReadiness"
          },
          "title": "Stages",
          "type": "array"
        },
        "version_id": {
          "format": "uuid",
          "title": "Version Id",
          "type": "string"
        }
      },
      "required": [
        "version_id",
        "ready",
        "stages"
      ],
      "title": "VersionPipelineReadiness",
      "type": "object",
      "x-extra": "forbid"
    }
  },
  "$schema": "https://json-schema.org/draft/2020-12/schema"
};
