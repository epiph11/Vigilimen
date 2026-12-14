#!/usr/bin/env python3
"""
FF-22 — the compose file still draws the zones it claims to (ADR-011, ADR-013, ADR-014, ADR-023).

FF-21 reads safety.st. FF-06 reads the model. NEITHER reads docker-compose.yml,
which is where the safety controller's isolation from the control network is
actually decided. A one-line edit there (`networks: [net_control, net_safety]`
on the gateway, say, to "just reach the SIS") passes every other check in the
repository and removes the property ADR-011 exists for.

This check reads the compose files MERGED, the way `docker compose -f a -f b`
would, so an opt-in override cannot quietly add a network either:

  1. net_safety exists, is `internal: true`, and has exactly ONE member:
     plc-safety, and plc-safety is a member of nothing else;
  2. net_control and net_supervisory are internal (ADR-020 Q1 = a); only plc-control, gateway
     and fw-cell are on net_control; only fw-cell, opcua-sup, scada, historian and collector
     are on net_supervisory;
  3. fw-cell is the only service on both net_control and net_supervisory (ADR-023): the
     gateway is on net_control ONLY, and opcua-sup on net_supervisory and net_edgelink (18 Nov 2026,
     dmz-target.md 7.7). The multi-homed set is {fw-cell, opcua-sup}, plus {edge, broker} in S5;
  3b. S5 topology B: net_edgelink (internal) holds opcua-sup and the edge only; net_dmz (internal) holds
     the edge and the broker only; net_hostleg (NOT internal, a lab artifice) holds the broker only; the
     edge is on exactly {net_edgelink, net_dmz} and the broker on exactly {net_dmz, net_hostleg}; the
     broker publishes TLS only, never 1883; the edge publishes nothing and does not forward. These
     checks run when the edge and the broker are in the compose file, and the self-test proves them
     on a target compose built from the design, so they are tested before the services exist;
  4. every published port is bound to 127.0.0.1 (Docker's default is 0.0.0.0);
  5. no service uses host networking, privileged mode, or links/extra_hosts that
     route around a network;
  6. nothing configured for the gateway, collector, scada, edge or broker names the safety controller;
  7. the service set is the expected nine, or those plus the broker, or plus the broker and the edge
     (S5 is built broker first, 18 Nov 2026; an edge without a broker is refused): a new container is a new decision.
     fw-cell is the only service that may add capabilities: exactly NET_ADMIN, SETUID and
     SETGID, after dropping ALL, with ip_forward 0 (it relays, it does not route);
  9. the compose default for the control function is the PLC link, not the embedded model (ADR-013);
  8. the gateway's Modbus host is a name Docker's DNS can resolve on net_control
     (a service name, container name or alias). A container's `hostname:` is NOT
     resolvable, so the original value, plc-conv-001, would have failed at
     run time with a DNS error that reads like a network fault.

It tests itself with mutations, like FF-21 and FF-23.

    python3 scripts/ff22_compose_topology.py
"""

from __future__ import annotations

import copy
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:                                    # pragma: no cover
    print("FF-22 needs PyYAML:  pip install pyyaml", file=sys.stderr)
    raise

