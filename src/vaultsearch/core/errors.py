"""Errors the front ends show to the user. Kept apart from the store, which is slow to import."""


class IndexReplacedError(RuntimeError):
    """Another process rebuilt the index with another version of vaultsearch or another model."""

    def __init__(self) -> None:
        super().__init__(
            "The index was rebuilt by another version of vaultsearch or with another model. "
            "Restart this one to keep using it."
        )
