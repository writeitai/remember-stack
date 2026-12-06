"""Identity merge errors (D21, D166).

Every merge is a reversible redirect; these errors report a merge or unmerge
that cannot be applied to the current registry.
"""


class UnmergeError(Exception):
    """The merge event cannot be reversed (already reversed, or unknown)."""


class MergeApplicationError(Exception):
    """A proposed merge is stale or cannot resolve to a safe live redirect."""
