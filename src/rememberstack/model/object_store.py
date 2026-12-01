"""Provider-neutral identities for stored raw, artifact and corpus objects."""

from typing import Annotated
from typing import ClassVar
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import RootModel


class ObjectKey(RootModel[Annotated[str, Field(min_length=1)]]):
    """Non-empty key in the configured object store."""

    model_config = ConfigDict(frozen=True)


class ObjectPurgeEvidence(BaseModel):
    """Whether S3 unfinished uploads were checked or left to provider cleanup.

    ``provider_managed`` records unsupported listing, not verified absence of
    unfinished uploads. Published objects are still deleted and verified.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    multipart_uploads: Literal["checked", "provider_managed"]


class ObjectAlreadyExistsError(Exception):
    """A write to an occupied key — objects are immutable, never replaced."""


class ObjectKeyEscapesRootError(Exception):
    """An object key that would resolve outside the store root — refused."""


class ObjectStoreUnavailableError(Exception):
    """A transient S3-compatible object-store failure (D165).

    Direct subclass of ``Exception`` with a fixed, content-free message
    (D158 Rule 4) and closed-allowlist diagnostic attributes. The adapter
    chains the provider or transport exception for local debugging. The
    in-process archive capability suppresses that chain at its boundary.
    """

    code: ClassVar[str] = "object_store_unavailable"

    def __init__(
        self,
        *,
        operation: str,
        cause_type: str,
        provider_code: str | None = None,
        provider_status_code: int | None = None,
    ) -> None:
        super().__init__("object store temporarily unavailable")
        self.operation = operation
        self.cause_type = cause_type
        self.provider_code = provider_code
        self.provider_status_code = provider_status_code


def object_store_outage_metadata(error: BaseException) -> dict[str, str | int]:
    """Find safe outage fields even when a secondary error interrupted cleanup."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        cause = pending.pop()
        if id(cause) in seen:
            continue
        seen.add(id(cause))
        if isinstance(cause, ObjectStoreUnavailableError):
            fields: dict[str, str | int] = {
                "object_store_error_code": cause.code,
                "cause_type": cause.cause_type,
                "operation": cause.operation,
            }
            if cause.provider_code is not None:
                fields["provider_code"] = cause.provider_code
            if cause.provider_status_code is not None:
                fields["provider_status_code"] = cause.provider_status_code
            return fields
        if cause.__context__ is not None:
            pending.append(cause.__context__)
        if cause.__cause__ is not None:
            pending.append(cause.__cause__)
    return {}
