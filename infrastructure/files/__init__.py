"""Input file adapters."""

from infrastructure.files.normalizer import normalize
from infrastructure.files.registry import reader_for, supported_suffixes

__all__ = ["normalize", "reader_for", "supported_suffixes"]
