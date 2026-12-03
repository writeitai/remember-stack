"""Identity merge errors (D21, D166).

Every merge is a reversible redirect; these errors report a merge or unmerge
that cannot be applied to the current registry.
"""


class UnmergeError(Exception):
    """The merge event cannot be reversed (unknown, a reversal, or stale)."""


class MergeApplicationError(Exception):
    """A proposed merge is stale or cannot resolve to a safe live redirect."""


class PairDecisionError(Exception):
    """An explicit pair decision was refused; nothing was written (D166 §8.4)."""
