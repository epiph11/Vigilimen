"""edge health check: the last whole OPC UA read must be recent.

Healthy means the edge is reading the plant (through opcua-sup) right now. It says nothing about the broker: a WAN cut
is not a fault of the edge, it is the situation the queue exists for. Exit 0 = healthy, 1 = not.
"""
import os
import sys
import time

FILE = os.environ.get("VIGILIMEN_EDGE_HEALTH", "/tmp/edge.health")
MAX_AGE_S = 10.0

try:
    age = time.time() - float(open(FILE).read())
except Exception as exc:                                  # noqa: BLE001
    print(f"healthcheck failed: no read yet ({type(exc).__name__})", file=sys.stderr)
    sys.exit(1)
if age > MAX_AGE_S:
    print(f"healthcheck failed: last OPC UA read {age:.0f} s ago", file=sys.stderr)
    sys.exit(1)
sys.exit(0)
