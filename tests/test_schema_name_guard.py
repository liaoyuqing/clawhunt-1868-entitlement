"""The schema name is configuration, so it is validated before any statement."""

from __future__ import annotations

import pytest

from models.ident import quote_ident, schema_name


def test_plain_name_accepted():
    assert schema_name("acad_1868") == "acad_1868"
    assert schema_name("  acad_1868  ") == "acad_1868"


def test_empty_falls_back_to_the_default():
    assert schema_name("", default="public") == "public"
    assert schema_name(None, default="public") == "public"
    assert schema_name("   ") is None


@pytest.mark.parametrize(
    "hostile",
    [
        "acad; DROP TABLE acad_entitlement_rule",
        "acad') --",
        'acad" OR 1=1 --',
        "Acad_1868",
        "acad-1868",
        "acad 1868",
        "1acad",
        "$acad",
        "a" * 64,
    ],
)
def test_anything_else_is_rejected(hostile: str):
    with pytest.raises(ValueError) as exc:
        schema_name(hostile)
    assert "not a valid schema name" in str(exc.value)


def test_quoting_happens_only_after_validation():
    assert quote_ident("acad_1868") == '"acad_1868"'
    with pytest.raises(ValueError):
        quote_ident("acad; DROP TABLE x")
