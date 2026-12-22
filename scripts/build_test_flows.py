"""Writes examples/tests: the test flows of the pack, run in a real Wirefly (tests/test_flows.py).

No real car: HTTP-in nodes of the same Wirefly play Renault's servers (the Gigya sign-in and the Kamereon
car API of a Mégane E-Tech), and the Renault nodes are pointed at them. Each check is a small flow ending in a Function that gathers what
arrives and decides after SETTLE seconds, a Light on the Tests page, and a link to the Summary tab.

    uv run python scripts/build_test_flows.py
"""

from __future__ import annotations

import json
import shutil
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent / "examples" / "tests"
CHANNEL = "renault-tests-results"
BASE = "http://127.0.0.1:${WIREFLY_PORT:-1890}"  # the pytest sets WIREFLY_PORT, `wirefly run` too

TABS = {"car": "Car"}


@dataclass
class Check:
    tab: str
    slug: str
    label: str
    nodes: list[dict[str, Any]]  # ids local to the check; a wire to "check" reaches the deciding Function
    verdict: str  # body of verdict(msgs) -> (ok, shown)


def n(id_: str, type_: str, x: int, dy: int, config: dict[str, Any] | None = None, to: list[str] | None = None) -> dict:
    return {"id": id_, "type": type_, "x": x, "y": dy, "config": config or {}, "wires": [to] if to is not None else []}


def inject(payload: Any, to: str, x: int = 0, dy: int = 0, id_: str = "in") -> dict:
    return n(
        id_,
        "inject",
        x,
        dy,
        {
            "name": "send",
            "once": True,
            "payload": payload if isinstance(payload, str) else json.dumps(payload),
        },
        [to],
    )


def fn(id_: str, code: str, to: list[str], x: int, dy: int = 0) -> dict:
    body = textwrap.indent(textwrap.dedent(code).strip(), "    ")
    return n(id_, "function", x, dy, {"name": id_, "code": f"def on_message(msg, send):\n{body}\n"}, to)


# the fake Renault: one HTTP-in per route into a Function that answers like Renault, an HTTP response
VIN = "VF1TESTVIN0000001"
CAR = f"/commerce/v1/accounts/acc-1/kamereon/kca/car-adapter/v1/cars/{VIN}"
ROUTES = [
    ("POST", "/gigya/accounts.login"),
    ("POST", "/gigya/accounts.getAccountInfo"),
    ("POST", "/gigya/accounts.getJWT"),
    ("GET", "/commerce/v1/persons/person-1"),
    ("GET", "/commerce/v1/accounts/acc-1/vehicles"),
    ("GET", f"/commerce/v1/accounts/acc-1/kamereon/kca/car-adapter/v2/cars/{VIN}/battery-status"),
    ("GET", f"{CAR}/cockpit"),
    ("GET", f"{CAR}/hvac-status"),
    ("GET", f"{CAR}/location"),
    ("POST", f"{CAR}/actions/hvac-start"),
]
# a JWT that expires in 2100 (its signature is never checked)
JWT = "eyJhbGciOiAiSFMyNTYiLCAidHlwIjogIkpXVCJ9.eyJleHAiOiA0MTAyNDQ0ODAwfQ.c2ln"
FAKE_ANSWER = f"""\
path, ok = msg["req"]["path"], {{"errorCode": 0, "errorDetails": None, "regToken": None}}
if path.endswith("accounts.login"):
    good = "password=secret" in str(msg["payload"])
    answer = {{**ok, "sessionInfo": {{"cookieValue": "cookie"}}}} if good else {{**ok, "errorCode": 403042, "errorDetails": "invalid loginID or password"}}
elif path.endswith("accounts.getAccountInfo"):
    answer = {{**ok, "data": {{"personId": "person-1"}}}}
elif path.endswith("accounts.getJWT"):
    answer = {{**ok, "id_token": "{JWT}"}}
elif path.endswith("/persons/person-1"):
    answer = {{"accounts": [{{"accountId": "acc-1", "accountType": "MYRENAULT"}}]}}
elif path.endswith("/vehicles"):
    car = {{"vin": "{VIN}", "model": {{"code": "XCB1VE", "label": "MEGANE E-TECH"}}}}
    answer = {{"accountId": "acc-1", "vehicleLinks": [{{"vin": "{VIN}", "vehicleDetails": car}}]}}
elif msg["req"]["method"] == "POST":
    answer = {{"data": {{"type": "HvacStart", "id": "guid", "attributes": msg["payload"]["data"]["attributes"]}}}}
else:
    attributes = {{
        "battery-status": {{"batteryLevel": 72, "batteryAutonomy": 310, "plugStatus": 1, "chargingStatus": 1.0}},
        "cockpit": {{"totalMileage": 12345.6}},
        "hvac-status": {{"hvacStatus": "off", "externalTemperature": 6.0}},
        "location": {{"gpsLatitude": 45.75, "gpsLongitude": 4.85}},
    }}[path.rsplit("/", 1)[-1]]
    answer = {{"data": {{"type": "Car", "id": "{VIN}", "attributes": attributes}}}}
msg["payload"] = answer
return msg"""


