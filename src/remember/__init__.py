"""remember: open memory infrastructure for AI agents.

The single canonical Python package for Remember, providing the lightweight client
SDK, the platform CLI, and the Model Context Protocol (MCP) server.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version

from remember.client import AccountApi
from remember.client import Client
from remember.client import Client as RememberClient
from remember.client import MemoryClient
from remember.connection import resolve_connection
from remember.errors import AccountApiUnavailable
from remember.errors import AgentPermissionDisabled
from remember.errors import ConnectorNotFoundError
from remember.errors import IdentityRefused
from remember.errors import LayerUnavailable
from remember.errors import MemoryApiError
from remember.errors import PipelineDeadLettered
from remember.errors import ProjectResolutionError
from remember.errors import RateLimited
from remember.errors import StoredKeyRefused
from remember.errors import UnknownTag
from remember.large_upload import MAX_SINGLE_REQUEST_BYTES
from remember.models import CapabilityReadiness
from remember.models import ClaimOccurrence
from remember.models import ClaimValidPrecision
from remember.models import ConnectorCreate
from remember.models import ConnectorDescriptor
from remember.models import ContextBundleV2
from remember.models import DeclaredEffectivePeriod
from remember.models import DeploymentBuildInfo
from remember.models import DocumentArchive
from remember.models import DocumentPage
from remember.models import DocumentReference
from remember.models import DocumentReferenceSource
from remember.models import DocumentReferencesPage
from remember.models import DocumentReferencesRequest
from remember.models import DocumentReferencesTooBroad
from remember.models import DocumentReferenceTarget
from remember.models import DocumentSearchFilters
from remember.models import DocumentSearchPage
from remember.models import DocumentSearchRequest
from remember.models import DocumentSearchResult
from remember.models import DocumentSummary
from remember.models import DocumentTagFilter
from remember.models import DocumentTags
from remember.models import DocumentUnarchive
from remember.models import DocumentVersionSummary
from remember.models import EffectiveInterval
from remember.models import EffectivePeriodInput
from remember.models import EffectivePeriodsSet
from remember.models import EffectiveTimeCleared
from remember.models import Envelope
from remember.models import Forget
from remember.models import ForgetList
from remember.models import IdentityMerge
from remember.models import IdentityMergeGuard
from remember.models import IdentityMergePage
from remember.models import IdentityMergeReversal
from remember.models import IdentityPairDecision
from remember.models import IdentityUnmerge
from remember.models import IngestedVersion
from remember.models import IngestProcessingLevels
from remember.models import MatchingEdition
from remember.models import NamedReferenceTarget
from remember.models import NegativeKind
from remember.models import PipelineReadinessReport
from remember.models import PipelineStageReadiness
from remember.models import ProcessingLayer
from remember.models import ProcessingLayerStates
from remember.models import ProcessingLevel
from remember.models import ProjectCreateResult
from remember.models import ProjectProvisionResult
from remember.models import QueryResultDict
from remember.models import ReadinessRequirements
from remember.models import ReadTime
from remember.models import ReferenceGeneration
from remember.models import ReferenceGenerations
from remember.models import ReferenceInput
from remember.models import ReferenceItemError
from remember.models import ReferencesSet
from remember.models import ReferenceTarget
from remember.models import ReferenceWindow
from remember.models import ScopePending
from remember.models import SectionAmendment
from remember.models import SectionHistoryPage
from remember.models import SectionHistoryRequest
from remember.models import SectionHistoryRow
from remember.models import SectionHistorySection
from remember.models import Tag
from remember.models import TagList
from remember.models import TemporalMatch
from remember.models import ToolDescriptor
from remember.models import VersionPipelineReadiness

try:
    __version__ = version("remember")
except PackageNotFoundError:
    try:
        __version__ = version("rememberstack")
    except PackageNotFoundError:
        __version__ = "0.0.0+uninstalled"

__all__ = (
    "AccountApi",
    "AccountApiUnavailable",
    "AgentPermissionDisabled",
    "CapabilityReadiness",
    "ClaimValidPrecision",
    "Client",
    "ConnectorCreate",
    "ConnectorDescriptor",
    "ConnectorNotFoundError",
    "ContextBundleV2",
    "DeclaredEffectivePeriod",
    "DeploymentBuildInfo",
    "DocumentArchive",
    "DocumentUnarchive",
    "DocumentPage",
    "DocumentSearchFilters",
    "DocumentTagFilter",
    "DocumentSearchPage",
    "DocumentSearchRequest",
    "DocumentSearchResult",
    "MatchingEdition",
    "ScopePending",
    "ClaimOccurrence",
    "ReadTime",
    "DocumentReference",
    "DocumentReferenceSource",
    "DocumentReferenceTarget",
    "DocumentReferencesPage",
    "DocumentReferencesRequest",
    "DocumentReferencesTooBroad",
    "NamedReferenceTarget",
    "ReferenceGeneration",
    "ReferenceGenerations",
    "ReferenceInput",
    "ReferenceItemError",
    "ReferencesSet",
    "ReferenceTarget",
    "ReferenceWindow",
    "SectionHistoryPage",
    "SectionHistoryRequest",
    "SectionHistoryRow",
    "SectionHistorySection",
    "SectionAmendment",
    "EffectiveInterval",
    "DocumentSummary",
    "DocumentTags",
    "DocumentVersionSummary",
    "EffectivePeriodInput",
    "EffectivePeriodsSet",
    "EffectiveTimeCleared",
    "Envelope",
    "Forget",
    "ForgetList",
    "IdentityMerge",
    "IdentityMergeGuard",
    "IdentityMergePage",
    "IdentityMergeReversal",
    "IdentityPairDecision",
    "IdentityRefused",
    "IdentityUnmerge",
    "IngestedVersion",
    "IngestProcessingLevels",
    "LayerUnavailable",
    "MAX_SINGLE_REQUEST_BYTES",
    "MemoryApiError",
    "MemoryClient",
    "NegativeKind",
    "PipelineDeadLettered",
    "PipelineReadinessReport",
    "PipelineStageReadiness",
    "ProcessingLayer",
    "ProcessingLayerStates",
    "ProcessingLevel",
    "ProjectCreateResult",
    "ProjectProvisionResult",
    "ProjectResolutionError",
    "QueryResultDict",
    "RateLimited",
    "ReadinessRequirements",
    "RememberClient",
    "StoredKeyRefused",
    "Tag",
    "TagList",
    "TemporalMatch",
    "ToolDescriptor",
    "UnknownTag",
    "VersionPipelineReadiness",
    "__version__",
    "resolve_connection",
)
