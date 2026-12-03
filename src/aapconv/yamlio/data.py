"""Load YAML as plain data the way Ansible does (YAML 1.1 via PyYAML).

The verifier compares files *as data*, so it must see what ansible-core sees: ``yes`` is a
boolean, ``0644`` is an octal integer, later duplicate keys win. Ansible-specific tags
(``!vault``, ``!unsafe``) are kept as ``Tagged`` values so they compare by content.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import yaml

_Base: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


@dataclass
class Tagged:
    tag: str
    value: Any


class AnsibleDataLoader(_Base):  # type: ignore[misc]
    pass


def _tagged(loader: Any, suffix: str, node: Any) -> Tagged:
    tag = "!" + suffix
    if isinstance(node, yaml.ScalarNode):
        return Tagged(tag, loader.construct_scalar(node))
    if isinstance(node, yaml.SequenceNode):
        return Tagged(tag, loader.construct_sequence(node, deep=True))
    return Tagged(tag, loader.construct_mapping(node, deep=True))


AnsibleDataLoader.add_multi_constructor("!", _tagged)


class DataLoadError(Exception):
    pass


def load_data(text: str) -> Any:
    try:
        return yaml.load(text, Loader=AnsibleDataLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as exc:
        raise DataLoadError(str(exc).splitlines()[0] if str(exc) else "YAML error") from exc
