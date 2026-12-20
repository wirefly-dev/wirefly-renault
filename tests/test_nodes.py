"""Renault car against a fake Renault (tests/fake_renault.py) served by aiohttp on a free port."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp.test_utils import TestServer
from fake_renault import VIN, FakeRenault
from wirefly.testing import NodeHarness

import renault_nodes
from renault_nodes import RenaultCar, order_of, state_of


@pytest.fixture
async def fake():
    f = FakeRenault()
    server = TestServer(f.app())
    await server.start_server()
    f.url = str(server.make_url("")).rstrip("/")
    yield f
    await server.close()


async def car(fake: FakeRenault, tmp_path, monkeypatch, **config: Any) -> NodeHarness:
    monkeypatch.setattr(renault_nodes, "REFRESH", 0)
    h = NodeHarness(
        RenaultCar, {"email": "me@example.com", "password": "secret", "poll": 0, "base_url": fake.url, **config}
    )
    monkeypatch.setattr(h.node, "data_dir", lambda name: tmp_path)
    await h.start()
    return h


# ---- orders and state, without a server


@pytest.mark.parametrize(
    ("payload", "order"),
    [
        ("ac-start", {"action": "ac-start", "temperature": 21}),
        ("charge-stop", {"action": "charge-stop"}),
        ({"action": "ac-start", "temperature": 19.5}, {"action": "ac-start", "temperature": 19.5}),
        ({"code": 123456}, {"code": "123456"}),
        (None, None),
        ("hello", None),
        (42, None),
    ],
)
def test_orders(payload, order) -> None:
    assert order_of(payload) == order


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"action": "fly"}, "action:"),
        ({"action": "ac-start", "temperature": 30}, "16 to 26"),
        ({"action": "ac-start", "temperature": True}, "16 to 26"),
        ({"action": "charge-start", "temperature": 20}, "unknown setting 'temperature'"),
        ({"action": "ac-stop", "colour": "red"}, "unknown setting 'colour'"),
    ],
)
def test_bad_orders(payload, error) -> None:
    with pytest.raises(ValueError, match=error):
        order_of(payload)


def test_state_with_missing_readings() -> None:
    st = state_of("V", {"battery-status": {"batteryLevel": 50, "plugStatus": 0, "chargingStatus": 0.0}})
    assert st["battery"] == 50 and st["plugged"] is False and st["charging"] is False
    assert st["mileage_km"] is None and st["climate"] is None and st["time_to_full_min"] is None


def test_locale_is_checked() -> None:
    assert RenaultCar.Config(locale="FR_fr").locale == "fr_FR"
    with pytest.raises(ValueError, match="language_COUNTRY"):
        RenaultCar.Config(locale="france")


# ---- against the fake server


async def test_reads_the_state(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch)
    await h.input({"payload": None})
    assert [o for o, _ in h.sent] == [0]
    msg = h.sent[0][1]
    st = msg["payload"]
    assert st["vin"] == VIN and st["battery"] == 72 and st["range_km"] == 310 and st["plugged"] and st["charging"]
    assert st["charge_power_kw"] == 7.4 and st["time_to_full_min"] == 95 and st["mileage_km"] == 12345.6
    assert st["climate"] == "off" and st["latitude"] == 45.75
    assert msg["renault"]["battery-status"]["batteryLevel"] == 72
    assert h.status == {"color": "green", "text": "72 % · 310 km · charging"}
    await h.input({"payload": None})
    assert fake.logins == 1  # the session is kept
    await h.stop()


async def test_preconditioning_then_a_fresh_reading(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch)
    await h.input({"payload": {"action": "ac-start", "temperature": 19}})
    assert [o for o, _ in h.sent] == [1]
    sent = h.sent[0][1]
    assert sent["payload"]["action"] == "ac-start"
    post = next(c for c in fake.calls if c[0] == "POST" and "hvac" in c[1])
    assert post[2]["data"]["attributes"]["targetTemperature"] == 19
    for _ in range(50):  # the reading REFRESH (0 here) after the order
        if len(h.sent) == 2:
            break
        await asyncio.sleep(0.02)
    assert h.sent[1][0] == 0 and h.sent[1][1]["payload"]["climate"] == "on"
    await h.stop()


async def test_charge_stop_not_on_this_car(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="does not take charge-stop"):
        await h.input({"payload": "charge-stop"})  # Mégane E-Tech: no charge-stop in Renault's API
    await h.stop()


async def test_charge_start(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch)
    await h.input({"payload": "charge-start"})
    assert any(c[0] == "POST" and c[1].endswith("/charge/start") for c in fake.calls)
    await h.stop()


async def test_wrong_password(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch, password="wrong")
    with pytest.raises(PermissionError, match="refused the email or the password"):
        await h.input({"payload": None})
    await h.stop()


async def test_unknown_vin(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch, vin="VF1OTHER")
    with pytest.raises(LookupError, match="no car 'VF1OTHER'"):
        await h.input({"payload": None})
    await h.stop()


async def test_code_by_email_then_remembered(fake, tmp_path, monkeypatch) -> None:
    fake.tfa = True
    h = await car(fake, tmp_path, monkeypatch)
    with pytest.raises(PermissionError, match="sent a code by email"):
        await h.input({"payload": None})
    assert h.status["color"] == "yellow"
    await h.input({"payload": {"code": "123456"}})
    await h.input({"payload": None})
    assert h.sent[-1][1]["payload"]["battery"] == 72
    await h.stop()
    # a restart signs in with the saved session: no code, no password
    h2 = await car(fake, tmp_path, monkeypatch, password="changed")
    await h2.input({"payload": None})
    assert h2.sent[-1][1]["payload"]["battery"] == 72
    await h2.stop()


async def test_signs_in_again_when_renault_forgets(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch)
    await h.input({"payload": None})
    fake.expire = True
    h.node._client.session._credentials.clear_keys(["gigya_jwt"])  # the JWT expired: the node asks for another
    await h.input({"payload": None})
    assert len([m for o, m in h.sent if o == 0]) == 2 and fake.logins == 2
    await h.stop()


async def test_poll_sends_changes_only(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch, poll=0.05)
    await asyncio.sleep(0.4)
    assert len(h.sent) == 1
    fake.battery["batteryLevel"] = 73
    await asyncio.sleep(0.3)
    assert [m["payload"]["battery"] for _, m in h.sent] == [72, 73]
    await h.stop()


async def test_failed_poll_is_red(fake, tmp_path, monkeypatch) -> None:
    h = await car(fake, tmp_path, monkeypatch, poll=0.05, password="wrong")
    await asyncio.sleep(0.3)
    assert h.status["color"] == "red" and "PermissionError" in h.status["text"] and not h.sent
    await h.stop()
