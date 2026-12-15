"""Budget owner of each department (REQ-013, RPT-02), from ``config/owners.yaml``.

Every department declared in ``config/allocation_rules.yaml``, the
unallocated label and every shared pool must have exactly one owner, so every
finding in a notification can name who should act on it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from ..config import ALLOCATION_RULES_FILE, OWNERS_FILE
from ..transform.allocate import load_rules

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SLACK = re.compile(r"^(@[\w.\-]+|<@[A-Z0-9]+>)$")


class OwnerError(ValueError):
    """``config/owners.yaml`` is missing an owner, names an unknown department or has a bad field."""


@dataclass(frozen=True)
class Owner:
    name: str
    slack: str
    email: str

    def label(self) -> str:
        return f"{self.name} ({self.slack}, {self.email})"


@dataclass(frozen=True)
class Owners:
    version: str
    by_department: dict[str, Owner]

    def of(self, department: str) -> Owner:
        try:
            return self.by_department[department]
        except KeyError:
            raise OwnerError(f"no owner for department {department!r} in config/owners.yaml") from None


def load_owners(path: Path = OWNERS_FILE, rules_path: Path = ALLOCATION_RULES_FILE) -> Owners:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if "version" not in cfg:
        raise OwnerError(f"{path.name}: no version")
    entries = cfg.get("owners") or {}
    if not isinstance(entries, dict):
        raise OwnerError(f"{path.name}: 'owners' must map department to owner")
    rules = load_rules(rules_path)
    expected = {*rules.departments, rules.unallocated, *rules.pool_names}
    missing = sorted(expected - set(entries))
    unknown = sorted(set(entries) - expected)
    if missing:
        raise OwnerError(f"{path.name}: no owner for {', '.join(missing)}")
    if unknown:
        raise OwnerError(f"{path.name}: {', '.join(unknown)} is not a department in {rules_path.name}")
    owners = {}
    for department, entry in entries.items():
        if not isinstance(entry, dict) or set(entry) != {"name", "slack", "email"}:
            raise OwnerError(f"{path.name}: owner of {department!r} needs exactly name, slack and email")
        name, slack, email = (str(entry[k]).strip() for k in ("name", "slack", "email"))
        if not name:
            raise OwnerError(f"{path.name}: owner of {department!r} has no name")
        if not _SLACK.match(slack):
            raise OwnerError(f"{path.name}: owner of {department!r}: slack {slack!r} is not @handle or <@MEMBER_ID>")
        if not _EMAIL.match(email):
            raise OwnerError(f"{path.name}: owner of {department!r}: email {email!r} is not an address")
        owners[department] = Owner(name, slack, email)
    return Owners(str(cfg["version"]), owners)
