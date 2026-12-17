#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2024-2026 Espressif Systems (Shanghai) CO LTD
#
# SPDX-License-Identifier: Apache-2.0

"""
check_logical_ids.py

Fails the build when a CloudFormation resource still carries the logical ID CDK derived from its construct path, i.e. nobody called override_logical_id(stable_logical_id(...)) on it. A path-derived ID changes whenever the construct is moved or an ancestor is renamed, and CloudFormation then replaces the resource: a hard name conflict, a silent deletion when the create call is idempotent, or a new AWS-allocated id that consumers have cached.

Runs at synth time against the templates, no AWS. Each resource's aws:cdk:path metadata gives its construct path, from which CDK's own default logical ID is recomputed; a logical ID equal to that default was never overridden. Synth with CDK_CONTEXT_JSON='{"aws:cdk:enable-path-metadata": true}' (the CDK CLI sets it by itself) or every resource is reported as missing the metadata.

Every type is gated unless it is in EXEMPT_TYPES (no physical name, and a rename is harmless) or is a CDK-internal role, function or layer that carries no physical name. A new type is therefore gated until someone decides it is safe, which is the decision the rules ask for.

Resources that predate the gate are listed per stack in cdk_go/logical_id_baseline.json. A baselined ID is reported as a warning; an entry that no longer matches any resource is an error, because the construct it covered has moved and its resource is about to be replaced -- pin it and drop the entry. --write-baseline regenerates the file from the current templates.

Usage
    python3 scripts/check_logical_ids.py [cdk.out.example ...] [--write-baseline]

Defaults to every cdk.out.* directory in the repo root.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = _REPO_ROOT / "cdk_go" / "logical_id_baseline.json"

# No physical name, and CloudFormation can create the replacement before deleting the original without a conflict or a silent deletion.
EXEMPT_TYPES = frozenset({
    "AWS::IAM::Policy",
    "AWS::Lambda::Permission",
    "AWS::Lambda::EventSourceMapping",
    "AWS::EC2::Subnet",
    "AWS::EC2::RouteTable",
    "AWS::EC2::InternetGateway",
    "AWS::EC2::Route",
    "AWS::EC2::VPCGatewayAttachment",
    "AWS::EC2::SubnetRouteTableAssociation",
    "AWS::ApiGatewayV2::Integration",
    # CDK stack-root singletons keyed by a class-version hash, not by path.
    "Custom::LogRetention",
    "Custom::VpcRestrictDefaultSG",
})

# Without a physical name AWS allocates one per logical ID, so a rename cannot collide with the surviving resource. The same types WITH a name are gated.
NAMELESS_EXEMPT = {
    "AWS::IAM::Role": "RoleName",
    "AWS::Lambda::Function": "FunctionName",
    "AWS::Lambda::LayerVersion": "LayerName",
}

_NON_ALNUM = re.compile(r"[^A-Za-z0-9]")


def cdk_default_logical_id(components: list[str]) -> str:
    """CDK's makeUniqueId (aws-cdk-lib/core/lib/private/uniqueid.ts) over the path below the stack: ["Api", "Default", "users", "Resource"] -> "Apiusers" + 8 hex chars of md5("Api/users/Resource"), while a single component ["Table"] is "Table" with no hash."""
    components = [c for c in components if c != "Default"]
    if not components:
        return ""
    if len(components) == 1:
        candidate = _NON_ALNUM.sub("", components[0])
        if len(candidate) <= 255:
            return candidate
    digest = hashlib.md5("/".join(components).encode()).hexdigest()[:8].upper()
    deduped: list[str] = []
    for c in components:
        if not deduped or not deduped[-1].endswith(c):
            deduped.append(c)
    human = "".join(_NON_ALNUM.sub("", c) for c in deduped if c != "Resource")[:240]
    return human + digest


def is_gated(resource: dict) -> bool:
    rtype = resource.get("Type", "")
    if rtype in EXEMPT_TYPES:
        return False
    name_prop = NAMELESS_EXEMPT.get(rtype)
    if name_prop and not (resource.get("Properties") or {}).get(name_prop):
        return False
    return True


