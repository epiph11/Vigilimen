#!/usr/bin/env python3
"""FF-20 (static half) - every image the stack runs is pinned by digest, and every direct dependency by version.

    python3 scripts/ff20_image_pinning.py

Why. `python:3.12-slim` is a MOVING tag: the same Dockerfile built next month is a different image, and nothing in the
repository says so. A digest (`@sha256:...`) names one exact image. This is the "chain of supply" row of the S5 plan
(delivery plan row FF-20; ADR-020 point 2 for the broker).

Rules, over plant/*/Dockerfile and plant/docker-compose.yml:
  1. every `FROM <image>` is pinned by an `@sha256:<64 hex>` digest (a tag may stay beside it, for the reader);
  2. every compose `image:` is one of: a locally built image (its service has `build:`), pinned by digest, or listed in
     EXCEPTIONS below with its reason. A new unpinned image is a new decision, so a new line there, on purpose;
  3. every `pip install` pins each DIRECT package with `==`;
  4. every `npm install` pins each package with `@<version>`.
It then runs on deliberately broken copies (mutations): a mutation that is not caught means a rule is too weak.

WHAT THIS DOES NOT SAY (printed at the end, every time):
  - transitive pip/npm dependencies are not locked (no hashes, no lock file): the SBOM (tools/sbom-scan.ps1) records what was
    actually installed, it does not freeze it;
  - `apk add` in fw-cell is not pinned to package versions (Alpine removes old versions from its mirrors);
  - a digest proves WHICH image, not that the image is free of vulnerabilities: that is the scan;
  - nothing here checks the digest against a registry: a typo'd digest fails at build time, not here.
"""

from __future__ import annotations

import copy
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yaml                                                    # noqa: E402
from ff22_compose_topology import _StrictLoader                # noqa: E402

PLANT = Path(__file__).resolve().parent.parent / "plant"
DIGEST = re.compile(r"@sha256:[0-9a-f]{64}\b")
PIP_OK = re.compile(r"^[A-Za-z0-9_.\-]+(\[[A-Za-z0-9_,.\-]+\])?==[A-Za-z0-9_.!+\-]+$")
NPM_OK = re.compile(r"^(@[A-Za-z0-9_.\-]+/)?[A-Za-z0-9_.\-]+@[0-9][A-Za-z0-9_.+\-]*$")
# Images allowed without a digest, each with its reason. Anything else unpinned and not built here fails.
EXCEPTIONS = {
    "openplc:v3": "built by hand from the archived OpenPLC v3 source (ADR-015); the repository holds no Dockerfile for it, "
                  "so this image cannot be rebuilt from the repository: a supply-chain gap, recorded, not hidden",
}
PASS, FAIL = "PASS", "FAIL"


def logical_lines(text: str) -> list[str]:
    """Dockerfile text with backslash continuations joined and comments dropped."""
    out, cur = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not cur and line.startswith("#"):
            continue
        if line.endswith("\\"):
            cur += line[:-1] + " "
            continue
        out.append((cur + line).strip())
        cur = ""
    if cur:
        out.append(cur.strip())
    return out


def tokens(cmd: str, after: str) -> list[str]:
    """Package arguments after `<after>` up to the next shell operator; options and shell words removed."""
    rest = cmd.split(after, 1)[1]
    rest = re.split(r"\s(?:&&|\|\||;|\|)\s|\s(?:&&|;)", " " + rest)[0]
    return [t.strip("\"'") for t in rest.split() if not t.startswith("-") and t.strip("\"'")]


def evaluate(dockerfiles: dict[str, str], compose: dict) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    def check(name: str, ok: bool, why: str) -> None:
        out.append((PASS if ok else FAIL, name, why))

    froms, pips, npms = [], [], []
    for path, text in dockerfiles.items():
        stages = set()
        for line in logical_lines(text):
            m = re.match(r"(?i)FROM\s+(\S+)(?:\s+AS\s+(\S+))?", line)
            if m:
                if m.group(1) not in stages:                         # a later FROM of an earlier stage is not an image
                    froms.append((path, m.group(1)))
                if m.group(2):
                    stages.add(m.group(2))
            if re.search(r"\bpip install\b", line):
                pips += [(path, t) for t in tokens(line, "pip install")]
            if re.search(r"\bnpm install\b", line):
                npms += [(path, t) for t in tokens(line, "npm install")]

    bad = sorted(f"{p}: {i}" for p, i in froms if not DIGEST.search(i))
    check("every Dockerfile FROM is pinned by digest", not bad and bool(froms),
          f"unpinned: {bad}" if froms else "no FROM found: the parser saw nothing")

    unpinned = []
    for name, svc in (compose.get("services") or {}).items():
        img = svc.get("image")
        if not img or "build" in svc or DIGEST.search(img) or img in EXCEPTIONS:
            continue
        unpinned.append(f"{name}: {img}")
    check("every compose image is built here, pinned by digest, or a listed exception", not unpinned,
          f"unpinned and not built here: {sorted(unpinned)}")

    stale = sorted(e for e in EXCEPTIONS if not any(s.get("image") == e for s in (compose.get("services") or {}).values()))
    check("every listed exception is still in use", not stale, f"{stale}: remove the line, the exception no longer exists")

    badp = sorted(f"{p}: {t}" for p, t in pips if not PIP_OK.match(t))
    check("every pip package is pinned with ==", not badp and bool(pips), f"unpinned: {badp}" if pips else "no pip install found")

    badn = sorted(f"{p}: {t}" for p, t in npms if not NPM_OK.match(t))
    check("every npm package is pinned with @version", not badn and bool(npms), f"unpinned: {badn}" if npms else "no npm install found")
    return out


