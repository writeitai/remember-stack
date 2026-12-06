"""D165 discard items: the ledger target outlives a forget without the extension."""

from uuid import UUID

from rememberstack.spine.discards import discard_target_id

_DEPLOYMENT = UUID("d1650000-0000-0000-0000-000000000001")
_OWNER = "6a3f0c2e-0000-4000-8000-000000000001"
_HASH = "ab" * 32


def test_the_target_never_depends_on_the_file_extension() -> None:
    def target(key: str) -> UUID:
        return discard_target_id(deployment_id=_DEPLOYMENT, key=key)

    base = f"{_OWNER}/{_HASH}"
    assert target(f"{base}/original.secret") == target(f"{base}/original.md")
    assert target(f"{base}/original") == target(f"{base}/original.md")
    fresh = f"{base}/{'0f' * 16}"
    assert target(f"{fresh}/original.secret") == target(f"{fresh}/original")
    assert target(f"{fresh}/original.md") != target(f"{base}/original.md")
    assert target("uploads/abcdefabcdefabcdef") != target("uploads/abcdefabcdefabcdee")
    # An upload ID that merely starts with "original" is still its own target.
    assert target("uploads/original00000001") != target("uploads/original00000002")
    assert target(f"{base}/originals.md") != target(f"{base}/original.md")
    assert discard_target_id(
        deployment_id=UUID(int=1), key=f"{base}/original.md"
    ) != target(f"{base}/original.md")