def fake(name: str, dy: int = 120) -> tuple[dict[str, str], list[dict]]:
    """The Renault settings and the fake server of a check (routes of its own)."""
    root = f"/fake-{name}"
    return {"email": "me@example.com", "password": "secret", "base_url": BASE + root}, [
        *(
            n(f"ep{i}", "http-in", 230, dy + 50 * i, {"method": m, "url": root + p}, ["answer"])
            for i, (m, p) in enumerate(ROUTES)
        ),
        fn("answer", FAKE_ANSWER, ["resp"], 460, dy + 200),
        n("resp", "http-response", 690, dy + 200, {}, None),
    ]


def car(to: list[str], **config: Any) -> dict:
    node = n("car", "renault-car", 230, 0, {"name": "Mégane", "poll": 0, **config})
    node["wires"] = [to, to]
    return node


def caught(payload: Any, **config: Any) -> list[dict]:
    return [
        inject(payload, "car"),
        car([], **config),
        n("catch", "catch", 460, 60, {"scope": "selected nodes", "nodes": ["car"]}, ["check"]),
    ]


ERR = "shown = [m.get('error', {}).get('message', 'no error') for m in msgs]\n"
READ, PRECONDITION, BAD_PASSWORD, NO_CHARGE_STOP = (
    fake(s) for s in ("read", "ac-start", "bad-password", "charge-stop")
)

CHECKS = [
    Check(
        "car",
        "read",
        "An inject reads the state",
        [inject("null", "car"), car(["check"], **READ[0]), *READ[1]],
        "s = msgs[0]['payload'] if msgs else {}\nreturn len(msgs) == 1 and s['battery'] == 72 and s['range_km'] == 310 and s['charging'] and s['climate'] == 'off', msgs",
    ),
    Check(
        "car",
        "ac-start",
        "Pre-conditioning at 19 °C is sent",
        [inject({"action": "ac-start", "temperature": 19}, "car"), car(["check"], **PRECONDITION[0]), *PRECONDITION[1]],
        "p = msgs[0]['payload'] if msgs else {}\nreturn len(msgs) == 1 and p['action'] == 'ac-start' and p['result']['targetTemperature'] == 19, msgs",
    ),
    Check(
        "car",
        "bad-order",
        "A temperature out of range is an error",
        caught({"action": "ac-start", "temperature": 40}, base_url="http://127.0.0.1:9"),
        ERR + "return len(msgs) == 1 and '16 to 26' in shown[0], shown",
    ),
    Check(
        "car",
        "bad-password",
        "A refused password is an error",
        [*caught("null", **(BAD_PASSWORD[0] | {"password": "wrong"})), *BAD_PASSWORD[1]],
        ERR + "return len(msgs) == 1 and 'refused the email or the password' in shown[0], shown",
    ),
    Check(
        "car",
        "charge-stop",
        "An order the car does not take is an error",
        [*caught('"charge-stop"', **NO_CHARGE_STOP[0]), *NO_CHARGE_STOP[1]],
        ERR + "return len(msgs) == 1 and 'does not take charge-stop' in shown[0], shown",
    ),
]

CHECK_CODE = """\
import asyncio

LABEL = {label!r}
SETTLE = 3.0


def verdict(msgs):
{verdict}


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {{}}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {{shown!r}}"[:120])
    await send({{"payload": shown, "ok": ok, "topic": LABEL}})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
"""

