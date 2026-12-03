"""YAML input/output: round-trip documents, Ansible-style data loading and exact edits."""

from .data import DataLoadError, Tagged, load_data
from .document import Document, YamlLoadError
from .edit import (
    DataMutator,
    DeleteKey,
    EditError,
    InsertKey,
    Mutator,
    Op,
    PatchingMutator,
    RenameKey,
    RenameKeyAndSet,
    SetBlock,
    SetItem,
    SetScalar,
    plain_safe,
    render_block,
    render_scalar,
)

__all__ = [
    "DataLoadError",
    "DataMutator",
    "DeleteKey",
    "Document",
    "EditError",
    "InsertKey",
    "Mutator",
    "Op",
    "PatchingMutator",
    "RenameKey",
    "RenameKeyAndSet",
    "SetBlock",
    "SetItem",
    "SetScalar",
    "Tagged",
    "YamlLoadError",
    "load_data",
    "plain_safe",
    "render_block",
    "render_scalar",
]
