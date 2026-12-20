import asyncio

LABEL = 'Car · An inject reads the state'
SETTLE = 3.0


def verdict(msgs):
    s = msgs[0]['payload'] if msgs else {}
    return len(msgs) == 1 and s['battery'] == 72 and s['range_km'] == 310 and s['charging'] and s['climate'] == 'off', msgs


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {shown!r}"[:120])
    await send({"payload": shown, "ok": ok, "topic": LABEL})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
