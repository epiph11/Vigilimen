# Vigilimen

An IT/OT convergence programme for a mining operation, built as an engineered system: a simulated plant on vendor-realistic industrial protocols, a full IEC 62443 assurance programme over it, and a three-cloud data and work-management architecture on top.

One engineer. Thirty sprints. A hard budget of **US$333**.

> **Nothing here is a production system and no facility described is real.** Every operating assumption is declared as an assumption rather than reported as a finding.

---

## Where to start

| If you want | Read |
|---|---|
| Why this exists and what it is for | [`docs/charter.md`](docs/charter.md) |
| What the architecture optimises for, and what that costs | [`docs/architecture/characteristics.md`](docs/architecture/characteristics.md) |
| Why the decisions were made the way they were | [`docs/adr/`](docs/adr/) |
| **Whether Australian critical-infrastructure law actually applies to a mine** | [`docs/adr/0006-regulatory-applicability.md`](docs/adr/0006-regulatory-applicability.md) |
| **Why an OT estate cannot reach Essential Eight ML2** | [`docs/compliance/e8-ml2-self-assessment.xlsx`](docs/compliance/e8-ml2-self-assessment.xlsx) |
| What an adversary could do at each trust boundary | [`docs/architecture/threat-model-v1.md`](docs/architecture/threat-model-v1.md) |
| The framework the programme is actually assessed against | [`docs/compliance/aescsf-orientation.md`](docs/compliance/aescsf-orientation.md) |
| **What each industrial protocol actually authenticates** (mostly: nothing) | [`docs/architecture/protocol-register.md`](docs/architecture/protocol-register.md) |
| The safety function, and the test that proves it is independent | [`plant/plc-safety/safety.st`](plant/plc-safety/safety.st) · [`scripts/ff06_safety_independence.py`](scripts/ff06_safety_independence.py) |
| **The worked IEC 62443-3-2 assessment** — ZCR 1–7, nine documents | [`docs/assessments/hydro-station/`](docs/assessments/hydro-station/) |
| **The FAT, SAT and cutover plans derived from it** | [`docs/validation/`](docs/validation/) |

---

## Decision record

