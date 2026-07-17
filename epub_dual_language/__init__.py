"""EPUB dual-language translation tools."""

from importlib.metadata import PackageNotFoundError, version as installed_version

from .version import __version__ as source_version

__all__ = ["__version__"]

try:
    __version__ = installed_version("epub-dual-language")
except PackageNotFoundError:
    __version__ = source_version
