"""The connector form must not render `airbyte_hidden` fields.

From a pilot: updating a Facebook token through the source form never took.
facebook-marketing's spec carries a top-level `access_token` (and `client_id`,
`client_secret`) marked `airbyte_hidden` beside the `credentials` oneOf that
actually holds the token. The form ignored the flag, so it drew an empty
"Access Token" box at the top of the form. A user pasting a fresh, valid token
there saved it as a secret the Service auth branch never reads; the connector
went on using the old nested token and every sync failed with
SOURCE_AUTHENTICATION_FAILED. The API path worked because it wrote
`credentials.access_token` directly.

These are structural checks: they read the shipped spec and the form source,
so they run offline with the rest of the suite. The first proves the trap is
real in a spec we ship; the second proves the form filters it.
"""

from __future__ import annotations

import json
import re
import pathlib

FRONTEND = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"
FORM = FRONTEND / "components" / "integrations" / "DynamicConnectorForm.tsx"
REGISTRY = (pathlib.Path(__file__).resolve().parents[1]
            / "app" / "resources" / "connector_registry.json")


def _spec(connector_key: str) -> dict:
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))["connectors"]
    for connector in registry:
        if connector["connector_key"] == connector_key:
            return connector["spec_schema"]
    raise AssertionError(f"{connector_key} not in the registry")


def test_facebook_ships_a_hidden_secret_that_duplicates_a_real_one():
    """Guards the premise: if the spec stopped carrying the decoy, the form
    rule below would be protecting against nothing and should be revisited."""
    properties = _spec("source-facebook-marketing")["properties"]
    top = properties["access_token"]
    assert top.get("airbyte_hidden") and top.get("airbyte_secret")
    branches = properties["credentials"]["oneOf"]
    assert any("access_token" in (b.get("properties") or {}) for b in branches)


def _collapsed(text: str) -> str:
    """Whitespace runs to one space, so the checks below survive a reformat."""
    return re.sub(r"\s+", " ", text)


def test_the_form_filters_hidden_fields_at_every_render_site():
    """Each of the three places the form turns spec properties into on-screen
    fields drops the hidden ones: the top-level property list, a oneOf branch's
    own fields, and a nested object's fields. A render site that loses its
    filter reopens the trap, so this names all three.

    Matched on whitespace-collapsed source rather than exact fragments, so a
    prettier reflow of the same code does not trip it; only dropping a filter
    does."""
    source = _collapsed(FORM.read_text(encoding="utf-8"))
    required = [
        # top-level fields
        "Object.entries(spec.properties ?? {}).filter( ([, prop]) => !prop.airbyte_hidden",
        # a oneOf branch's own fields
        "([key, prop]) => key !== discriminator && !prop.airbyte_hidden",
        # a nested object's fields
        "Object.entries(schema.properties).filter( ([, prop]) => !prop.airbyte_hidden",
    ]
    missing = [fragment for fragment in required if fragment not in source]
    assert not missing, (
        "a render site no longer filters airbyte_hidden:\n  " + "\n  ".join(missing))
