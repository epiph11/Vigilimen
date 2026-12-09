# edge - opcua-sup (OPC UA, read-only) to the DMZ broker (MQTT, mutual TLS). ADR-020.
# Build context is plant/ , like the gateway and the collector.
#   docker compose build edge
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN useradd --create-home --uid 10004 edge
WORKDIR /opt/vigilimen
# paho-mqtt 2.2.0 (released 4 Nov 2026): callback API VERSION2, per-message acknowledgement (ADR-020 point 4).
RUN pip install --no-cache-dir --root-user-action=ignore "asyncua==1.1.5" "paho-mqtt==2.2.0"

COPY edge/edge.py          /opt/vigilimen/edge.py
COPY edge/healthcheck.py   /opt/vigilimen/healthcheck.py
COPY edge/message.py       /opt/vigilimen/message.py
COPY edge/durable_queue.py /opt/vigilimen/durable_queue.py
COPY edge/reporter.py      /opt/vigilimen/reporter.py
COPY edge/source.py        /opt/vigilimen/source.py
COPY edge/publisher.py     /opt/vigilimen/publisher.py
COPY pki/opcuapki.py       /opt/vigilimen/opcuapki.py

# /data is the named volume that holds the queue; created here so that it belongs to the edge user.
RUN mkdir /data && chown edge:edge /data
USER edge
ENV PYTHONUNBUFFERED=1

HEALTHCHECK --interval=15s --timeout=6s --start-period=20s --retries=3 \
  CMD ["python3", "healthcheck.py"]

CMD ["python3", "edge.py"]
