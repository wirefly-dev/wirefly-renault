# Wirefly — Renault

A Renault electric car in a flow. **Renault car** reads the battery, the range, the plug, the charge, the
mileage, the climate and the position of the car, and sends it orders: start the charge, start or stop the
pre-conditioning. Use it to charge on a solar surplus, to warm the car up before you leave, or to put the
battery level on a dashboard.

It signs in with the My Renault account, through [renault-api](https://github.com/hacf-fr/renault-api), which
knows which of Renault's services each model uses (Mégane E-Tech, Zoe, Scenic E-Tech, R5, Twingo, Dacia
Spring…).

## Install

In Wirefly: **Manage palette** › **Install**, then either pick **Renault** in the catalogue, or choose *From git*
and give this repository's address, `https://github.com/wirefly-dev/wirefly-renault` (a path to a local clone
works too). Then **Preview**.

Wirefly reads `wirefly-pack.toml` and shows every check it made: the Wirefly version it needs (0.17 or later),
the node file, and the Python package it installs (`renault-api`). The node appears in the palette's **Home**
category.

## Node

### Renault car

![Renault car: read the state, warm up, charge on a solar surplus](docs/nodes/renault-car.png)

**Email** and **Password** are those of the My Renault app. Their defaults, `${RENAULT_EMAIL}` and
`${RENAULT_PASSWORD}`, read them from an **Env** node (secret rows) or Wirefly's environment, so they stay out
of the flow files. **Locale** is the account's language and country, `fr_FR` by default. **VIN** picks a car;
empty means the account's first car. **Poll every** reads the state every so many seconds: 900 (15 minutes) by
default, 0 for never. Renault limits how often an account may ask, so expect refusals below 5 minutes.

Renault may ask for a code sent by email the first time. The status says so; send `{"code": "123456"}` to the
node (an inject) to finish signing in. The node keeps the session in Wirefly's data folder, so a restart needs
neither the code nor the password, and it signs in again by itself when Renault forgets the session.

The input is an order:

- `"charge-start"`, `"charge-stop"`, `"ac-start"` (pre-conditioning at 21 °C) or `"ac-stop"`;
- `{"action": "ac-start", "temperature": 19}`, from 16 to 26 °C;
- `{"code": "123456"}`, the code Renault sent by email.

Anything else (`null` from an inject, for instance) only reads the state.

1. **state**: `{"vin", "battery" (%), "range_km", "plugged", "charging", "charge_power_kw", "time_to_full_min",
   "mileage_km", "climate" ("on"/"off"), "outside_temp", "latitude", "longitude", "updated"}`, with `null` where
   the car does not say. `msg.renault` holds Renault's readings. It goes out on a reading asked for, and on a
   poll when something changed.
2. **order**: `{"action", "result"}` once Renault has taken an order. The car does it within a minute or two;
   the node reads the state again a minute later.

The status under the node shows the state, `72 % · 310 km · charging`, green while it charges. What goes wrong
is the node's error, for a Catch node: a refused password, an unknown VIN, a temperature out of range, an order
the car does not take through Renault's API (a Mégane E-Tech has no `charge-stop` there, for instance). A
failed poll turns the status red until a reading works again.

## Example flows

`examples/renault.yaml` reads the state, warms the car up to 21 °C, takes the emailed code, and starts the
charge when the house sends more than 1500 W to the grid (the picture). Set `RENAULT_EMAIL` and
`RENAULT_PASSWORD` first, and wire your own grid export (the APsystems pack, a meter…) into the switch.

After installing the pack, copy it into the project's `flows/` folder and restart Wirefly:

```bash
cp examples/renault.yaml <project>/flows/
```

## Test flows

`examples/tests` is a Wirefly project that checks the node without a car: HTTP-in nodes of the same Wirefly
play Renault's servers, the sign-in and the car API of a Mégane E-Tech. It checks reading the state,
pre-conditioning at 19 °C, a temperature out of range, a refused password and an order the car does not take. It
needs no account. **All tests** turns green on the **Tests** page when the 5 checks pass, which takes a few
seconds.

```bash
cp -r examples/tests/{flows,dashboard.yaml,wirefly.yaml} <project>/   # an empty project: they replace its flows
```

## Development

```bash
uv sync                 # Wirefly (../wirefly/backend, editable), renault-api, pytest
uv run wirefly pack check   # the checks Manage palette runs before installing: https://wirefly.dev/nodes/pack-checks/
uv run ruff check . && uv run ruff format --check .   # lint, as the CI
uv run pytest
uv run python scripts/build_test_flows.py   # writes examples/tests again after a change of its checks
```

The tests never call Renault: `tests/fake_renault.py` answers like Renault's sign-in and car API, two-factor
codes and expired sessions included.

The CI (`.github/workflows/ci.yml`) runs ruff, `wirefly pack check --head` and the tests against the newest
Wirefly release. It runs on every push and every Monday. To test another Wirefly tag or branch, use Actions ›
CI › Run workflow.

The pack is the node file `wirefly-pack.toml` names, `renault_nodes.py`. `pyproject.toml`, `scripts/` and
`tests/` are for development only.
