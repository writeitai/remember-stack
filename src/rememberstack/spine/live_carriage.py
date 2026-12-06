"""The live-carriage predicate: is a claim still carried by live testimony (D159)?

Kept in its own module so the lifecycle, the resolver and the document
binding projection share one definition without importing each other.
"""

from typing import Final


def live_carriage_sql(*, claim: str, archived_carries: bool = False) -> str:
    """SQL predicate: claim ``claim`` is carried by a live version of a live lineage.

    A lineage is live while it is neither archived nor hidden by forget, and a
    version while it is not removed. ``archived_carries`` also counts a
    version of an archived lineage (retained, not removed).
    """
    archived = "" if archived_carries else " AND ld.archived_at IS NULL"
    return f"""
    EXISTS (
        SELECT 1
        FROM chunks lc
        JOIN document_versions lv
          ON lv.version_id = lc.version_id AND lv.deleted_at IS NULL
        JOIN documents ld
          ON ld.doc_id = lv.doc_id
         AND ld.deleted_at IS NULL{archived}
        WHERE lc.chunk_id = {claim}.chunk_id
           OR lc.chunk_id IN (SELECT lcc.chunk_id FROM chunk_claims lcc
                              WHERE lcc.claim_id = {claim}.claim_id)
    )
"""


LIVE_CARRIAGE_SQL: Final = live_carriage_sql(claim="cl")
"""SQL predicate: claim ``cl`` is carried by a live version of a live lineage."""

RETAINED_CARRIAGE_SQL: Final = live_carriage_sql(claim="cl", archived_carries=True)
"""SQL predicate: claim ``cl`` is carried by a version no removal tombstoned."""
