import asyncio

LABEL = 'Car · Pre-conditioning at 19 °C is sent'
SETTLE = 3.0


def verdict(msgs):
    p = msgs[0]['payload'] if msgs else {}
    return len(msgs) == 1 and p['action'] == 'ac-start' and p['result']['targetTemperature'] == 19, msgs


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = context.get("msgs", [])
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {shown!r}"[:120])
    await send({"payload": shown, "ok": ok, "topic": LABEL})


def on_message(msg, send):
    msgs = context.get("msgs", []) + [msg]
    context.set("msgs", msgs)
    if len(msgs) == 1:
        context.set("task", asyncio.ensure_future(decide(send)))
