"""A change is sent to the vendor once, and an unclear outcome is reported as such (T-862)."""

import json

import httpx
import pytest

from huntress_mcp import api_client as api

WRITES = ["POST", "PATCH", "DELETE"]
SENT = [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError]
NOT_SENT = [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout]


@pytest.fixture
def upstream(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(api.asyncio, "sleep", no_sleep)
    seen = []

    def client(outcome):
        def handler(request):
            seen.append(request)
            if isinstance(outcome, int):
                return httpx.Response(outcome, json={"message": "vendor says no"}, headers={"Retry-After": "1"})
            raise outcome("boom", request=request)

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return api.HuntressClient(api.HuntressCredentials(api_key="k", api_secret="s"), http)

    client.seen = seen
    return client


async def failure(client, write):
    with pytest.raises(api.HuntressError) as caught:
        await client.request(write, "/v1/x")
    return json.loads(caught.value.to_envelope())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("outcome", [302, 307, 500, 502, 503, 504, 408, *SENT])
async def test_unclear_write_is_sent_once_and_says_so(upstream, outcome, write):
    error = await failure(upstream(outcome), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is False
    assert "may already have been carried out" in error["message"] and "do not run it again" in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("outcome", [400, 401, 403, 404, 409, 422, *NOT_SENT])
async def test_refused_or_never_sent_is_not_called_unclear(upstream, outcome, write):
    error = await failure(upstream(outcome), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is False
    assert "may already" not in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [429, 503, httpx.ReadTimeout])
async def test_reads_are_still_retried(upstream, outcome):
    error = await failure(upstream(outcome), "GET")
    assert len(upstream.seen) == api._MAX_RETRIES + 1
    assert error["retryable"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
async def test_rate_limited_write_was_not_done_and_can_be_sent_again(upstream, write):
    error = await failure(upstream(429), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is True and error["code"] == "rate_limited"
    assert "NOT carried out" in error["message"] and "send it again" in error["message"]
    assert "may already" not in error["message"]
