"""Identity merge errors (D21, D166).

Every merge is a reversible redirect; these errors report a merge or unmerge
that cannot be applied to the current registry.
"""

from uuid import UUID


class UnmergeError(Exception):
    """The merge event cannot be reversed (unknown, a reversal, or stale)."""


class MergeApplicationError(Exception):
    """A proposed merge is stale or cannot resolve to a safe live redirect."""


class PairDecisionError(Exception):
    """An explicit pair decision was refused; nothing was written (D166 §8.4).

    ``code`` names the refusal. ``already_merged`` (a ``keep_apart`` of two
    ids in one closure) carries ``merge_ids``: the unreversed forward merge
    events on the redirect-tree path between the two ids, one of which the
    caller unmerges to separate them.
    """

    def __init__(
        self, message: str, *, code: str, merge_ids: tuple[UUID, ...] = ()
    ) -> None:
        """Keep the refusal code and the merge events it names."""
        super().__init__(message)
        self.code = code
        self.merge_ids = merge_ids
