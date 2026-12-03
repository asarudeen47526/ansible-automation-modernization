"""Scan: list files per branch without checkout, de-duplicate by blob id, classify by content."""

from .classify import classify, is_candidate
from .scanner import decode, scan_source
from .sources import DirSource, GitSource, Source, SourceFile, blob_id

__all__ = [
    "DirSource",
    "GitSource",
    "Source",
    "SourceFile",
    "blob_id",
    "classify",
    "decode",
    "is_candidate",
    "scan_source",
]
