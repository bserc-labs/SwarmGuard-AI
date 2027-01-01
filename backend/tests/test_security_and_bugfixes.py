"""Regression tests for Phase A security, correctness, and concurrency fixes."""

import asyncio
import types
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from middleware.auth_middleware import get_current_user
from services import ws_manager as ws_manager_module
from services import ws_tickets
from services.heartbeat_service import _detection
from services.priority_service import priority_service
from services.recommendation_service import recommendation_service


def test_ws_ticket_is_rejected_as_http_bearer_token():
    now = int(datetime.now(UTC).timestamp())
    ticket = ws_tickets.issue(
        username="analyst-test",
        organization_id=1,
        token_version=1,
        session_expires_at=now + 3600,
    )
    db = MagicMock()
    with pytest.raises(HTTPException) as exc:
        get_current_user(token=ticket, db=db)
    assert exc.value.status_code == 401
    db.query.assert_not_called()


def test_ws_tickets_in_memory_fallback_prunes_expired_entries(monkeypatch):
    monkeypatch.setattr(ws_tickets, "redis_client", lambda: None)
    monkeypatch.setattr(ws_tickets, "_spent_here", {"stale-jti": 0.0})

    fresh_jti = f"fresh-{uuid.uuid4().hex}"
    assert ws_tickets._claim(fresh_jti) is True
    assert "stale-jti" not in ws_tickets._spent_here
    assert ws_tickets._claim(fresh_jti) is False


def test_heartbeat_detection_uses_100_point_anomaly_scale():
    drone = types.SimpleNamespace(drone_id="drone-silent-1")
    detection = _detection(drone, silent_for=45.0)
    pred = detection["prediction"]
    assert pred["anomaly_score"] == 90.0
    assert pred["threat_score"] == 90.0

    fixed_priority = priority_service.calculate_priority(pred["threat_score"], pred["anomaly_score"], 0)
    old_priority = priority_service.calculate_priority(90.0, 0.95, 0)
    assert fixed_priority > old_priority


@pytest.mark.parametrize("attack_type", ["GEOFENCE_BREACH", "SIGNAL_LOSS_JAMMING"])
def test_recommendation_service_covers_geofence_and_jamming(attack_type):
    rec = recommendation_service.generate_recommendation(attack_type)
    assert rec != "Investigate telemetry logs manually."


class _FakeAcceptSocket:
    async def accept(self):
        return None


def test_ws_manager_avoids_duplicate_listeners_and_replaces_finished(monkeypatch):
    async def scenario():
        manager = ws_manager_module.ConnectionManager()
        created_orgs: list[int] = []
        started = asyncio.Event()

        async def fake_ensure():
            await asyncio.sleep(0.01)
            manager._connected = True

        async def fake_subscribe(org_id: int):
            created_orgs.append(org_id)
            await started.wait()

        monkeypatch.setattr(manager, "_ensure_broadcaster", fake_ensure)
        monkeypatch.setattr(manager, "_subscribe", fake_subscribe)

        sock_a = _FakeAcceptSocket()
        sock_b = _FakeAcceptSocket()
        await asyncio.gather(manager.connect(sock_a, 1), manager.connect(sock_b, 1))
        await asyncio.sleep(0)
        assert created_orgs == [1]

        started.set()
        await manager._listeners[1]
        assert manager._listeners[1].done()

        started = asyncio.Event()
        sock_c = _FakeAcceptSocket()
        await manager.connect(sock_c, 1)
        await asyncio.sleep(0)
        assert created_orgs == [1, 1]

        started.set()
        await manager._listeners[1]

    asyncio.run(scenario())


def test_ws_manager_does_not_spawn_listener_if_disconnected_during_connect(monkeypatch):
    async def scenario():
        manager = ws_manager_module.ConnectionManager()
        started_connect = asyncio.Event()
        release_connect = asyncio.Event()
        created_orgs: list[int] = []

        async def fake_ensure():
            started_connect.set()
            await release_connect.wait()
            manager._connected = True

        async def fake_subscribe(org_id: int):
            created_orgs.append(org_id)

        monkeypatch.setattr(manager, "_ensure_broadcaster", fake_ensure)
        monkeypatch.setattr(manager, "_subscribe", fake_subscribe)

        sock = _FakeAcceptSocket()
        connect_task = asyncio.create_task(manager.connect(sock, 42))
        await started_connect.wait()
        await manager.disconnect(sock, 42)
        release_connect.set()
        await connect_task
        await asyncio.sleep(0)

        assert created_orgs == []
        assert 42 not in manager._listeners

    asyncio.run(scenario())
