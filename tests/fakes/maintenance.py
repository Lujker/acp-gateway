"""Test-only synchronization with the real connector maintenance watcher."""

import asyncio

import pytest

from acp_gateway.connectors.maintenance import REQUEST


async def post_when_published(client, path, **kwargs):
    """Retry only a preflight refusal with proof the request was never submitted."""
    request = client.directory / REQUEST
    previous = request.read_bytes() if request.exists() else None
    for _ in range(10):
        response = await asyncio.to_thread(client.request, "POST", path, **kwargs)
        if response.status_code != 409 or response.json() != {
            "detail": "Live connector activity is unavailable"
        }:
            # Even an expected refusal must have reached the watcher.
            assert request.read_bytes() != previous
            return response
        # A concurrent STATUS replacement can fail the reader's inode check.
        assert (request.read_bytes() if request.exists() else None) == previous
        await asyncio.sleep(0.01)
    pytest.fail("No fresh activity available for maintenance preflight")