| ADR | Decision | Status |
|---|---|---|
| [001](docs/adr/0001-multicloud-split.md) | Three clouds, split by verb — AWS senses, Azure acts, GCP learns | Accepted |
| [002](docs/adr/0002-modular-monolith.md) | Modular monolith for the enterprise plane, boundaries enforced in CI | Accepted |
| [003](docs/adr/0003-simulated-plant.md) | A simulated plant is the System under Consideration | Accepted |
| [004](docs/adr/0004-zero-idle-by-construction.md) | Cost control by construction, not by discipline | Accepted |
| [005](docs/adr/0005-ot-boundary-unidirectional.md) | The OT boundary is unidirectional by default | Accepted |
| [006](docs/adr/0006-regulatory-applicability.md) | **Mining is not a SOCI sector.** What applies, what does not, and why build to it anyway | Accepted |
| [007](docs/adr/0007-oidc-only-credentials.md) | Federated identity only — no static cloud credential exists (plant demo passwords: ADR-018) | Accepted |
| [008](docs/adr/0008-entra-as-identity-authority.md) | Entra ID is the identity authority for all three clouds; authorisation stays local | Accepted |
| [009](docs/adr/0009-compliance-framework-selection.md) | **Nominate AESCSF at SP-2.** Map IEC 62443 underneath. Essential Eight is a declared partial lens | Accepted |
| [010](docs/adr/0010-programme-time-is-brisbane.md) | Machine time is UTC; human time is Australia/Brisbane, which has no daylight saving | Accepted |
| [011](docs/adr/0011-safety-function-separation.md) | **The safety function is a separate controller** — own runtime, own I/O, own zone, no network input at all | Accepted |
| [012](docs/adr/0012-fuxa-scada.md) | FUXA for SCADA — **a licence decision, not a feature comparison** | Accepted |
| [013](docs/adr/0013-gateway-plc-modbus-link.md) | The gateway plays the field and drives PLC-CONV-001 over Modbus | Accepted — validated in Docker, 25 Oct |
| [014](docs/adr/0014-sis-unlinked-contactor-modelled.md) | SIS-CONV-001 stays unlinked; its contactor is modelled in the gateway | Accepted |
| [015](docs/adr/0015-openplc-v3-end-of-life.md) | OpenPLC Runtime v3 is end-of-life, and is used anyway | Accepted |
| [016](docs/adr/0016-fault-injection-tags.md) | Fault injection is part of the gateway's address space | Accepted |
| [017](docs/adr/0017-opcua-accounts-attribution-not-authorisation.md) | The OPC UA accounts differ in attribution, not authorisation | Accepted (known gap) |
| [018](docs/adr/0018-demo-credentials-scope.md) | Plant demo credentials, and what ADR-007 does and does not cover | Accepted |
| [019](docs/adr/0019-alarm-state-persistence.md) | Alarm state is stored in the historian, in the same transaction as its events | Accepted — validated in Docker, 25 Oct |
| [020](docs/adr/0020-edge-stack.md) | The edge is a separate service that publishes MQTT through a DMZ broker | Accepted |
| [021](docs/adr/0021-brokered-remote-access.md) | Vendor remote access is a brokered, recorded, time-boxed session, not a VPN | Accepted — built and proven in the lab, 16 Dec |
| [022](docs/adr/0022-diagramming-tools.md) | Diagramming tools: draw.io, Archi, Mermaid | Proposed |
| [023](docs/adr/0023-cell-firewall-and-read-only-supervisory-opcua.md) | A cell firewall and a read-only supervisory OPC UA server separate the cell from everything that only reads | Accepted |
| [024](docs/adr/0024-operator-command-service.md) | Operator commands go through a command service that authorises, audits and tracks them | Proposed |
| [025](docs/adr/0025-passive-first-discovery.md) | Discover OT assets from observed traffic first; no active scanning | Proposed |

---

## The three things this programme argues

**Zones come from consequence, not from network topology.** A partition drawn by redrawing the network diagram produces zones that match the switches you already have — which is a description of the past. The engineering workstation outranks the HMI because it can reprogram the machine while the HMI can only ask it politely.

**No security control may sit inside a protective function.** A control that can fail closed on a protection or safety function has made the plant less safe, not more. This is a hard constraint, carried from the architecture characteristics into the risk criteria into the requirements specification, and it is the direct lesson of TRITON.

**Cost control that depends on remembering will eventually not happen.** The persistent spine is local; real cloud is entered only inside a scripted apply → evidence → destroy window whose teardown runs in `if: always()`. US$3,708 naive becomes US$13–333 structural.

---

## Contributing

Every structural decision becomes an ADR before the code that implements it. The PR template asks whether one is needed, and the answer "no" is acceptable — the answer "I'll add it later" is not.

**Governance documents are capped at two pages.** The top risk at inception was over-engineering the docs, and the cut line is how it is managed.

---

## Fitness functions

An architecture characteristic that is only written down is an aspiration. These fail builds.

