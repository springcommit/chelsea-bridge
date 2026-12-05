__all__ = ["PlayerPage"]


def __getattr__(name: str):
    if name == "PlayerPage":
        from .page import PlayerPage
        return PlayerPage
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
