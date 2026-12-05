"""The edge's MQTT publisher: queue to broker, one acknowledgement per message (ADR-020 points 3, 4, 7).

The durable queue (durable_queue.py) is the authority. This class only copies what is in it to the broker and removes
a message from the queue when, and only when, the broker's PUBACK for THAT message arrives (paho 2.x, callback API
VERSION2: `on_publish` fires per message id, on the broker's acknowledgement, not when the bytes leave the socket).

  - QoS 1, fixed client id, persistent session (clean_session False): at-least-once. The consumer de-duplicates on
    (edge_id, seq).
  - Mutual TLS: the client presents its own certificate; the broker's ACL lets the identity `edge` WRITE vigilimen/v1/#
    and nothing else. The edge never subscribes: there is no subscribe() in this file.
  - At most `window` messages are unacknowledged at any time (the broker allows 20 in flight per client; the rest stay
    in the queue, on disk).
  - Messages are sent in seq order, and only while connected. paho keeps the unacknowledged ones in memory and re-sends
    them after a reconnect; a restart of the whole process replays everything still in the queue.

Nothing here decides WHAT to publish (reporter.py) or reads the plant (source.py).
"""

from __future__ import annotations

import os
import threading
import time

import paho.mqtt.client as mqtt


class Publisher:
    def __init__(self, queue, host: str, port: int, cert_dir: str, client_id: str = "edge", window: int = 50,
                 log=print):
        self.queue, self.window, self.log = queue, window, log
        # This lock guards three small sets and NOTHING ELSE. It is never held while paho is called: paho's network thread
        # holds its own mutex while it calls on_publish, and publish() takes that same mutex, so holding this lock across
        # publish() deadlocks both threads (found 19 Nov 2026, docs/runs/NOTES.md; FF-41 backlog stage).
        self._lock = threading.Lock()
        self._sent: set[int] = set()                 # seqs handed to paho and not yet acknowledged (the window counts these)
        self._inflight: dict[int, int] = {}          # mid -> seq, once publish() has returned the mid
        self._early: set[int] = set()                # mids whose ack arrived before the mid was registered
        self._stop = threading.Event()
        self.published = 0
        self.acked = 0
        self.connected_once = False
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, clean_session=False)
        self.client.tls_set(ca_certs=os.path.join(cert_dir, "ca.pem"), certfile=os.path.join(cert_dir, "client.pem"),
                            keyfile=os.path.join(cert_dir, "client.key"))
        self.client.reconnect_delay_set(min_delay=1, max_delay=5)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_publish = self._on_publish
        self.host, self.port = host, port
        self._thread = threading.Thread(target=self._pump, name="edge-pump", daemon=True)

    # -- hooks FF-41 can break on purpose -------------------------------------------------------------
    def _on_start(self) -> None:
        pass

    def _pending(self):
        return self.queue.peek(0, self.window * 2)       # seq order, oldest first

    def _after_send(self, seq: int) -> None:
        pass                                             # the queue is NOT touched here: only the broker's ack does that

    # -- life cycle -----------------------------------------------------------------------------------
    def start(self) -> None:
        self._on_start()
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(2)
        self.client.disconnect()
        self.client.loop_stop()

    def inflight(self) -> int:
        with self._lock:
            return len(self._sent)

    # -- callbacks (paho network thread) --------------------------------------------------------------
    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.log(f"broker refused the connection: {reason_code}")
            return
        self.connected_once = True
        self.log(f"connected to the broker (session present: {flags.session_present})")

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        self.log(f"disconnected from the broker ({reason_code}); the queue keeps everything")

    def _on_publish(self, client, userdata, mid, reason_code, properties):
        with self._lock:
            seq = self._inflight.pop(mid, None)
            if seq is None:
                self._early.add(mid)                 # the pump has not registered this mid yet: it will settle it
                return
        self._settle(seq)

    def _settle(self, seq: int) -> None:
        """The broker acknowledged this message: take it out of the queue (outside the lock), then out of the window."""
        if self.queue.ack(seq):
            self.acked += 1
        with self._lock:
            self._sent.discard(seq)

    # -- pump (own thread) ----------------------------------------------------------------------------
    def _pump(self) -> None:
        while not self._stop.is_set():
            if self.client.is_connected():
                self._send_pending()
            time.sleep(0.05)

    def _send_pending(self) -> None:
        for seq, topic, payload, _kind in self._pending():
            with self._lock:
                if len(self._sent) >= self.window:
                    return
                if seq in self._sent:
                    continue
                self._sent.add(seq)
            info = self.client.publish(topic, payload, qos=1)          # no lock held here
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                with self._lock:
                    self._sent.discard(seq)                            # not sent: it stays in the queue, we try again
                return
            with self._lock:
                early = info.mid in self._early
                if early:
                    self._early.discard(info.mid)
                else:
                    self._inflight[info.mid] = seq
            self.published += 1
            if early:
                self._settle(seq)
            self._after_send(seq)
