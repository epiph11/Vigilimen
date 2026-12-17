# Naming rules

One rule per kind of thing, so that a name can be guessed. Checked by FF-22 for the compose file.

| Thing | Rule | Examples |
|---|---|---|
| Docker services, containers, folders under `plant/`, PowerShell scripts | `kebab-case` | `opcua-sup`, `pki-init`, `validate-broker.ps1` |
| Docker networks and volumes | `snake_case` | `net_dmz`, `broker_data`, `pki_opcua`, `pki_mqtt` |
| Python files | `snake_case` (a hyphen cannot be imported) | `opcuapki.py`, `mqttpki.py`, `durable_queue.py` |
| Fitness functions | `ffNN_topic.py` (or `.sh`), numbers never reused | `ff40_edge_source.py` |
| Test certificates, one per protocol | `<protocol>pki.py` and `pki_<protocol>` volume | `opcuapki.py` / `pki_opcua`, `mqttpki.py` / `pki_mqtt` |

Not covered by these rules (they are paths inside a container, not Docker names): `/pki` (OPC UA) and `/pki-mqtt` (MQTT).

Why two styles. Docker Compose accepts both, and the project already used hyphens for services and underscores for networks and volumes (`net_dmz`, `historian_data`). The rule keeps what exists, so no data volume has to be renamed. `historian_data` holds the database and must never change name for tidiness.

History is not rewritten. Old run logs (kept locally, not in the repository) and decision records keep the names they were written with; a renamed file gets one line in its record (ADR-023: `uasec.py` became `opcuapki.py` on 19 Nov 2026).
