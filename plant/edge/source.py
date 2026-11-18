"""Where the edge reads from: opcua-sup, the read-only supervisory OPC UA server (ADR-020 point 1, ADR-023).

The edge is a second reader, next to the collector. It never reads the gateway, and it has no code path that writes
a node (opcua-sup has none that is writable either: read-only is a property of the address space).

Same three habits as the collector, for the same reasons:
  - the time is the SOURCE time of the DataValue (never the time of the read);
  - the quality is carried (192 Good, 64 Uncertain, 0 Bad), a Bad reading is data, not an exception;
  - the node objects are resolved once, not browsed at every cycle.

The OPC UA browse names are not the published tag names (`BeltSpeed_mps` on the wire is `Speed_mps` in the stream);
the map below is the ONLY place the translation happens, and reporter.TAGS must hold exactly its values.
"""

from __future__ import annotations

from datetime import datetime, timezone

URI = "urn:vigilimen:plant:conv001"
PATH = ("Enterprise", "PilbaraSite", "ProcessingArea", "ConveyingCell", "CONV001")

TAG_MAP = {                                # OPC UA browse name -> published tag
    "Running": "Running",
    "SafetyTripped": "SafetyTripped",
    "BeltSpeed_mps": "Speed_mps",
    "Load_tph": "Load_tph",
    "BearingTemp_C": "BearingTemp_C",
    "Vibration_mms": "Vibration_mms",
    "MotorCurrent_A": "Current_A",
}


def quality_of(status) -> int:
    """StatusCode severity (top two bits): 00 Good, 01 Uncertain, anything else Bad. Unknown is Bad, never Good."""
    if status is None:
        return 0
    try:
        v = int(status.value)
    except Exception:
        return 0
    return {0: 192, 1: 64}.get((v >> 30) & 0b11, 0)


def value_of(v):
    """Booleans stay booleans (the stream is JSON, the type is worth keeping); numbers become float; the rest is null."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    return None


def source_time(dv) -> datetime:
    ts = dv.SourceTimestamp or dv.ServerTimestamp or datetime.now(timezone.utc)
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts        # asyncua may return naive UTC


async def resolve(client) -> list[tuple[str, object]]:
    ns = await client.get_namespace_index(URI)
    root = client.nodes.objects
    for name in PATH:
        root = await root.get_child(f"{ns}:{name}")
    return [(tag, await root.get_child(f"{ns}:{browse}")) for browse, tag in TAG_MAP.items()]


async def read_all(nodes) -> list[tuple[str, object, int, datetime]]:
    """One cycle: (tag, value, quality, ts_src) for every tag. A Bad status is returned as data."""
    out = []
    for tag, node in nodes:
        dv = await node.read_data_value(raise_on_bad_status=False)
        out.append((tag, value_of(dv.Value.Value), quality_of(dv.StatusCode), source_time(dv)))
    return out