| | Enforces | State |
|---|---|---|
| **FF-01** | Governance docs ≤ 2 pages; an ADR is one decision | Running — **caught ADR-006 on its first run at 94 lines against an 80-line cap** |
| **FF-02** | Terraform formatted and valid | Runs in CI. Not yet run on my machine — see the note below |
| **FF-03** | No static credential shape in the tree, and every cloud login requests an OIDC token | Running |
| **FF-06** | **The safety function is independent of the control function** (ADR-011) | Running — 15 cases, most modelling an adversary who already owns the control PLC. Verified against four deliberate mutations |
| **FF-07** | **The alarm surface behaves as ISA-18.2 describes** — shelve, suppress and out-of-service all work, and all leave an actor | Running — 20 cases. Caught its own test: an assertion whose setup had never run |
| **FF-05** | Naming and tagging — **the tag is the teardown mechanism**, so a missing one means a resource that survives the window and bills | Running — caught a real gap on its first run, and the gap turned out to be in the check |
| **FF-13** | The never-create deny-list (ADR-004) | Running — 13 rules, 11 test cases |
| **FF-14** | Federation trust stays scoped to this repository (ADR-007) | Running — 9 checks across three clouds, each verified against a deliberately broken copy |
| **FF-21** | `safety.st` on disk matches the independence argument FF-06 makes about the model | Running — 10 properties, 8 mutations |
| **FF-22** | Compose topology: the SIS network has one member, ports on loopback, names resolvable | Running locally — 47 properties, 73 mutations (17 Dec) |
| **FF-23** | `conveyor.st` and the gateway agree on the PLC I/O contract (ADR-013) | Running locally — 12 properties, 9 mutations. Does not prove MatIEC compiles it |
| **FF-24** | The gateway drives the PLC over Modbus and fails safe (ADR-013) | Running locally against a **fake** OpenPLC — 22 cases |
| **FF-25** | A collector restart does not rewrite the alarm history (ADR-019) | Running locally — 19 cases |
| **FF-26** | The running stack end to end (alarm < 2 s, restart, append-only) | Run 25 Oct: embedded 7/7, PLC in the loop 6+2+2. Needs Docker, not in CI |
| **FF-27** | `conveyor.st`'s 42 A and 95 °C trips and fault-reset rule, in the real OpenPLC | Run 25 Oct: 13/13. Needs Docker, not in CI |
| **FF-04** | No OT container has an Internet route | Static check in CI. Live check on my machine, pass on 17 Dec with the jump host up: 10 OT containers and 5 internal networks unreachable. Needs Docker |
| **FF-20** | Images pinned by digest, with an SBOM and a scan | Static check in CI: 5 properties, 8 mutations (17 Dec). SBOM and scan of 11 images run on my host, not in CI |
| **FF-29** | A WAN loss loses no message and keeps order | 60 minutes on 17 Dec: 15 checks, 0 failed, 3338 messages, no gap, 0 duplicates. Needs Docker, not in CI |
| **FF-30** | Vendor access only by operator approval, recorded and terminable | 16 Dec: 39 checks, 0 failed, in the lab. Needs Docker, not in CI |

`python3 scripts/ff06_safety_independence.py` · `python3 scripts/ff07_alarm_state_model.py` · `python3 scripts/test_ff13.py` · `bash scripts/ff01_doc_cut_line.sh` · `bash scripts/ff03_no_static_credentials.sh` · `bash scripts/ff05_naming_and_tagging.sh` · `bash scripts/ff14_federation_scope.sh`

---

> **FF-02 runs in CI, not yet on my machine.** Its first CI run on 3 October found a `terraform fmt` defect; it has passed since run #14 (26 October). `terraform init` and `validate` have not been run locally. Nothing is called passing here unless I have seen it run.

---

## Status

Sprints 0 to 4 are closed. I am in Sprint 5 (edge, DMZ and brokered vendor access): the evidence for gate M1 is collected and released (see the latest release), and I have not yet declared the gate. Sprint 6 (passive network discovery) is next; its proposal is ADR-025.

Not yet proven: the three-month autonomy of the edge, the hardware factor of vendor access (policy only), and a first real evidence-window run in the three clouds, which needs cloud accounts.

> **The gateway-to-PLC Modbus link works in Docker** (25 Oct). It has been the compose default since 26 Oct (`VIGILIMEN_PLC_LINK`, default `modbus`); the embedded model stays available with `VIGILIMEN_PLC_LINK=off`.

### What this repository deliberately does not contain

The programme's own management artifacts — the sprint plan, the cost model, the
progress tracker and the author's working notes — are kept outside it. They describe
how the work is being scheduled and paid for, which is a different subject from the
engineering, and mixing the two makes both harder to read.

What is here is the system and the assurance case over it. Everything in the table
above can be read, run or falsified without reference to anything that is not in this
repository.

---

**Licence:** MIT — see [`LICENSE`](LICENSE), which also records the licences of the
container images this project composes and why FUXA was chosen over a more capable
alternative ([ADR-012](docs/adr/0012-fuxa-scada.md)).
