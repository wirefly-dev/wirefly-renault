"""Renault: the battery, range and climate of a Renault electric car, and its charge and pre-conditioning."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, ClassVar

import aiohttp
from pydantic import field_validator
from renault_api.exceptions import EndpointNotAvailableError, NotAuthenticatedException
from renault_api.gigya.exceptions import InvalidCredentialsException, PendingTwoFactorAuthenticationException
from renault_api.kamereon.exceptions import NotSupportedException, ResourceNotFoundException
from renault_api.renault_client import RenaultClient
from renault_api.renault_vehicle import RenaultVehicle
from wirefly.node import Field, Msg, Node, SendFn

ORDERS = ("charge-start", "charge-stop", "ac-start", "ac-stop")
REFRESH = 60  # seconds between an order and the next reading: the car answers in about a minute


def order_of(payload: Any) -> dict[str, Any] | None:
    """The order in a payload ("ac-start", {"action": "ac-start", "temperature": 21}, {"code": "123456"}), or None."""
    if isinstance(payload, str) and payload in ORDERS:
        payload = {"action": payload}
    if not isinstance(payload, dict):
        return None
    if set(payload) == {"code"}:
        return {"code": str(payload["code"])}
    action = payload.get("action")
    if action not in ORDERS:
        raise ValueError(f"action: {', '.join(ORDERS)}, got {action!r}")
    unknown = set(payload) - {"action", "temperature"}
    if unknown or ("temperature" in payload and action != "ac-start"):
        raise ValueError(f"unknown setting {min(unknown or {'temperature'})!r} for {action}")
    t = payload.get("temperature", 21)
    if isinstance(t, bool) or not isinstance(t, int | float) or not 16 <= t <= 26:
        raise ValueError(f"temperature: 16 to 26 °C, got {t!r}")
    return {"action": action, "temperature": t} if action == "ac-start" else {"action": action}


def state_of(vin: str, data: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The state of the car from its Kamereon readings (battery-status, cockpit, hvac-status, location)."""
    bat, cockpit, hvac, loc = (data.get(k, {}) for k in ("battery-status", "cockpit", "hvac-status", "location"))
    charging = bat.get("chargingStatus")
    return {
        "vin": vin,
        "battery": bat.get("batteryLevel"),
        "range_km": bat.get("batteryAutonomy"),
        "plugged": bat["plugStatus"] == 1 if bat.get("plugStatus") is not None else None,
        "charging": charging == 1.0 if charging is not None else None,
        "charge_power_kw": bat.get("chargingInstantaneousPower"),
        "time_to_full_min": bat.get("chargingRemainingTime") if charging == 1.0 else None,
        "mileage_km": cockpit.get("totalMileage"),
        "climate": hvac.get("hvacStatus"),
        "outside_temp": hvac.get("externalTemperature"),
        "latitude": loc.get("gpsLatitude"),
        "longitude": loc.get("gpsLongitude"),
        "updated": bat.get("timestamp"),
    }


