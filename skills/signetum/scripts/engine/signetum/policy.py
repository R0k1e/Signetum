"""Delivery facts have one repository-owned manifest authority."""

from pathlib import Path

from signetum.git import GitError, git_output
from signetum.manifest import (
    DELIVERY_LEVELS,
    DeliveryBindings,
    ManifestError,
    load_bindings,
    parse_bindings,
)


def delivery_policy(repository: Path) -> DeliveryBindings:
    delivery = load_bindings(repository / "signetum.toml").delivery
    if delivery is None:
        raise ManifestError("declare delivery.branch in signetum.toml")
    git_output(repository, "check-ref-format", "--branch", delivery.branch)
    return delivery


def _declared_level(repository: Path, commit: str, branch: str) -> str:
    """The level ``commit``'s committed configuration declares for ``branch``.

    A commit without a readable declaration requires final.
    """

    try:
        text = git_output(repository, "show", f"{commit}:signetum.toml", strip=False)
        delivery = parse_bindings(text).delivery
    except (GitError, ManifestError):
        return "final"
    return "final" if delivery is None else delivery.required_level(branch)


def required_delivery_level(repository: Path, base: str, tip: str, branch: str) -> str:
    """The stricter of the levels the delivered base and the delivered tip declare.

    A lowering in the delivered source takes effect only once it has itself been
    delivered under the earlier policy, so no delivery lowers its own requirement.
    """

    levels = (_declared_level(repository, base, branch), _declared_level(repository, tip, branch))
    return max(levels, key=DELIVERY_LEVELS.index)
