"""Pure evidence gates for paired Python–Rust benchmark results."""

from itertools import pairwise


def paired_evidence_complete(pairs, *, conditions_match, warmups_verified):
    """Require usable trials and alternating start sides for at least five pairs."""
    pairs = tuple(pairs)
    return (
        conditions_match is True
        and warmups_verified is True
        and len(pairs) >= 5
        and all(
            type(rust_first) is bool and rust_usable is True and python_usable is True
            for rust_first, rust_usable, python_usable in pairs
        )
        and all(previous[0] != following[0] for previous, following in pairwise(pairs))
    )


def metric_verdict(rust, python, *, eligible, profile_verified, lower_is_better):
    """Compare the empirical ranges of eligible, equally sized metric samples."""
    rust, python = tuple(rust), tuple(python)
    if (
        eligible is not True
        or len(rust) != len(python)
        or len(rust) < 5
        or any(type(value) is not int or value < 0 for value in (*rust, *python))
    ):
        return "inconclusive"
    rust_below = max(rust) < min(python)
    python_below = max(python) < min(rust)
    if not (rust_below or python_below):
        return "ranges-overlap"
    if profile_verified is True and type(lower_is_better) is bool:
        return "rust-better" if rust_below == lower_is_better else "python-better"
    return "inconclusive"


def property_evidence_complete(expected, rows):
    """Require one ordered evidence row for each distinct expected property."""
    expected, rows = tuple(expected), tuple(rows)
    return (
        bool(expected)
        and all(type(identifier) is str for identifier in expected)
        and len(set(expected)) == len(expected) == len(rows)
        and all(
            observed == identifier and rust_has_evidence is True and python_has_evidence is True
            for identifier, (observed, rust_has_evidence, python_has_evidence)
            in zip(expected, rows, strict=True)
        )
    )


def case_evidence_complete(eligible, safety_complete, verdicts):
    """Require paired and safety evidence plus a result for each reported metric."""
    verdicts = tuple(verdicts)
    return (
        eligible is True and safety_complete is True and bool(verdicts)
        and all(verdict in ("ranges-overlap", "rust-better", "python-better") for verdict in verdicts)
    )
