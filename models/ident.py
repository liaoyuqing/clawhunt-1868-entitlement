"""Validation for SQL identifiers that come from the environment.

The schema name is configuration, so it arrives through an environment
variable (ACAD_DB_SCHEMA / ACAD_TEST_SCHEMA / ACAD_CHECK_SCHEMA /
ACAD_NEG_SCHEMA). Configuration is not trusted input: it is interpolated into
DDL and into `search_path`, so it must be checked before it reaches any
statement. Everything that needs a schema name goes through schema_name()
below, which accepts only a plain lower-case identifier and refuses anything
else with a clear error instead of silently quoting it.
"""

from __future__ import annotations

import re

#: A conservative identifier: lower case, starts with a letter or underscore,
#: at most 63 characters (PostgreSQL's own limit for a name).
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def schema_name(raw: str | None, *, default: str | None = None, variable: str = "ACAD_DB_SCHEMA") -> str | None:
    """Return a validated schema name, or the default when the value is empty.

    Raises ValueError when the value could not be a schema name. A name that
    fails this check is never quoted and never escaped: it is rejected, so a
    hostile value cannot become part of a statement at all.
    """
    value = (raw or "").strip()
    if not value:
        return default
    if not _IDENT_RE.match(value):
        raise ValueError(
            f"{variable}={value!r} is not a valid schema name: use lower-case "
            "letters, digits and underscore only, starting with a letter or "
            "underscore, at most 63 characters"
        )
    return value


def quote_ident(name: str) -> str:
    """Quote an identifier that has already passed schema_name()."""
    checked = schema_name(name, variable="identifier")
    if checked is None:
        raise ValueError("empty identifier")
    return '"' + checked + '"'
