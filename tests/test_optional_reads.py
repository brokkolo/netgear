"""Original WAX214: the optional refreshes share one short time budget and never hold up the status read."""

import asyncio
import time

import aiohttp
import pytest

from custom_components.netgear_wax import client_wax214
from tests.test_wax214 import make_client

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def short_budgets(monkeypatch):
    monkeypatch.setattr(client_wax214, "OPTIONAL_BUDGET", 0.2)
    monkeypatch.setattr(client_wax214, "OPTIONAL_REQUEST_TIMEOUT", 0.05)


def tracked(client):
    client._pending_trackers = client._ssid_trackers = client._scale_trackers = 1
    client._hidden_trackers = {3: 1}
    calls = []
    for name in ("_refresh_pending", "_refresh_ssid_config", "_refresh_power_scale", "_refresh_hidden"):
        async def fake(name=name):
            calls.append(name)
        setattr(client, name, fake)
    return calls


async def test_the_refreshes_run_in_order_of_importance_and_only_for_enabled_entities():
    client = make_client()
    calls = tracked(client)
    await client._read_optional()
    assert calls == ["_refresh_pending", "_refresh_ssid_config", "_refresh_power_scale", "_refresh_hidden"]
    calls.clear()
    client._ssid_trackers, client._hidden_trackers = 0, {}
    await client._read_optional()
    assert calls == ["_refresh_pending", "_refresh_power_scale"]


async def test_a_slow_refresh_uses_up_the_budget_and_the_rest_wait_for_the_next_time():
    client = make_client()
    calls = tracked(client)

    async def slow():
        calls.append("_refresh_pending")
        await asyncio.sleep(5)
    client._refresh_pending = slow
    started = time.monotonic()
    await client._read_optional()  # no error, and no longer than the budget
    assert time.monotonic() - started < 1
    assert calls == ["_refresh_pending"]


async def test_one_slow_read_is_cut_off_on_its_own_and_keeps_the_last_state():
    client = make_client()
    client.pending = ["last known"]

    async def slow():
        await asyncio.sleep(5)
    client._read_pending = slow
    started = time.monotonic()
    await client._refresh_pending()
    assert time.monotonic() - started < 1
    assert client.pending == ["last known"]


@pytest.mark.parametrize("error", [ValueError("x"), aiohttp.ClientConnectionError(), TimeoutError()])
async def test_a_failed_read_keeps_the_last_state(error):
    client = make_client()
    client.pending = ["last known"]

    async def failing():
        raise error
    client._read_pending = failing
    await client._refresh_pending()
    assert client.pending == ["last known"]


@pytest.mark.parametrize("error", [ValueError("x"), aiohttp.ClientConnectionError(), TimeoutError()])
async def test_a_cached_read_that_failed_waits_for_the_next_interval_instead_of_asking_every_refresh(error):
    client = make_client()
    reads = []

    async def failing():
        reads.append(1)
        raise error
    await client._refresh_cached("_scale_read_at", failing)
    await client._refresh_cached("_scale_read_at", failing)
    assert len(reads) == 1
    client._forget_reads()
    await client._refresh_cached("_scale_read_at", failing)
    assert len(reads) == 2


async def test_a_single_cheap_read_that_failed_is_tried_again_at_the_next_refresh():
    client = make_client()
    reads = []

    async def failing():
        reads.append(1)
        raise ValueError("x")
    await client._refresh_cached("_ssid_read_at", failing, retry_failed=True)
    await client._refresh_cached("_ssid_read_at", failing, retry_failed=True)
    assert len(reads) == 2


async def test_a_group_of_requests_gets_the_time_of_each_request():
    client = make_client()
    done = []

    async def three_slow_requests():
        for _ in range(3):
            await asyncio.sleep(0.04)  # each one is inside the limit of 0.05; together they are not
        done.append(1)
    await client._optional(three_slow_requests)  # one request's time is not enough for three
    assert done == []
    await client._optional(three_slow_requests, requests=3)
    assert done == [1]


async def test_cached_reads_wait_for_the_interval_and_are_repeated_after_a_change():
    client = make_client()
    reads = []

    async def read():
        reads.append(1)
    await client._refresh_cached("_scale_read_at", read)
    await client._refresh_cached("_scale_read_at", read)
    assert len(reads) == 1
    client._forget_reads()
    await client._refresh_cached("_scale_read_at", read)
    assert len(reads) == 2
    client._scale_read_at -= client_wax214.SSID_REFRESH_INTERVAL
    await client._refresh_cached("_scale_read_at", read)
    assert len(reads) == 3