class RenaultCar(Node):
    """A Renault electric car (Mégane E-Tech, Zoe, Scenic, R5…), through the My Renault account.

    Signs in with the email and password of the My Renault app; keep them in an **Env** node (secret rows) or
    `${RENAULT_EMAIL}` / `${RENAULT_PASSWORD}`. Renault may ask for a code sent by email the first time:
    the status says so, and an inject of `{"code": "123456"}` finishes signing in (remembered afterwards).

    **Input** — an order, or anything else to read the state:
    - `"charge-start"`, `"charge-stop"`, `"ac-start"` (pre-conditioning at 21 °C), `"ac-stop"`;
    - `{"action": "ac-start", "temperature": 19}` (16 to 26 °C);
    - `{"code": "123456"}`: the code Renault sent by email.

    **Outputs**
    1. **state** — `payload` = `{"vin", "battery" (%), "range_km", "plugged", "charging", "charge_power_kw",
       "time_to_full_min", "mileage_km", "climate" ("on"/"off"), "outside_temp", "latitude", "longitude",
       "updated"}`, `null` where the car does not say. `msg.renault` holds Renault's readings.
    2. **order** — `payload` = `{"action": ..., "result": ...}` when Renault took an order. The car does it within
       a minute or two; the node reads the state again a minute later.

    **Details**
    - **VIN** — empty for the account's first car.
    - **Poll every** — seconds between two readings, 900 (15 min) by default, 0 for never. Renault limits how
      often an account may ask: below 5 minutes, expect refusals.
    - The status shows the state: `72 % · 310 km · charging`.
    - Signing in again, when Renault forgets the session, is automatic. A wrong password, an order the car does
      not support or a refusal is the node's error, for a Catch node; a failed poll turns the status red.
    """

    type = "renault-car"
    label = "Renault car"
    category = "home"
    icon = "car"
    color = "#efdf00"
    inputs = 1
    outputs = 2
    output_labels: ClassVar[list[str]] = ["state", "order"]

    class Config(Node.Config):
        email: str = Field(default="${RENAULT_EMAIL}", title="Email", max_length=200)
        password: str = Field(
            default="${RENAULT_PASSWORD}", title="Password", max_length=200, json_schema_extra={"format": "password"}
        )
        locale: str = Field(default="fr_FR", title="Locale", hint="language_COUNTRY of the account: fr_FR, de_DE…")
        vin: str = Field(default="", title="VIN", hint="empty for the account's first car", max_length=17)
        poll: float = Field(default=900, ge=0, le=86400, title="Poll every (s)", hint="0 for never")
        base_url: str = Field(default="", title="Base URL", hint="tests only: empty for Renault's servers")

        @field_validator("locale")
        @classmethod
        def _locale(cls, v: str) -> str:
            if len(v) != 5 or v[2] != "_" or not (v[:2].isalpha() and v[3:].isalpha()):
                raise ValueError("language_COUNTRY, such as fr_FR")
            return v[:2].lower() + "_" + v[3:].upper()

        @field_validator("base_url")
        @classmethod
        def _url(cls, v: str) -> str:
            if v and not v.startswith(("http://", "https://")):
                raise ValueError("an http:// or https:// address")
            return v.rstrip("/")

    async def on_start(self) -> None:
        self._web = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))
        c = self.config
        details = (
            {
                "gigya-root-url": f"{c.base_url}/gigya",
                "gigya-api-key": "test",
                "kamereon-root-url": c.base_url,
                "kamereon-api-key": "test",
            }
            if c.base_url
            else None
        )
        self._client = RenaultClient(websession=self._web, locale=c.locale, locale_details=details)
        self._saved = self.data_dir("renault") / f"{self.id}.json"
        self._car: RenaultVehicle | None = None
        self._lock = asyncio.Lock()
        self._last: tuple | None = None
        if c.poll:
            self.status("grey", "signing in…")
            self.create_task(self._poll())

    async def on_stop(self) -> None:
        await self._web.close()

    def _restore(self) -> None:
        try:
            saved = json.loads(self._saved.read_text())
        except (OSError, ValueError):
            return
        if saved.get("email") == self.config.email:
            self._client.session.set_device_ids(saved.get("device_ids") or {})
            if saved.get("login_token"):
                self._client.session.set_login_token(saved["login_token"])

    def _save(self) -> None:
        s = self._client.session
        self._saved.write_text(
            json.dumps({"email": self.config.email, "login_token": s.login_token, "device_ids": s.device_ids})
        )

    async def _login(self) -> None:
        try:
            await self._client.session.login(self.config.email, self.config.password)
        except InvalidCredentialsException:
            raise PermissionError("Renault refused the email or the password") from None
        except PendingTwoFactorAuthenticationException:
            await self._client.session.request_two_factor_auth_code()
            self.status("yellow", 'code sent by email: inject {"code": "…"}')
            raise PermissionError('Renault sent a code by email: send {"code": "…"} to this node') from None
        self._save()

    async def _vehicle(self) -> RenaultVehicle:
        """The car, signing in first if needed (once: a lock keeps the poll and an order from both signing in)."""
        async with self._lock:
            if self._car:
                return self._car
            s = self._client.session
            if not s.login_token:
                self._restore()
            if not s.login_token:
                await self._login()
            try:
                person = await self._client.get_person()
            except NotAuthenticatedException:
                await self._login()
                person = await self._client.get_person()
            accounts = [a for a in person.accounts or [] if a.accountId]
            account = next((a for a in accounts if a.accountType == "MYRENAULT"), accounts[0] if accounts else None)
            if account is None:
                raise LookupError("no My Renault account for this email")
            links = (await (await self._client.get_api_account(account.accountId)).get_vehicles()).vehicleLinks or []
            link = next((v for v in links if v.vin and (not self.config.vin or v.vin == self.config.vin)), None)
            if link is None:
                raise LookupError(
                    f"no car {self.config.vin!r} on this account" if self.config.vin else "no car on this account"
                )
            self._car = RenaultVehicle(
                account_id=account.accountId, vin=link.vin, session=s, vehicle_details=link.vehicleDetails
            )
            return self._car

    async def _read(self) -> Msg:
        try:
            return await self._read_once()
        except NotAuthenticatedException:  # Renault forgot the session: sign in again, once
            self._car = None
            self._client.session.set_login_token("")
            self._save()  # keeps the device ids, which spare another emailed code
            return await self._read_once()

    async def _read_once(self) -> Msg:
        car = await self._vehicle()
        data: dict[str, dict[str, Any]] = {}
        for name, get in (
            ("battery-status", car.get_battery_status),
            ("cockpit", car.get_cockpit),
            ("hvac-status", car.get_hvac_status),
            ("location", car.get_location),
        ):
            try:
                data[name] = (await get()).raw_data
            except (EndpointNotAvailableError, NotSupportedException, ResourceNotFoundException):
                if name == "battery-status":
                    raise
        state = state_of(car.vin, data)
        self._show(state)
        return self.new_message(state, topic=car.vin, renault=data)

    def _show(self, st: dict[str, Any]) -> None:
        parts = [
            f"{st['battery']} %" if st["battery"] is not None else "",
            f"{st['range_km']} km" if st["range_km"] is not None else "",
        ]
        parts.append("charging" if st["charging"] else "plugged" if st["plugged"] else "")
        parts.append("climate on" if st["climate"] == "on" else "")
        self.status("green" if st["charging"] else "blue", " · ".join(p for p in parts if p) or "no data")

    async def _poll(self) -> None:
        while True:
            try:
                msg = await self._read()
            except Exception as e:  # noqa: BLE001 - a failed poll is shown, the next one may work
                self.status("red", f"{type(e).__name__}: {e}"[:120])
            else:
                if msg["payload"] != self._last:
                    self._last = msg["payload"]
                    await self.send([msg, None])
            await asyncio.sleep(self.config.poll)

    async def _later(self) -> None:
        await asyncio.sleep(REFRESH)
        msg = await self._read()
        self._last = msg["payload"]
        await self.send([msg, None])

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        order = order_of(msg.get("payload"))
        if order is None:
            out = await self._read()
            self._last = out["payload"]
            await send([out, None])
            return
        if "code" in order:
            await self._client.session.complete_two_factor_auth(order["code"])
            self._save()
            self.status("grey", "signed in")
            return
        car = await self._vehicle()
        action = order["action"]
        try:
            if action == "ac-start":
                result = await car.set_ac_start(order["temperature"])
            elif action == "ac-stop":
                result = await car.set_ac_stop()
            elif action == "charge-start":
                result = await car.set_charge_start()
            else:
                result = await car.set_charge_stop()
        except (EndpointNotAvailableError, NotSupportedException):
            raise ValueError(f"this car does not take {action} through Renault's API") from None
        self.status("yellow", f"{action} sent · {time.strftime('%H:%M')}")
        await send([None, {**msg, "payload": {"action": action, "result": getattr(result, "raw_data", None)}}])
        self.create_task(self._later())
