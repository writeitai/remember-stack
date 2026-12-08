"""Synthetic evidence for the four D174 container-scope strata."""

from dataclasses import dataclass

from rememberstack.core.source_provenance import Provenance


@dataclass(frozen=True)
class ProvenanceCase:
    """Two records for recognition and pair convergence to compare."""

    stratum: str
    expected: str
    name: str
    claim_a: str
    claim_b: str
    source_a: Provenance
    source_b: Provenance


def _source(repo: str, file: str, kind: str, source_kind: str = "git") -> Provenance:
    return {
        "source_kind": source_kind,
        "location": f"{repo}:{file}",
        "tags": [f"kind:{kind}", f"project:{repo}"],
    }


CASES = (
    ProvenanceCase(
        "same_container_different_file",
        "same",
        "Atlas API",
        "The Atlas API exposes the warehouse inventory on port 7410.",
        "Restart the Atlas API on port 7410 if inventory reads stall.",
        _source("warehouse", "design/api.md", "design"),
        _source("warehouse", "ops/runbook.pdf", "runbook", "upload"),
    ),
    ProvenanceCase(
        "cross_container_same_name",
        "different",
        "D12",
        "D12 sets the worker timeout to 30 seconds.",
        "D12 establishes a 60-second timeout for the worker.",
        _source("warehouse", "design/decisions.md", "decision"),
        _source("billing", "design/decisions.md", "decision"),
    ),
    ProvenanceCase(
        "cross_container_shared_referent",
        "same",
        "Iris Novak",
        "Iris Novak at Norvale Labs maintains the upstream Meridian parser.",
        "Report Meridian parser bugs to its Norvale Labs maintainer Iris Novak.",
        _source("warehouse", "dependencies.md", "design"),
        _source("billing", "ops/support.md", "runbook"),
    ),
    ProvenanceCase(
        "same_container_same_name",
        "different",
        "Mercury",
        "Mercury is a retired warehouse scanner with serial number MX-114.",
        "Mercury is the refrigerated depot's scanner with serial number MX-372.",
        _source("warehouse", "inventory/scanners.md", "inventory"),
        _source("warehouse", "inventory/scanners.md", "inventory"),
    ),
)