SUMMARY_CODE = '''\
TOTAL = {total}


def on_message(msg, send):
    """Counts the results of the checks (one per Light of the Tests page)."""
    results = context.get("results", {{}})
    results[msg["topic"]] = bool(msg.get("ok"))
    context.set("results", results)
    failed = sorted(k for k, ok in results.items() if not ok)
    passed = sum(results.values())
    ok = passed == TOTAL
    text = f"{{passed}}/{{TOTAL}} passed"
    if failed:
        text += " — failed: " + ", ".join(failed)
    elif len(results) < TOTAL:
        text += f" — {{TOTAL - len(results)}} waiting"
    node.status("green" if ok else ("red" if failed else "blue"), text[:120])
    return {{"payload": text, "ok": ok, "topic": "All tests"}}
'''


def dump(path: Path, data: Any) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110))


def build() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    flows_dir = ROOT / "flows"
    flows_dir.mkdir(parents=True)
    layouts = [
        {"id": "renault-summary-light", "x": 0, "y": 0, "w": 3, "h": 1},
        {"id": "renault-summary-text", "x": 3, "y": 0, "w": 9, "h": 1},
    ]
    order = ["renault-summary"]
    for tab, title in TABS.items():
        (flows_dir / tab).mkdir()
        nodes = [n(f"{tab}-report", "link-out", 1380, -90, {"name": "to the summary", "channel": CHANNEL})]
        y = 0
        for c in [c for c in CHECKS if c.tab == tab]:
            base = f"{tab}-{c.slug}"
            label = f"{title} · {c.label}"
            check_id, light_id = f"{base}-check", f"{base}-light"
            local = {node["id"]: f"{base}-{node['id']}" for node in c.nodes} | {"check": check_id}
            for node in c.nodes:
                node = yaml.safe_load(yaml.safe_dump(node))  # a copy
                node["id"] = local[node["id"]]
                node["y"] += y
                node["wires"] = [[local[w] for w in out] for out in node["wires"]]
                if node["type"] == "catch":
                    node["config"]["nodes"] = [local[i] for i in node["config"]["nodes"]]
                nodes.append(node)
            (flows_dir / tab / f"{base}-check.py").write_text(
                CHECK_CODE.format(label=label, verdict=textwrap.indent(c.verdict, "    "))
            )
            code = {"$file": f"{tab}/{base}-check.py"}
            nodes.append(
                n(
                    check_id,
                    "function",
                    920,
                    y,
                    {"name": f"check: {c.label}", "code": code},
                    [light_id, f"{tab}-report"],
                )
            )
            nodes.append(
                n(light_id, "ui-light", 1150, y, {"name": c.label, "group": "Tests", "label": label, "property": "ok"})
            )
            i = len(layouts) - 2
            layouts.append({"id": light_id, "x": 3 * i % 12, "y": 1 + i // 4, "w": 3, "h": 1})
            y += 160
        dump(flows_dir / f"{tab}.yaml", {"id": tab, "label": title, "nodes": nodes})
        order.append(tab)

    (flows_dir / "renault-summary").mkdir()
    (flows_dir / "renault-summary" / "renault-summary-count.py").write_text(SUMMARY_CODE.format(total=len(CHECKS)))
    summary = [
        n("renault-summary-in", "link-in", 0, 0, {"name": "results", "channel": CHANNEL}, ["renault-summary-count"]),
        n(
            "renault-summary-count",
            "function",
            230,
            0,
            {"name": "count the results", "code": {"$file": "renault-summary/renault-summary-count.py"}},
            ["renault-summary-light", "renault-summary-text"],
        ),
        n(
            "renault-summary-light",
            "ui-light",
            460,
            0,
            {"name": "All tests", "group": "Tests", "label": "All tests", "property": "ok"},
        ),
        n("renault-summary-text", "ui-text", 460, 90, {"name": "Results", "group": "Tests", "label": "Results"}),
    ]
    dump(flows_dir / "renault-summary.yaml", {"id": "renault-summary", "label": "Summary", "nodes": summary})
    (ROOT / "dashboard.yaml").write_text(
        yaml.safe_dump({"pages": ["Tests"], "layouts": {"Tests": layouts}}, sort_keys=False)
    )
    (ROOT / "wirefly.yaml").write_text(yaml.safe_dump({"name": "renault-tests", "flows": order}, sort_keys=False))
    print(f"{len(CHECKS)} checks in {len(order)} tabs → {ROOT}")


if __name__ == "__main__":
    build()
