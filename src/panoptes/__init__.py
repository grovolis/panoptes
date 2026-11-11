# Looked up on first use: importlib.metadata costs more than everything else the health check
# imports together, and under emulation that alone came near the health check's timeout.
def __getattr__(name: str) -> str:
    if name == "__version__":
        from importlib.metadata import version

        return version("panoptes")
    raise AttributeError(f"module 'panoptes' has no attribute {name!r}")