def unpinned_resources(template_path: Path) -> tuple[str, int, list[tuple[str, str, str]], list[str]]:
    """(stack, resource count, [(logical_id, type, path)] still on CDK's default ID, [logical ids lacking aws:cdk:path])."""
    stack = template_path.name[: -len(".template.json")]
    try:
        template = json.loads(template_path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        print(f"[ERROR] Could not read {template_path}: {e}")
        sys.exit(1)

    resources = template.get("Resources") or {}
    unpinned, no_path = [], []
    for logical_id, resource in resources.items():
        if not is_gated(resource):
            continue
        path = (resource.get("Metadata") or {}).get("aws:cdk:path")
        if not path:
            no_path.append(logical_id)
            continue
        # The first component is the stack's own id; every app here adds its stacks straight to the App.
        if logical_id == cdk_default_logical_id(path.split("/")[1:]):
            unpinned.append((logical_id, resource.get("Type", ""), path))
    return stack, len(resources), unpinned, no_path


def load_baseline() -> dict[str, list[str]]:
    if not BASELINE_PATH.exists():
        return {}
    return json.loads(BASELINE_PATH.read_text())


def write_baseline(found: dict[str, list[tuple[str, str, str]]]) -> None:
    baseline = {stack: sorted(lid for lid, _, _ in items) for stack, items in sorted(found.items()) if items}
    BASELINE_PATH.write_text(json.dumps(baseline, indent=2) + "\n")
    print(f"[INFO] Wrote {sum(len(v) for v in baseline.values())} entries to {BASELINE_PATH.relative_to(_REPO_ROOT)}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Fail on CDK resources whose logical ID is still path-derived.")
    ap.add_argument("out_dirs", nargs="*", type=Path, help="cdk.out directories to scan")
    ap.add_argument("--write-baseline", action="store_true", help=f"rewrite {BASELINE_PATH.relative_to(_REPO_ROOT)} from the current templates")
    args = ap.parse_args()

    out_dirs = args.out_dirs or sorted(_REPO_ROOT.glob("cdk.out.*"))
    templates = [t for d in out_dirs for t in sorted(d.glob("*.template.json"))]
    if not templates:
        print(f"[ERROR] No *.template.json found in: {', '.join(str(d) for d in out_dirs) or '(none)'}")
        print("[ERROR] Synthesize first, e.g. CDK_OUTDIR=cdk.out.example python3 cdk_go/gsi_infra/itests/example_stack/app.py")
        sys.exit(1)

    found: dict[str, list[tuple[str, str, str]]] = {}
    no_path: dict[str, list[str]] = {}
    resource_total = 0
    for template in templates:
        stack, count, unpinned, missing = unpinned_resources(template)
        found[stack] = unpinned
        if missing:
            no_path[stack] = missing
        resource_total += count

    if no_path:
        print("[ERROR] Resources without aws:cdk:path metadata, so their logical IDs cannot be checked:")
        for stack, ids in no_path.items():
            print(f"    {stack}: {len(ids)} resource(s), e.g. {ids[0]}")
        print('[ERROR] Synthesize with CDK_CONTEXT_JSON=\'{"aws:cdk:enable-path-metadata": true}\'.')
        sys.exit(1)

    if args.write_baseline:
        write_baseline(found)
        return

    baseline = load_baseline()
    new, stale, grandfathered = [], [], 0
    for stack, items in found.items():
        allowed = set(baseline.get(stack, []))
        present = {lid for lid, _, _ in items}
        stale += [(stack, lid) for lid in sorted(allowed - present)]
        for lid, rtype, path in items:
            if lid in allowed:
                grandfathered += 1
            else:
                new.append((stack, lid, rtype, path))
    # A stack missing from the scan is a deleted stack on a full run, but merely an unscanned one when directories were given.
    if not args.out_dirs:
        stale += [(stack, lid) for stack in sorted(set(baseline) - set(found)) for lid in baseline[stack]]

    print(f"[INFO] Scanned {len(templates)} template(s), {resource_total} resource(s); {grandfathered} baselined path-derived logical ID(s) remain.")

    if new:
        print()
        print(f"[ERROR] {len(new)} resource(s) carry a CDK path-derived logical ID. Moving or renaming the construct would make CloudFormation replace the resource.")
        print("[ERROR] Pin each one with override_logical_id(stable_logical_id(<Type>, <name>)), or add its type to EXEMPT_TYPES in scripts/check_logical_ids.py when it has no physical name and a rename is harmless:")
        for stack, lid, rtype, path in new:
            print(f"    {stack} > {lid} ({rtype})  path: {path}")

    if stale:
        print()
        print(f"[ERROR] {len(stale)} entr{'y' if len(stale) == 1 else 'ies'} in {BASELINE_PATH.relative_to(_REPO_ROOT)} no longer match{'es' if len(stale) == 1 else ''} any resource.")
        print("[ERROR] Its resource was pinned, moved or deleted. If it moved, CloudFormation would now replace it: pin it with stable_logical_id. Either way, drop the entry.")
        for stack, lid in stale:
            print(f"    {stack} > {lid}")

    if new or stale:
        sys.exit(1)

    print("[INFO] Every gated resource is either pinned or baselined.")


if __name__ == "__main__":
    main()
