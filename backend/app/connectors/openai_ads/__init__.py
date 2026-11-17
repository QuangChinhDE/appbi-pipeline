"""OpenAI Advertising, a read-only source over the Ads Advertiser API.

Shipped like KiotViet: Python compiled to a declarative manifest at import and
joined into the catalogue through `app.connectors.providers()`, so it is seeded,
listed, permissioned and synced on the same path as every other source. See
`_manifest.py` for the API contract and the stream design.
"""

from __future__ import annotations

from typing import Any

from app.connectors import ConnectorProvider

from ._manifest import (
    ENTITY_STREAMS, INSIGHTS_STREAMS, compile_manifest, connection_specification,
)

CONNECTOR_KEY = "source-openai-ads"
CATEGORY = "OpenAI"


def catalogue_entries() -> list[dict[str, Any]]:
    from app.connectors.base_vn._shared import RUNNER_REPOSITORY, RUNNER_VERSION

    return [{
        "connector_key": CONNECTOR_KEY,
        "display_name": "OpenAI Advertising",
        "connector_type": "SOURCE",
        "category": CATEGORY,
        "description": (
            "Import campaign, ad group, ad and performance data from OpenAI Advertising."),
        "description_vi": (
            "Đồng bộ dữ liệu chiến dịch, nhóm quảng cáo, quảng cáo và hiệu suất từ "
            "OpenAI Advertising."),
        "icon": CONNECTOR_KEY,
        "icon_url": "",
        "documentation_url": "https://developers.openai.com/ads/api-overview",
        "docker_repository": RUNNER_REPOSITORY,
        "version": RUNNER_VERSION,
        "release_stage": "beta",
        "support_level": "certified",
        "supports_oauth": False,
        "supports_incremental": True,
        "supports_cdc": False,
        "supports_namespaces": False,
        "supported_destination_sync_modes": [],
        "spec_schema": connection_specification(),
        "declarative_manifest": compile_manifest(),
        # BETA until a real ad account has run it end to end: everything so far
        # is verified against the published contract and the runner, not live.
        "certification": "BETA",
        "stream_count": len(ENTITY_STREAMS) + len(INSIGHTS_STREAMS),
    }]


PROVIDER = ConnectorProvider(
    key="openai_ads",
    category=CATEGORY,
    title="OpenAI Advertising",
    entries=catalogue_entries,
)

__all__ = ["CATEGORY", "CONNECTOR_KEY", "PROVIDER", "catalogue_entries",
           "compile_manifest", "connection_specification"]
