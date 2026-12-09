# CONV-001 collector — OPC UA client, TimescaleDB writer.
#
#   docker compose build collector
#
# Build context is plant/ (like the gateway) so alarms/engine.py can be copied
# in. It still needs nothing from sim/ — it reads the plant over the wire like
# any other client, which is the property that makes it replaceable.

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN useradd --create-home --uid 10002 collector

WORKDIR /opt/vigilimen

RUN pip install --no-cache-dir --root-user-action=ignore \
        "asyncua==1.1.5" \
        "psycopg[binary]==3.2.3"

COPY historian/collector.py /opt/vigilimen/collector.py
COPY pki/opcuapki.py /opt/vigilimen/opcuapki.py
COPY alarms/engine.py /opt/vigilimen/engine.py
COPY alarms/store.py /opt/vigilimen/store.py

USER collector

# TZ is set to UTC in compose and the code stamps tz-aware UTC regardless.
# Both, deliberately: the environment variable is a convenience for anyone
# who exec's into the container, and the code does not trust it (ADR-010).
ENV PYTHONUNBUFFERED=1

# No EXPOSE. This container listens on nothing. It is a client at both ends,
# and a container with no listening socket is a container with no remotely
# reachable attack surface — worth noticing, because it is rare.

CMD ["python3", "collector.py"]
