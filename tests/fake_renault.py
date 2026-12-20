"""A fake Renault (Gigya sign-in + Kamereon car API) on aiohttp, for the unit tests."""

from __future__ import annotations

import base64
import json
from typing import Any

from aiohttp import web


def b64(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")


JWT = f"{b64({'alg': 'HS256', 'typ': 'JWT'})}.{b64({'exp': 4102444800})}.c2ln"  # expires in 2100, never checked
VIN = "VF1TESTVIN0000001"


class FakeRenault:
    def __init__(self) -> None:
        self.password = "secret"
        self.tfa = False  # Renault asks for a code by email
        self.code_sent = False
        self.model = "XCB1VE"  # Mégane E-Tech
        self.battery: dict[str, Any] = {"batteryLevel": 72, "batteryAutonomy": 310, "plugStatus": 1, "chargingStatus": 1.0,
                                        "chargingInstantaneousPower": 7.4, "chargingRemainingTime": 95, "timestamp": "2026-12-20T10:00:00Z"}  # fmt: skip
        self.hvac: dict[str, Any] = {"hvacStatus": "off", "externalTemperature": 6.0}
        self.logins = 0
        self.expire = False  # the next getJWT refuses the login token
        self.calls: list[tuple[str, str, Any]] = []

    async def handle(self, request: web.Request) -> web.Response:
        path = request.path
        if path.startswith("/gigya/"):
            form = dict(await request.post())
            self.calls.append((request.method, path, form))
            return web.json_response(self.gigya(path.removeprefix("/gigya/"), form))
        text = await request.text()
        body = json.loads(text) if text else None
        self.calls.append((request.method, path, body))
        return web.json_response(self.kamereon(request.method, path, body))

    def gigya(self, call: str, form: dict) -> dict:
        ok = {"errorCode": 0, "errorDetails": None, "regToken": None}
        if call == "accounts.login":
            if form.get("password") != self.password:
                return {**ok, "errorCode": 403042, "errorDetails": "invalid loginID or password"}
            if self.tfa and not self.code_sent:
                return {**ok, "errorCode": 403101, "errorDetails": "pending TFA", "regToken": "reg"}
            self.logins += 1
            return {**ok, "sessionInfo": {"cookieValue": f"cookie-{self.logins}"}}
        if call == "accounts.getAccountInfo":
            return {**ok, "data": {"personId": "person-1"}}
        if call == "accounts.getJWT":
            if self.expire:  # the login token is no longer valid
                self.expire = False
                return {**ok, "errorCode": 403005, "errorDetails": "Unauthorized user"}
            return {**ok, "id_token": JWT}
        # two-factor authentication: one email, any code
        if call == "accounts.tfa.email.getEmails":
            return {**ok, "emails": [{"id": "mail-1", "obfuscated": "x***@example.com"}]}
        if call == "accounts.tfa.email.completeVerification":
            self.code_sent = True
            return {**ok, "providerAssertion": "pa"}
        return {**ok, "gigyaAssertion": "ga", "phvToken": "phv", "regToken": "reg"}

    def kamereon(self, method: str, path: str, body: Any) -> dict:
        if path.endswith("/persons/person-1"):
            return {"accounts": [{"accountId": "acc-1", "accountType": "MYRENAULT"}]}
        if path.endswith("/accounts/acc-1/vehicles"):
            details = {"vin": VIN, "model": {"code": self.model, "label": "MEGANE E-TECH"}}
            return {"accountId": "acc-1", "vehicleLinks": [{"vin": VIN, "vehicleDetails": details}]}
        name = path.rsplit("/", 1)[-1]
        if method == "POST":
            attributes = (body or {}).get("data", {}).get("attributes", {})
            if "hvac" in path:
                self.hvac["hvacStatus"] = "off" if attributes.get("action") == "cancel" else "on"
            return {
                "data": {
                    "type": "ChargeAction" if "charge" in path else "HvacStart",
                    "id": "guid",
                    "attributes": attributes,
                }
            }
        data = {"battery-status": self.battery, "cockpit": {"totalMileage": 12345.6}, "hvac-status": self.hvac,
                "location": {"gpsLatitude": 45.75, "gpsLongitude": 4.85}}.get(name, {})  # fmt: skip
        return {"data": {"type": "Car", "id": VIN, "attributes": data}}

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        return app
