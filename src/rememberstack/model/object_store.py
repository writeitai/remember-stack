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
    (D158 Rule 4) and closed-allowlist diagnostic attributes. Always raised
    with ``from error`` so ``__cause__`` preserves the underlying provider
    or transport exception for local/operator inspection.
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
