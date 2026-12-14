#!/usr/bin/env python3
"""FF-04 - no OT container has an Internet route (ADR-020 point 8, ADR-023; delivery plan row "no OT egress").

    python3 scripts/ff04_ot_no_internet.py

STATIC HALF (this script, no Docker). Reads plant/docker-compose.yml and checks, for every service except the DMZ
services, the broker and jump (the DMZ is not OT):
  1. it names its networks, or has network_mode "none". A service with no `networks:` key joins Docker's `default`
     network, which is NOT internal: it has a route off the host. This is the easy mistake, and FF-22 does not look at it;
  2. every network it names is defined in the file, and is `internal: true` (no gateway, no route off the host);
  3. no network_mode other than "none" ("host" shares the PC's network; "bridge" is the routable default);
  4. the only non-internal network in the file is net_hostleg, and only the broker and jump (DMZ) are on it.
It then runs itself on deliberately broken copies (mutations): a mutation that is not caught means a rule is too weak.

WHAT IT DOES NOT SAY. The broker and jump have an Internet route in principle (jump added 9 Dec 2026, ADR-021): net_hostleg is an ordinary bridge, a LAB ARTIFICE so
that Docker can publish 127.0.0.1:18883 (Docker publishes a port only from a non-internal network). The broker is in the
DMZ, which FF-04 does not cover; the script prints that, and the M1 report must too. It also does not prove that Docker
enforces `internal: true`: the live half does (plant/tools/prove-no-egress.ps1, run by hand, needs Docker).
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yaml                                                    # noqa: E402
from ff22_compose_topology import _StrictLoader, nets          # noqa: E402  (strict loader: a duplicate key is refused)

COMPOSE = Path(__file__).resolve().parent.parent / "plant" / "docker-compose.yml"
DMZ_SERVICES = {"broker", "jump"}          # the DMZ is not OT: both are published on loopback through net_hostleg (lab artifice)
LEG = "net_hostleg"
PASS, FAIL = "PASS", "FAIL"


def evaluate(c: dict) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    def check(name: str, ok: bool, why: str) -> None:
        out.append((PASS if ok else FAIL, name, why))

    svcs, netdefs = c.get("services", {}), c.get("networks", {}) or {}
    ot = {n: s for n, s in svcs.items() if n not in DMZ_SERVICES}

    bad = sorted(n for n, s in ot.items() if not s.get("networks") and s.get("network_mode") != "none")
    check("every OT service names its networks (or network_mode none)", not bad,
          f"{bad}: no `networks:` key means Docker's default network, which is not internal and has a route off the host")

    mode = sorted(n for n, s in ot.items() if s.get("network_mode") not in (None, "none"))
    check("no OT service has a network_mode other than none", not mode,
          f"{mode}: host shares the PC's network; bridge is the routable default")

    undefined = sorted({(n, x) for n, s in ot.items() for x in nets(s) if x not in netdefs})
    check("every network an OT service names is defined", not undefined,
          f"{undefined}: an undefined name is a compose error at best, an implicit routable network at worst")

    routable = sorted({(n, x) for n, s in ot.items() for x in nets(s)
                       if x in netdefs and (netdefs[x] or {}).get("internal") is not True})
    check("every network an OT service is on is internal: true", not routable,
          f"{routable}: a non-internal bridge has a gateway to the outside")

    open_nets = sorted(k for k, v in netdefs.items() if (v or {}).get("internal") is not True)
    check(f"the only non-internal network is {LEG}", open_nets == [LEG],
          f"non-internal networks: {open_nets}. A new open network is a new route")

    on_leg = sorted(n for n, s in svcs.items() if LEG in nets(s))
    check(f"only the DMZ services (broker, jump) are on {LEG}, and the broker is one of them", set(on_leg) <= DMZ_SERVICES and "broker" in on_leg,
          f"members: {on_leg}. Anything else on {LEG} has a route off the host")
    return out


def mutations(c: dict):
    def m(label, fn, must_fail):
        d = copy.deepcopy(c)
        fn(d)
        return label, d, must_fail

    first_ot = next(n for n in c["services"] if n not in DMZ_SERVICES and c["services"][n].get("networks"))
    return [
        m("net_control made routable", lambda d: d["networks"]["net_control"].pop("internal", None),
          "every network an OT service is on is internal: true"),
        m("net_supervisory made routable (internal: false)", lambda d: d["networks"]["net_supervisory"].update(internal=False),
          "every network an OT service is on is internal: true"),
        m("an OT service with no networks key (Docker default network)", lambda d: d["services"][first_ot].pop("networks"),
          "every OT service names its networks (or network_mode none)"),
        m("gateway with network_mode host", lambda d: d["services"]["gateway"].update(network_mode="host"),
          "no OT service has a network_mode other than none"),
        m("edge added to net_hostleg", lambda d: d["services"]["edge"]["networks"].append(LEG),
          f"only the DMZ services (broker, jump) are on {LEG}, and the broker is one of them"),
        m("scada added to net_hostleg", lambda d: d["services"]["scada"]["networks"].append(LEG),
          f"only the DMZ services (broker, jump) are on {LEG}, and the broker is one of them"),
        m("the historian added to net_hostleg", lambda d: d["services"]["historian"]["networks"].append(LEG),
          f"only the DMZ services (broker, jump) are on {LEG}, and the broker is one of them"),
        m("a new routable network with a member", lambda d: (d["networks"].update(net_x={"driver": "bridge"}),
                                                              d["services"]["opcua-sup"]["networks"].append("net_x")),
          f"the only non-internal network is {LEG}"),
        m("an OT service on an undefined network", lambda d: d["services"]["scada"]["networks"].append("net_typo"),
          "every network an OT service names is defined"),
    ]


def main() -> int:
    c = yaml.load(COMPOSE.read_text(encoding="utf-8"), _StrictLoader)
    results = evaluate(c)
    print(f"FF-04 - no OT container has an Internet route (static; {COMPOSE.name})\n")
    width = max(len(n) for _, n, _ in results)
    for status, name, why in results:
        print(f"  {status}  {name.ljust(width)}")
        if status == FAIL:
            print(f"        why this case exists: {why}")
    failed = [r for r in results if r[0] == FAIL]

    print("\n  self-test - each mutation must be caught:")
    missed = 0
    muts = mutations(c)
    for label, mutated, must_fail in muts:
        caught = any(s == FAIL and n == must_fail for s, n, _ in evaluate(mutated))
        print(f"  {PASS if caught else FAIL}  caught: {label}")
        missed += 0 if caught else 1

    print(f"\n{len(results)} properties, {len(failed)} failed; {len(muts)} mutations, {missed} not caught")
    if failed or missed:
        print("\nFF-04 FAIL.")
        return 1
    print(f"""
FF-04 static pass.

What this proves: on paper, no OT service has a network that Docker would route off the host.
What it does NOT say: the DMZ services (broker, jump) sit on {LEG}, an ordinary bridge (lab artifice, ADR-020 point 8), so the DMZ
broker has an Internet route in principle; it is the DMZ, not OT. And it does not prove that Docker enforces
`internal: true`: run plant/tools/prove-no-egress.ps1 for the live half.""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
