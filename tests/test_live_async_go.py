"""비동기 공공포털 경로와 EX 진단의 live E2E."""

import os

import pytest

from krex import KrexClient
from krex._env import get_local_env_value

pytestmark = pytest.mark.live


async def test_live_go_restarea_standard() -> None:
    if os.getenv("KEX_LIVE") != "1":
        pytest.skip("set KEX_LIVE=1")
    if not get_local_env_value("DATA_GO_KR_SERVICE_KEY"):
        pytest.skip("DATA_GO_KR_SERVICE_KEY is not set")
    async with KrexClient.from_env(timeout=20, max_retries=1) as client:
        page1 = await client.restarea.list_all(num_of_rows=2, page_no=1)
        assert page1.raw is not None
        assert page1.total_count is not None and page1.total_count > 0
        assert len(page1.items) == 2
        first = page1.items[0]
        assert isinstance(first.name, str) and first.name
        assert first.route_name is not None
        assert first.has_gas_station in {True, False, None}
        assert first.lat is None or (33 <= first.lat <= 39)
        assert first.lon is None or (124 <= first.lon <= 132)

        page2 = await client.restarea.list_all(num_of_rows=2, page_no=2)
        assert page2.items
        assert page2.items[0].name != first.name


async def test_live_ex_debug() -> None:
    if os.getenv("KEX_LIVE") != "1":
        pytest.skip("set KEX_LIVE=1")
    if not get_local_env_value("KEX_EX_API_KEY"):
        pytest.skip("KEX_EX_API_KEY is not set")
    async with KrexClient.from_env(timeout=20, max_retries=1) as client:
        run = await client.debug_call("restarea.route_facilities", num_of_rows=1)
        assert run.error is None, run.error
        assert run.response["status_code"] == 200
        assert run.parsed.items