PLANT = Path(__file__).resolve().parent.parent / "plant"
FILES = [PLANT / "docker-compose.yml", PLANT / "docker-compose.plcio.yml"]
EXPECTED = {"plc-control", "plc-safety", "gateway", "scada", "historian", "collector", "fw-cell", "opcua-sup", "pki-init"}
S5_SERVICES = {"edge", "broker", "jump", "jump-recorder"}
S5_MULTI = S5_SERVICES - {"jump-recorder"}          # the recorder has one network and is not a conduit component
SET_LABEL = "the service set is the expected nine, or those plus the broker, plus broker and edge, or plus broker, edge, jump and jump-recorder"
HARD = {"read_only": True, "cap_drop": ["ALL"], "security_opt": ["no-new-privileges:true"], "mem_limit": "128m", "pids_limit": 64}
FWCELL_CAPS = {"NET_ADMIN", "SETUID", "SETGID"}
PASS, FAIL = "PASS", "FAIL"


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that REFUSES a duplicate key. PyYAML keeps the last one silently; Docker Compose rejects the file
    ("mapping key volumes already defined"), so a check on the silent result passes a file that does not start."""


def _no_dup(loader, node, deep=False):
    seen = set()
    for k, _ in node.value:
        key = loader.construct_object(k, deep=deep)
        if key in seen:
            raise SystemExit(f"FF-22: duplicate key {key!r} at line {k.start_mark.line + 1} of a compose file")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dup)


def nets(svc: dict) -> set[str]:
    n = svc.get("networks", [])
    return set(n if isinstance(n, list) else n.keys())


def merge(docs: list[dict]) -> dict:
    out = copy.deepcopy(docs[0])
    for d in docs[1:]:
        for name, svc in (d.get("services") or {}).items():
            base = out["services"].setdefault(name, {})
            for k, v in svc.items():
                if k == "networks":
                    base["networks"] = sorted(nets(base) | nets({"networks": v}))
                elif isinstance(v, dict) and isinstance(base.get(k), dict):
                    base[k] = {**base[k], **v}
                elif isinstance(v, list) and isinstance(base.get(k), list):
                    base[k] = base[k] + v
                else:
                    base[k] = v
        for k in ("networks", "volumes"):
            if d.get(k):
                out[k] = {**(out.get(k) or {}), **d[k]}
    return out


def evaluate(c: dict) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    def check(name: str, ok: bool, why: str) -> None:
        out.append((PASS if ok else FAIL, name, why))

    svcs, netdefs = c.get("services", {}), c.get("networks", {})
    members = lambda n: {s for s, v in svcs.items() if n in nets(v)}          # noqa: E731
    s5 = bool(S5_SERVICES & set(svcs))

    check("net_safety is internal", (netdefs.get("net_safety") or {}).get("internal") is True,
          "a non-internal bridge gives the SIS a route off the host")
    check("net_safety has exactly one member: plc-safety", members("net_safety") == {"plc-safety"},
          f"members: {sorted(members('net_safety'))}. A second container is a second path to the SIS")
    check("plc-safety is on no other network", nets(svcs.get("plc-safety", {})) == {"net_safety"},
          f"networks: {sorted(nets(svcs.get('plc-safety', {})))}")
    check("net_control is internal", (netdefs.get("net_control") or {}).get("internal") is True,
          "the control network has no route off the host; fw-cell is the only door")
    check("net_supervisory is internal (ADR-020 Q1 = a)", (netdefs.get("net_supervisory") or {}).get("internal") is True,
          "FF-04 reads 'no OT container has an Internet route'; a routable supervisory zone makes it false for SCADA, historian and collector")
    check("only plc-control, gateway and fw-cell are on net_control",
          members("net_control") == {"plc-control", "gateway", "fw-cell"},
          f"members: {sorted(members('net_control'))}")
    check("only fw-cell, opcua-sup, scada, historian and collector are on net_supervisory",
          members("net_supervisory") == {"fw-cell", "opcua-sup", "scada", "historian", "collector"},
          f"members: {sorted(members('net_supervisory'))}")
    check("the gateway is on net_control only (ADR-023)", nets(svcs.get("gateway", {})) == {"net_control"},
          f"networks: {sorted(nets(svcs.get('gateway', {})))}. A gateway on net_supervisory puts the readers back next to the controller")
    check("opcua-sup is on exactly net_supervisory and net_edgelink", nets(svcs.get("opcua-sup", {})) == {"net_supervisory", "net_edgelink"},
          f"networks: {sorted(nets(svcs.get('opcua-sup', {})))}. On net_control it would be a second path into the cell; without net_edgelink the edge has no way to read it")
    check("net_edgelink is internal", (netdefs.get("net_edgelink") or {}).get("internal") is True,
          "a routable edge link gives the edge, and opcua-sup, a route off the host")
    check("net_edgelink has exactly opcua-sup (and the edge once it exists)",
          members("net_edgelink") == {"opcua-sup"} | ({"edge"} if "edge" in svcs else set()),
          f"members: {sorted(members('net_edgelink'))}. Anything else here can talk to opcua-sup on every port")
    check("fw-cell is the only service on both net_control and net_supervisory",
          {s for s in svcs if {"net_control", "net_supervisory"} <= nets(svcs[s])} == {"fw-cell"},
          "a second bridge between zones is a second conduit nobody assessed")
    present5 = S5_MULTI & set(svcs)                 # S5 is built in steps: the broker first, then the edge
    multi_expected = {"fw-cell", "opcua-sup"} | present5 | ({"historian"} if "jump" in svcs or "net_remote_historian" in netdefs else set())
    check("the multi-homed set is exactly {fw-cell, opcua-sup}, plus the S5 services present (edge, broker, jump) and the historian (second leg)",
          {s for s in svcs if len(nets(svcs[s])) > 1} == multi_expected,
          f"multi-homed: {sorted(s for s in svcs if len(nets(svcs[s])) > 1)}; expected {sorted(multi_expected)}. Each one is a registered conduit component (jump and historian join it when S5 builds them: FF-22 is edited then)")

    check("the edge is never present without the broker", "edge" not in svcs or "broker" in svcs,
          f"edge present: {'edge' in svcs}, broker present: {'broker' in svcs}. An edge without a broker has nowhere to publish. The broker alone is allowed: S5 is built broker first (18 Nov 2026)")
    if s5:
        check("net_dmz is internal", (netdefs.get("net_dmz") or {}).get("internal") is True,
              "a routable DMZ gives the edge an Internet route and makes FF-04 false for an OT-side container")
        check("net_dmz has exactly the S5 services present (the edge, the broker, jump)", members("net_dmz") == present5,
              f"members: {sorted(members('net_dmz'))}. Nothing from the cell or the supervisory zone belongs here")
        check("net_hostleg is NOT internal and holds the broker, and jump when present (lab artifice)",
              (netdefs.get("net_hostleg") or {}).get("internal") is not True and members("net_hostleg") == {"broker"} | ({"jump"} if "jump" in svcs else set()),
              f"internal={(netdefs.get('net_hostleg') or {}).get('internal')} members: {sorted(members('net_hostleg'))}. Docker publishes a port only from a non-internal network; the edge must never be on it")
        check("the edge is on exactly net_edgelink and net_dmz", "edge" not in svcs or nets(svcs.get("edge", {})) == {"net_edgelink", "net_dmz"},
              f"networks: {sorted(nets(svcs.get('edge', {})))}. Not net_supervisory (it would see scada, historian, collector), never net_control or net_safety, never net_hostleg (an Internet route)")
        check("the broker is on exactly net_dmz and net_hostleg", "broker" not in svcs or nets(svcs.get("broker", {})) == {"net_dmz", "net_hostleg"},
              f"networks: {sorted(nets(svcs.get('broker', {})))}. The broker has no business in any OT network")
        check("no service is on net_dmz and an OT network",
              not any("net_dmz" in nets(v) and nets(v) & {"net_control", "net_safety", "net_supervisory"} for v in svcs.values()),
              "a service on the DMZ and an OT network is a bridge between them that nobody assessed")
        broker_ports = [str(p) for p in svcs.get("broker", {}).get("ports", [])]
        check("the broker publishes TLS only and never 1883",
              all(p.split("/")[0].split(":")[-1] == "8883" for p in broker_ports),
              f"ports: {broker_ports}. A plain-text MQTT port is an unauthenticated door to the topics")
        check("the broker runs as a non-root user (1883), so the image never needs to drop privileges",
              "broker" not in svcs or str(svcs["broker"].get("user", "")).split(":")[0] not in ("", "0", "root"),
              f"user={svcs.get('broker', {}).get('user')!r}. As root the image chowns and drops privileges, which needs CHOWN, SETUID and SETGID: the 18 Nov 2026 restart loop")
        check("the edge publishes no port and does not forward (ip_forward 0)",
              "edge" not in svcs or (not svcs.get("edge", {}).get("ports") and str((svcs.get("edge", {}).get("sysctls") or {}).get("net.ipv4.ip_forward")) == "0"),
              f"ports={svcs.get('edge', {}).get('ports')} sysctls={svcs.get('edge', {}).get('sysctls')}. The edge reads and republishes; it is not a router between its two networks")

    if "jump" in svcs or "net_remote_historian" in netdefs:
        jump = svcs.get("jump", {})
        check("net_remote_historian is internal", (netdefs.get("net_remote_historian") or {}).get("internal") is True,
              "a routable access segment gives the vendor session, and the historian, a route off the host")
        check("net_remote_historian has exactly two members: jump and historian", members("net_remote_historian") == {"jump", "historian"},
              f"members: {sorted(members('net_remote_historian'))}. One asset, one network (ADR-021 point 5): a third member is a second asset the vendor can reach")
        check("jump is on exactly net_dmz, net_hostleg, net_remote_historian and net_jump_rec", nets(jump) == {"net_dmz", "net_hostleg", "net_remote_historian", "net_jump_rec"},
              f"networks: {sorted(nets(jump))}. Never an OT network: jump reaches the historian and nothing else in OT (ADR-021, ADR-023)")
        check("the historian is on exactly net_supervisory and net_remote_historian", nets(svcs.get("historian", {})) == {"net_supervisory", "net_remote_historian"},
              f"networks: {sorted(nets(svcs.get('historian', {})))}. Its second leg is the access segment, not the DMZ")
        check("jump publishes exactly one port, on 127.0.0.1:12222", [str(p) for p in jump.get("ports", [])] == ["127.0.0.1:12222:2222"],
              f"ports: {jump.get('ports')}. The vendor's door is one loopback port; nothing else of jump is reachable from the host")
        check("jump does not forward (ip_forward 0): the Internet route of net_hostleg must not reach the historian",
              str((jump.get("sysctls") or {}).get("net.ipv4.ip_forward")) == "0",
              f"sysctls={jump.get('sysctls')}. A forwarding jump bridges the lab artifice and the access segment")
        check("jump runs as a non-root user", str(jump.get("user", "")).split(":")[0] not in ("", "0", "root"),
              f"user={jump.get('user')!r}. A vendor shell as root inside the DMZ is not a limit on anything")
        check("jump is off unless asked for (profile remote)", "remote" in (jump.get("profiles") or []),
              f"profiles={jump.get('profiles')}. `docker compose up` must not open vendor access on its own")

        rec = svcs.get("jump-recorder", {})
        check("net_jump_rec is internal", (netdefs.get("net_jump_rec") or {}).get("internal") is True,
              "a routable recording segment gives the recorder, and the recordings, a route off the host")
        check("net_jump_rec has exactly two members: jump and jump-recorder", members("net_jump_rec") == {"jump", "jump-recorder"},
              f"members: {sorted(members('net_jump_rec'))}. Anything else here can write to, or read the answers of, the recorder")
        check("jump-recorder is on net_jump_rec only, publishes nothing, runs as a non-root user other than jump's, and is off unless asked for",
              nets(rec) == {"net_jump_rec"} and not rec.get("ports") and str(rec.get("user", "")).split(":")[0] not in ("", "0", "root", str(jump.get("user", "")).split(":")[0])
              and "remote" in (rec.get("profiles") or []),
              f"networks={sorted(nets(rec))} ports={rec.get('ports')} user={rec.get('user')!r} profiles={rec.get('profiles')}. The recorder is the one part the vendor must not influence")
        vols = lambda svc: [str(v.get("source") if isinstance(v, dict) else str(v).split(":")[0]) for v in (svc.get("volumes") or [])]   # noqa: E731
        check("only jump-recorder mounts jump_recordings", [s for s, v in svcs.items() if "jump_recordings" in vols(v)] == ["jump-recorder"],
              f"mounted by: {[s for s, v in svcs.items() if 'jump_recordings' in vols(v)]}. A second mount is a second writer: the point of the recorder is that the vendor's side cannot touch the volume")

    bad_ports = []
    for s, v in svcs.items():
        for p in v.get("ports", []):
            if not str(p).startswith("127.0.0.1:"):
                bad_ports.append(f"{s}: {p}")
    check("every published port is bound to 127.0.0.1", not bad_ports,
          f"{bad_ports}. Docker publishes on 0.0.0.0 unless told otherwise")

    risky = [s for s, v in svcs.items()
             if (v.get("network_mode") and not (s == "pki-init" and v.get("network_mode") == "none"))
             or v.get("privileged") or v.get("links") or v.get("extra_hosts")
             or v.get("pid") == "host" or (v.get("cap_add") and s != "fw-cell")]
    check("no host networking, privileged mode, links, extra_hosts or added capabilities (except fw-cell's three)", not risky,
          f"{risky}. Each of these routes around the networks the file draws")
    fw = svcs.get("fw-cell", {})
    check("fw-cell drops ALL capabilities and adds exactly NET_ADMIN, SETUID, SETGID",
          set(fw.get("cap_drop", [])) == {"ALL"} and set(fw.get("cap_add", [])) == FWCELL_CAPS,
          f"cap_drop={fw.get('cap_drop')} cap_add={fw.get('cap_add')}. NET_ADMIN loads the rules; more than that is a reason to re-read ADR-023")
    check("fw-cell does not forward (ip_forward 0): it relays, it does not route",
          str((fw.get("sysctls") or {}).get("net.ipv4.ip_forward")) == "0",
          f"sysctls={fw.get('sysctls')}. A forwarding fw-cell would let Z2 reach Z1 without the relay's rules")

    leak = []
    for s in ("gateway", "collector", "scada", "edge", "broker"):
        blob = repr(svcs.get(s, {})).lower()
        if "plc-safety" in blob or "sis-conv" in blob or "net_safety" in blob:
            leak.append(s)
    check("nothing configured for gateway, collector, scada, edge or broker names the safety controller", not leak,
          f"{leak}. If it is named, someone intends to connect to it")

    gw_host = (svcs.get("gateway", {}).get("environment") or {}).get("VIGILIMEN_MODBUS_HOST")
    resolvable = set()
    for s, v in svcs.items():
        if "net_control" in nets(v):
            resolvable |= {s, v.get("container_name", s)}
            n = v.get("networks")
            if isinstance(n, dict):
                resolvable |= set((n.get("net_control") or {}).get("aliases", []))
    check("the gateway's Modbus host is resolvable by Docker DNS on net_control", gw_host in resolvable,
          f"VIGILIMEN_MODBUS_HOST={gw_host!r}; resolvable there: {sorted(resolvable)}. `hostname:` is not a DNS name")

    pki = svcs.get("pki-init", {})
    check("pki-init (the certificate generator) has no network at all and publishes nothing",
          pki.get("network_mode") == "none" and not pki.get("networks") and not pki.get("ports"),
          f"network_mode={pki.get('network_mode')!r} networks={pki.get('networks')!r}. It writes private keys: nothing may reach it or leave it")
    snake = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)*$")
    kebab = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
    odd_v = sorted(n for n in list(c.get("volumes") or {}) + list(c.get("networks") or {}) if not snake.match(n))
    check("volumes and networks are named in snake_case (docs/architecture/naming.md)", not odd_v,
          f"not snake_case: {odd_v}. One rule, so a name can be guessed: net_dmz, broker_data, pki_opcua")
    odd_s = sorted(n for n in svcs if not kebab.match(n))
    check("services are named in kebab-case (docs/architecture/naming.md)", not odd_s,
          f"not kebab-case: {odd_s}. Services, containers and folders use hyphens: opcua-sup, pki-init")
    soft = []
    for s5 in sorted(S5_SERVICES & set(svcs)):
        v = svcs[s5]
        miss = [k for k, ok in (("read_only", v.get("read_only") is True),
                                ("cap_drop ALL", set(v.get("cap_drop") or []) == {"ALL"}),
                                ("no-new-privileges", "no-new-privileges:true" in (v.get("security_opt") or [])),
                                ("mem_limit", bool(v.get("mem_limit"))), ("pids_limit", bool(v.get("pids_limit")))) if not ok]
        if miss:
            soft.append(f"{s5}: {', '.join(miss)}")
    check("the edge and the broker are hardened: read-only root, no capabilities, no new privileges, memory and process limits",
          not soft, f"missing: {soft}. These two sit on the boundary; the compose is the only place the hardening is written down")
    plc_mode = str((svcs.get("gateway", {}).get("environment") or {}).get("VIGILIMEN_PLC_LINK", ""))
    check("the compose default is the PLC link (embedded needs an explicit opt-out)",
          plc_mode.replace(" ", "") == "${VIGILIMEN_PLC_LINK:-modbus}",
          f"VIGILIMEN_PLC_LINK={plc_mode!r}. ADR-013: the PLC link is the default since 26 Oct 2026; a silent fall back to the embedded model would make every later check about a different plant")

    check(SET_LABEL,
          set(svcs) in (EXPECTED, EXPECTED | {"broker"}, EXPECTED | {"broker", "edge"}, EXPECTED | S5_SERVICES),
          f"unexpected: {sorted(set(svcs) - EXPECTED - S5_SERVICES)}; missing: {sorted(EXPECTED - set(svcs))}")
    return out


def s5_target(c: dict) -> dict:
    """The compose as ADR-020 point 8 (topology B) will draw it, built from the design when the real edge and
    broker are not in the file yet. It lets the S5 properties and their mutations be proved BEFORE the services
    exist. Once the real services are in the compose, they are used as they are."""
    d = copy.deepcopy(c)
    d.setdefault("networks", {})
    d["networks"].setdefault("net_edgelink", {"internal": True})
    d["networks"].setdefault("net_dmz", {"internal": True})
    d["networks"].setdefault("net_hostleg", {"internal": False})
    d["services"].setdefault("edge", {"image": "edge", "networks": ["net_edgelink", "net_dmz"],
                                      "sysctls": {"net.ipv4.ip_forward": "0"}, **HARD})
    d["services"].setdefault("broker", {"image": "mosquitto", "networks": ["net_dmz", "net_hostleg"],
                                        "ports": ["127.0.0.1:18883:8883"], **HARD})
    if "jump" not in d["services"]:
        d["networks"].setdefault("net_remote_historian", {"internal": True})
        h = d["services"]["historian"]
        h["networks"] = sorted(set(h.get("networks") or ["net_supervisory"]) | {"net_remote_historian"})
        d["networks"].setdefault("net_jump_rec", {"internal": True})
        d["services"].setdefault("jump-recorder", {"image": "rec", "profiles": ["remote"], "user": "10006:10006", "networks": ["net_jump_rec"], **HARD})
        d["services"]["jump"] = {"image": "jump", "profiles": ["remote"], "user": "10005:10005",
                                 "networks": ["net_dmz", "net_hostleg", "net_remote_historian", "net_jump_rec"],
                                 "ports": ["127.0.0.1:12222:2222"], "sysctls": {"net.ipv4.ip_forward": "0"}, **HARD}
    return d


def mutations(c: dict):
    def m(label, fn, must_fail):
        d = copy.deepcopy(c); fn(d); return label, d, must_fail
    return [
        m("gateway added to net_safety", lambda d: d["services"]["gateway"].__setitem__(
            "networks", d["services"]["gateway"]["networks"] + ["net_safety"]),
          "net_safety has exactly one member: plc-safety"),
        m("net_safety no longer internal", lambda d: d["networks"]["net_safety"].__setitem__("internal", False),
          "net_safety is internal"),
        m("plc-safety also on net_control", lambda d: d["services"]["plc-safety"].__setitem__(
            "networks", ["net_safety", "net_control"]),
          "plc-safety is on no other network"),
        m("a port bound to every interface", lambda d: d["services"]["plc-control"]["ports"].__setitem__(
            0, "8081:8080"),
          "every published port is bound to 127.0.0.1"),
        m("pki-init gets a network", lambda d: d["services"]["pki-init"].pop("network_mode"),
          "pki-init (the certificate generator) has no network at all and publishes nothing"),
        m("a volume named with a hyphen", lambda d: d["volumes"].__setitem__("pki-mqtt", None),
          "volumes and networks are named in snake_case (docs/architecture/naming.md)"),
        m("a service named with an underscore", lambda d: d["services"].__setitem__("opcua_sup", d["services"]["opcua-sup"]),
          "services are named in kebab-case (docs/architecture/naming.md)"),
        m("plc-safety on host networking", lambda d: d["services"]["plc-safety"].__setitem__(
            "network_mode", "host"),
          "no host networking, privileged mode, links, extra_hosts or added capabilities (except fw-cell's three)"),
        m("collector told where the SIS is", lambda d: d["services"]["collector"]["environment"].__setitem__(
            "SIS_HOST", "sis-conv-001"),
          "nothing configured for gateway, collector, scada, edge or broker names the safety controller"),
        m("the gateway pointed at a hostname, not a service", lambda d: d["services"]["gateway"]["environment"].__setitem__(
            "VIGILIMEN_MODBUS_HOST", "plc-conv-001"),
          "the gateway's Modbus host is resolvable by Docker DNS on net_control"),
        m("the default silently falls back to the embedded model", lambda d: d["services"]["gateway"]["environment"].__setitem__(
            "VIGILIMEN_PLC_LINK", "${VIGILIMEN_PLC_LINK:-off}"),
          "the compose default is the PLC link (embedded needs an explicit opt-out)"),
        m("an unreviewed ninth container", lambda d: d["services"].__setitem__(
            "debug", {"image": "alpine", "networks": ["net_supervisory"]}),
          SET_LABEL),
        m("scada joins net_control", lambda d: d["services"]["scada"].__setitem__(
            "networks", ["net_supervisory", "net_control"]),
          "only plc-control, gateway and fw-cell are on net_control"),
        m("the gateway joins net_supervisory again", lambda d: d["services"]["gateway"].__setitem__(
            "networks", ["net_control", "net_supervisory"]),
          "the gateway is on net_control only (ADR-023)"),
        m("opcua-sup joins net_control", lambda d: d["services"]["opcua-sup"].__setitem__(
            "networks", ["net_supervisory", "net_edgelink", "net_control"]),
          "opcua-sup is on exactly net_supervisory and net_edgelink"),
        m("the collector joins net_control", lambda d: d["services"]["collector"].__setitem__(
            "networks", ["net_supervisory", "net_control"]),
          "only plc-control, gateway and fw-cell are on net_control"),
        m("net_supervisory no longer internal", lambda d: d["networks"]["net_supervisory"].__setitem__("internal", False),
          "net_supervisory is internal (ADR-020 Q1 = a)"),
        m("fw-cell removed", lambda d: d["services"].pop("fw-cell"),
          SET_LABEL),
        m("fw-cell gains a capability", lambda d: d["services"]["fw-cell"]["cap_add"].append("SYS_ADMIN"),
          "fw-cell drops ALL capabilities and adds exactly NET_ADMIN, SETUID, SETGID"),
        m("fw-cell forwards packets", lambda d: d["services"]["fw-cell"]["sysctls"].__setitem__("net.ipv4.ip_forward", "1"),
          "fw-cell does not forward (ip_forward 0): it relays, it does not route"),
        m("another service adds a capability", lambda d: d["services"]["opcua-sup"].__setitem__("cap_add", ["NET_ADMIN"]),
          "no host networking, privileged mode, links, extra_hosts or added capabilities (except fw-cell's three)"),
    ] + s5_mutations(s5_target(c))


def s5_mutations(t: dict):
    """Mutations of the S5 target compose (topology B). Each must be caught by its named property."""
    def m(label, fn, must_fail):
        d = copy.deepcopy(t); fn(d); return label, d, must_fail
    sv = lambda d, n: d["services"][n]                                               # noqa: E731
    add = lambda d, n, net: sv(d, n).__setitem__("networks", list(sv(d, n)["networks"]) + [net])   # noqa: E731
    HARDENED = "the edge and the broker are hardened: read-only root, no capabilities, no new privileges, memory and process limits"
    REC_RULE = "jump-recorder is on net_jump_rec only, publishes nothing, runs as a non-root user other than jump's, and is off unless asked for"
    JUMP_NETS = "jump is on exactly net_dmz, net_hostleg, net_remote_historian and net_jump_rec"
    EDGE_NETS, BROKER_NETS = "the edge is on exactly net_edgelink and net_dmz", "the broker is on exactly net_dmz and net_hostleg"
    return [
        m("S5: the edge joins net_supervisory (sees scada, historian, collector)", lambda d: add(d, "edge", "net_supervisory"), EDGE_NETS),
        m("S5: the edge joins net_control", lambda d: add(d, "edge", "net_control"), EDGE_NETS),
        m("S5: the edge joins net_safety", lambda d: add(d, "edge", "net_safety"), EDGE_NETS),
        m("S5: the edge joins net_hostleg (an Internet route)", lambda d: add(d, "edge", "net_hostleg"), EDGE_NETS),
        m("S5: the edge is moved off net_edgelink onto net_supervisory", lambda d: sv(d, "edge").__setitem__("networks", ["net_supervisory", "net_dmz"]), EDGE_NETS),
        m("S5: the broker joins net_supervisory", lambda d: add(d, "broker", "net_supervisory"), BROKER_NETS),
        m("S5: the broker joins net_edgelink", lambda d: add(d, "broker", "net_edgelink"), "net_edgelink has exactly opcua-sup (and the edge once it exists)"),
        m("S5: the collector joins net_edgelink", lambda d: add(d, "collector", "net_edgelink"), "net_edgelink has exactly opcua-sup (and the edge once it exists)"),
        m("S5: scada joins net_dmz", lambda d: add(d, "scada", "net_dmz"), "net_dmz has exactly the S5 services present (the edge, the broker, jump)"),
        m("S5: the gateway joins net_dmz", lambda d: sv(d, "gateway").__setitem__("networks", ["net_control", "net_dmz"]), "net_dmz has exactly the S5 services present (the edge, the broker, jump)"),
        m("S5: a service on net_dmz and net_supervisory", lambda d: sv(d, "collector").__setitem__("networks", ["net_supervisory", "net_dmz"]), "no service is on net_dmz and an OT network"),
        m("S5: net_dmz no longer internal", lambda d: d["networks"]["net_dmz"].__setitem__("internal", False), "net_dmz is internal"),
        m("S5: net_edgelink no longer internal", lambda d: d["networks"]["net_edgelink"].__setitem__("internal", False), "net_edgelink is internal"),
        m("S5: net_hostleg made internal (Docker would ignore the broker's port)", lambda d: d["networks"]["net_hostleg"].__setitem__("internal", True),
          "net_hostleg is NOT internal and holds the broker, and jump when present (lab artifice)"),
        m("S5: the broker publishes plain MQTT on 1883", lambda d: sv(d, "broker").__setitem__("ports", ["127.0.0.1:18883:8883", "127.0.0.1:1883:1883"]),
          "the broker publishes TLS only and never 1883"),
        m("S5: the broker's TLS port bound to every interface", lambda d: sv(d, "broker").__setitem__("ports", ["18883:8883"]),
          "every published port is bound to 127.0.0.1"),
        m("S5: the edge publishes a port", lambda d: sv(d, "edge").__setitem__("ports", ["127.0.0.1:19999:9999"]),
          "the edge publishes no port and does not forward (ip_forward 0)"),
        m("S5: the edge forwards packets", lambda d: sv(d, "edge").__setitem__("sysctls", {"net.ipv4.ip_forward": "1"}),
          "the edge publishes no port and does not forward (ip_forward 0)"),
        m("S5: the edge does not set ip_forward", lambda d: sv(d, "edge").pop("sysctls"),
          "the edge publishes no port and does not forward (ip_forward 0)"),
        m("S5: the broker runs as root (no user:)", lambda d: sv(d, "broker").pop("user", None), "the broker runs as a non-root user (1883), so the image never needs to drop privileges"),
        m("S5: the edge alone, without the broker", lambda d: d["services"].pop("broker"), "the edge is never present without the broker"),
        m("S5: the edge told where the SIS is", lambda d: sv(d, "edge").__setitem__("environment", {"SIS_HOST": "sis-conv-001"}),
          "nothing configured for gateway, collector, scada, edge or broker names the safety controller"),
        m("S5: the edge gets a capability", lambda d: sv(d, "edge").__setitem__("cap_add", ["NET_ADMIN"]),
          "no host networking, privileged mode, links, extra_hosts or added capabilities (except fw-cell's three)"),
        m("S5: the edge has a writable root filesystem", lambda d: sv(d, "edge").pop("read_only"), HARDENED),
        m("S5: the edge keeps its capabilities", lambda d: sv(d, "edge").pop("cap_drop"), HARDENED),
        m("S5: the broker can gain privileges", lambda d: sv(d, "broker").pop("security_opt"), HARDENED),
        m("S5: the broker has no memory limit", lambda d: sv(d, "broker").pop("mem_limit"), HARDENED),
        m("S5: opcua-sup drops its edge link", lambda d: sv(d, "opcua-sup").__setitem__("networks", ["net_supervisory"]),
          "opcua-sup is on exactly net_supervisory and net_edgelink"),
        m("S5: jump joins net_supervisory (it reaches scada, collector, opcua-sup)", lambda d: add(d, "jump", "net_supervisory"), JUMP_NETS),
        m("S5: jump joins net_control", lambda d: add(d, "jump", "net_control"), JUMP_NETS),
        m("S5: jump joins net_safety", lambda d: add(d, "jump", "net_safety"), JUMP_NETS),
        m("S5: jump joins net_edgelink", lambda d: add(d, "jump", "net_edgelink"), JUMP_NETS),
        m("S5: jump loses net_hostleg (Docker would drop its port)", lambda d: sv(d, "jump").__setitem__("networks", ["net_dmz", "net_remote_historian", "net_jump_rec"]), JUMP_NETS),
        m("S5: a second asset joins the access segment", lambda d: add(d, "collector", "net_remote_historian"), "net_remote_historian has exactly two members: jump and historian"),
        m("S5: the access segment is routable", lambda d: d["networks"]["net_remote_historian"].__setitem__("internal", False), "net_remote_historian is internal"),
        m("S5: the historian joins the DMZ", lambda d: add(d, "historian", "net_dmz"), "the historian is on exactly net_supervisory and net_remote_historian"),
        m("S5: the historian loses its access leg", lambda d: sv(d, "historian").__setitem__("networks", ["net_supervisory"]), "the historian is on exactly net_supervisory and net_remote_historian"),
        m("S5: jump publishes a second port", lambda d: sv(d, "jump").__setitem__("ports", ["127.0.0.1:12222:2222", "127.0.0.1:15432:5432"]), "jump publishes exactly one port, on 127.0.0.1:12222"),
        m("S5: jump forwards packets", lambda d: sv(d, "jump").__setitem__("sysctls", {"net.ipv4.ip_forward": "1"}), "jump does not forward (ip_forward 0): the Internet route of net_hostleg must not reach the historian"),
        m("S5: jump runs as root", lambda d: sv(d, "jump").__setitem__("user", "0:0"), "jump runs as a non-root user"),
        m("S5: jump starts with the plant (no profile)", lambda d: sv(d, "jump").pop("profiles"), "jump is off unless asked for (profile remote)"),
        m("S5: jump has a writable root filesystem", lambda d: sv(d, "jump").pop("read_only"), HARDENED),
        m("S5: jump keeps its capabilities", lambda d: sv(d, "jump").pop("cap_drop"), HARDENED),
        m("S5: jump gains a capability", lambda d: sv(d, "jump").__setitem__("cap_add", ["NET_ADMIN"]), "no host networking, privileged mode, links, extra_hosts or added capabilities (except fw-cell's three)"),
        m("S5: a second asset joins the recording segment", lambda d: add(d, "collector", "net_jump_rec"), "net_jump_rec has exactly two members: jump and jump-recorder"),
        m("S5: the recording segment is routable", lambda d: d["networks"]["net_jump_rec"].__setitem__("internal", False), "net_jump_rec is internal"),
        m("S5: jump mounts the recordings volume", lambda d: sv(d, "jump").__setitem__("volumes", ["jump_recordings:/rec"]), "only jump-recorder mounts jump_recordings"),
        m("S5: the recorder publishes a port", lambda d: sv(d, "jump-recorder").__setitem__("ports", ["127.0.0.1:9000:9000"]), REC_RULE),
        m("S5: the recorder runs as jump's uid", lambda d: sv(d, "jump-recorder").__setitem__("user", "10005:10005"), REC_RULE),
        m("S5: the recorder is on the DMZ", lambda d: sv(d, "jump-recorder").__setitem__("networks", ["net_jump_rec", "net_dmz"]), REC_RULE),
        m("S5: the recorder keeps its capabilities", lambda d: sv(d, "jump-recorder").pop("cap_drop"), HARDENED),
        m("S5: an unreviewed twelfth container", lambda d: d["services"].__setitem__("debug", {"image": "alpine", "networks": ["net_dmz"]}),
          SET_LABEL),
    ]


def main() -> int:
    docs = [yaml.load(f.read_text(encoding="utf-8"), _StrictLoader) for f in FILES if f.exists()]
    merged = merge(docs)
    results = evaluate(merged)
    print(f"FF-22 — compose topology ({' + '.join(f.name for f in FILES if f.exists())})\n")
    width = max(len(n) for _, n, _ in results)
    for status, name, why in results:
        print(f"  {status}  {name.ljust(width)}")
        if status == FAIL:
            print(f"        why this case exists: {why}")
    program_failures = [r for r in results if r[0] == FAIL]

    target = evaluate(s5_target(merged))
    target_failures = [r for r in target if r[0] == FAIL]
    print(f"\n  S5 target compose (topology B, built from ADR-020 point 8): {len(target) - len(target_failures)}/{len(target)} properties hold")
    for status, name, why in target_failures:
        print(f"  {status}  {name}\n        why: {why}")

    print("\n  self-test — each mutation must be caught:")
    self_failures = 0
    for label, mutated, must_fail in mutations(merged):
        caught = any(s == FAIL and n == must_fail for s, n, _ in evaluate(mutated))
        print(f"  {PASS if caught else FAIL}  caught: {label}")
        self_failures += 0 if caught else 1

    n_mut = len(mutations(merged))
    print(f"\n{len(results)} properties, {len(program_failures)} failed; {n_mut} mutations, {self_failures} not caught")
    if program_failures or self_failures or target_failures:
        print("\nFF-22 FAIL — the compose files no longer draw the zones ADR-011 and ADR-013 describe.")
        return 1
    print("""
FF-22 pass.

What this proves: on paper, the SIS network has one member, the control network
has three (PLC, gateway, fw-cell), fw-cell is the only door between Z1 and Z2, and
nothing is published beyond loopback.
What it does not prove: that Docker enforces it. The live proof is the failed
connection from plc-control to the SIS's IP address (plant/tools/prove-isolation.ps1).""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
