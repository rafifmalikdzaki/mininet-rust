"""Acceptance predicate for the pinned IPLab procedure matrix."""


def guide_complete(expected, observed, *, strict_passed, teardown_verified):
    """Require one verified record per expected action in guide order."""
    return (strict_passed is True and teardown_verified is True
            and bool(expected) and len(set(expected)) == len(expected)
            and observed == [(identifier, "VERIFIED") for identifier in expected])


def replay_events_complete(expected_steps, successful_indices, *, correct_start, successful_finish):
    """Require a successful attempt for each step, in order, and both lifecycle events."""
    return (correct_start is True and successful_finish is True
            and all(type(index) is int for index in successful_indices)
            and successful_indices == list(range(expected_steps)))