FAKE = "@sha256:" + "0" * 64


def pinned_view(docker: dict[str, str], compose: dict) -> tuple[dict[str, str], dict]:
    """The same files with every unpinned FROM and registry image given a dummy digest, so that the mutations can be
    run (and must be caught) whether or not the real files are pinned yet."""
    d = {}
    for p, t in docker.items():
        d[p] = re.sub(r"(?im)^(FROM\s+)(\S+)", lambda m: m.group(0) if DIGEST.search(m.group(2)) else m.group(1) + m.group(2) + FAKE, t)
    c = copy.deepcopy(compose)
    for svc in (c.get("services") or {}).values():
        img = svc.get("image")
        if img and "build" not in svc and not DIGEST.search(img) and img not in EXCEPTIONS:
            svc["image"] = img + FAKE
    return d, c


def load() -> tuple[dict[str, str], dict]:
    docker = {p.relative_to(PLANT).as_posix(): p.read_text(encoding="utf-8") for p in sorted(PLANT.glob("*/Dockerfile"))}
    compose = yaml.load((PLANT / "docker-compose.yml").read_text(encoding="utf-8"), _StrictLoader)
    return docker, compose


def mutations(docker: dict[str, str], compose: dict):
    gw = "gateway/Dockerfile"
    def m(label, fn, must_fail):
        d, c = copy.deepcopy(docker), copy.deepcopy(compose)
        fn(d, c)
        return label, d, c, must_fail
    return [
        m("a FROM loses its digest", lambda d, c: d.__setitem__(gw, DIGEST.sub("", d[gw])), "every Dockerfile FROM is pinned by digest"),
        m("a FROM is a bare moving tag", lambda d, c: d.__setitem__("x/Dockerfile", "FROM python:latest\n"),
          "every Dockerfile FROM is pinned by digest"),
        m("a digest of the wrong length", lambda d, c: d.__setitem__(gw, re.sub(r"@sha256:[0-9a-f]{64}", "@sha256:abc123", d[gw])),
          "every Dockerfile FROM is pinned by digest"),
        m("a pip package without ==", lambda d, c: d.__setitem__(gw, d[gw].replace("asyncua==1.1.5", "asyncua")),
          "every pip package is pinned with =="),
        m("a pip package with >=", lambda d, c: d.__setitem__(gw, d[gw].replace("asyncua==1.1.5", "asyncua>=1.1.5")),
          "every pip package is pinned with =="),
        m("an npm package without a version", lambda d, c: d.__setitem__("scada/Dockerfile", re.sub(r"node-opcua@[0-9.]+", "node-opcua", d["scada/Dockerfile"])),
          "every npm package is pinned with @version"),
        m("a new unpinned registry image in the compose", lambda d, c: c["services"].__setitem__("x", {"image": "redis:7"}),
          "every compose image is built here, pinned by digest, or a listed exception"),
        m("a listed exception no longer used", lambda d, c: [s.__setitem__("image", "vigilimen-plant-x") for s in c["services"].values() if s.get("image") == "openplc:v3"],
          "every listed exception is still in use"),
    ]


def main() -> int:
    docker, compose = load()
    results = evaluate(docker, compose)
    print(f"FF-20 - images pinned by digest, direct dependencies pinned by version (static; {len(docker)} Dockerfiles + docker-compose.yml)\n")
    width = max(len(n) for _, n, _ in results)
    for status, name, why in results:
        print(f"  {status}  {name.ljust(width)}")
        if status == FAIL:
            print(f"        why this case exists / what is wrong: {why}")
    failed = [r for r in results if r[0] == FAIL]

    print("\n  self-test - each mutation must be caught (run on a view of the files where every unpinned image has a dummy digest):")
    missed = 0
    bd, bc = pinned_view(docker, compose)
    if any(x[0] == FAIL for x in evaluate(bd, bc)):
        print("  FAIL  the pinned view itself does not pass: the self-test cannot run")
        missed += 1
    muts = mutations(bd, bc)
    for label, d, c, must_fail in muts:
        caught = any(s == FAIL and n == must_fail for s, n, _ in evaluate(d, c))
        print(f"  {PASS if caught else FAIL}  caught: {label}")
        missed += 0 if caught else 1

    print(f"\n{len(results)} properties, {len(failed)} failed; {len(muts)} mutations, {missed} not caught")
    print("\nException in use: " + "; ".join(f"{k}: {v}" for k, v in EXCEPTIONS.items()))
    print("""Known gaps (FF-20 does NOT say): transitive pip/npm dependencies are not locked (the SBOM records them);
apk packages in fw-cell are not pinned; a digest names an image, it does not make it free of vulnerabilities (the scan);
no digest is checked against a registry here (a wrong one fails at build time).""")
    if failed or missed:
        print("\nFF-20 FAIL." + ("  To pin: tools\\resolve-digests.ps1, then python scripts\\pin_images.py." if failed else ""))
        return 1
    print("\nFF-20 static pass.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
