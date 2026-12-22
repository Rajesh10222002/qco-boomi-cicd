"""
One-off helper: list live components (processes, by default) in the Boomi
account, plus each process's latest package id, so the values needed for
the ci.yml / cd.yml workflow_dispatch forms (componentId, packageId) can be
looked up instead of hand-maintained anywhere.

Usage:
    python scripts/list_processes.py [--type process]

Needs BOOMI_ACCOUNT_ID / BOOMI_USERNAME / BOOMI_API_TOKEN set (see
boomi_client.py) — export them locally to run this by hand, or use the
"List Boomi Processes" GitHub Actions workflow (workflow_dispatch) to run it
against the repo secrets without ever putting the token in a terminal here.
"""

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from boomi_client import BoomiClient

_ENV_DIR = os.path.join(os.path.dirname(__file__), "..", "environments")
ENVIRONMENTS = ("dev", "prod")
MAX_PACKAGES = 50  # versions kept per process in the catalog (newest first)
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _package_entry(p):
    return {
        "packageId": p.get("packageId", ""),
        "packageVersion": p.get("packageVersion", ""),
        "componentVersion": str(p.get("componentVersion", "") or ""),
        "createdDate": p.get("createdDate", ""),
        "createdBy": p.get("createdBy", ""),
        "notes": (p.get("notes") or "")[:500],
    }


def sub_process_ids(client, component_id):
    """componentIds of the processes this process calls directly (processcall/@processId),
    in its current saved version. Empty list if the XML can't be read."""
    try:
        root = ET.fromstring(client.get_component_xml(component_id))
    except Exception as exc:
        print(f"Could not read sub-processes of {component_id}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return []
    ids = []
    for el in root.iter():
        if el.tag.split("}", 1)[-1] == "processcall":
            pid = el.attrib.get("processId", "")
            if _UUID.match(pid) and pid != component_id and pid not in ids:
                ids.append(pid)
    return ids


def _environment_id(environment):
    with open(os.path.join(_ENV_DIR, f"{environment}.json"), encoding="utf-8") as f:
        return json.load(f)["environment_id"]


LIVE_NOTES = {}
# {env: {componentId: [packageId, ...]}}: every package Boomi has a deployment
# record for in that environment, active or not (incl. deploys done by hand).
DEPLOYED = {}


def live_deployments(client):
    """{env: {componentId: DeployedPackage}} of what Boomi says is active in each
    environment, however it got there (incl. deploys done by hand in Boomi).
    An environment whose lookup fails is left out, not fatal. What happened per
    environment is kept in LIVE_NOTES for the job summary."""
    out = {}
    for env in ENVIRONMENTS:
        try:
            env_id = _environment_id(env)
            records = client.list_deployed_packages(env_id)
        except Exception as exc:
            LIVE_NOTES[env] = f"lookup failed: {type(exc).__name__}: {exc}"
            print(f"Could not read {env} deployments from Boomi: {type(exc).__name__}: {exc}", file=sys.stderr)
            continue
        active = {}
        history = DEPLOYED.setdefault(env, {})
        for r in records:
            cid, pid = r.get("componentId"), r.get("packageId")
            if cid and pid and pid not in history.setdefault(cid, []):
                history[cid].append(pid)
            if str(r.get("active", True)).lower() == "false":
                continue
            if cid and r.get("deployedDate", "") >= active.get(cid, {}).get("deployedDate", ""):
                active[cid] = r
        out[env] = active
        LIVE_NOTES[env] = (f"environment {env_id}: Boomi returned {len(records)} deployment record(s), "
                           f"{len(active)} active component(s), "
                           f"{sum(len(v) for v in history.values())} package(s) ever deployed")
        print(f"{env}: {LIVE_NOTES[env]}")
        for cid, r in active.items():
            print(f"  active in {env}: {cid} v{r.get('packageVersion')} {r.get('deployedDate')}")
    return out


def _live_entry(dep, packages=()):
    if not dep:
        return None
    entry = {k: dep.get(k, "") for k in ("packageId", "packageVersion", "deployedDate", "deployedBy")}
    # Which saved version of the process is inside the deployed package: from
    # the package list, else from the DeployedPackage record itself.
    cv = next((p["componentVersion"] for p in packages if p["packageId"] == entry["packageId"]), "")
    entry["componentVersion"] = cv or str(dep.get("componentVersion", "") or "")
    return entry


def _write_json(path, component_type, components, live=None):
    if not path:
        return
    live = live or {}
    rows = sorted(
        ({"name": c.get("name", ""), "componentId": c.get("componentId", ""),
          "latestPackageId": c.get("latestPackageId") or "",
          # The process as saved in Boomi right now (for "changed since Dev").
          "componentVersion": str(c.get("version", "") or ""),
          "modifiedDate": c.get("modifiedDate", ""),
          "modifiedBy": c.get("modifiedBy", ""),
          "packages": c.get("packages", []),
          "children": c.get("children", []),
          "live": {env: _live_entry(live[env].get(c.get("componentId")), c.get("packages", [])) for env in live},
          # Every package Boomi has a deployment record for, per environment
          # (current and earlier ones), so the app knows what "was in PD before".
          "deployed": {env: DEPLOYED.get(env, {}).get(c.get("componentId"), []) for env in live}}
         for c in components),
        key=lambda r: r["name"].lower(),
    )
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"type": component_type, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "components": rows}, f, indent=2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--type", default="process", help="Boomi component type to list (default: process)")
    parser.add_argument("--json-out", default="", help="also write the list as JSON (qco-boomi-ui's process picker)")
    parser.add_argument("--no-children", action="store_true",
                        help="skip reading each process's XML for the sub-processes it calls (one API call per process)")
    args = parser.parse_args()

    client = BoomiClient()
    components = client.query_components(component_type=args.type)
    show_packages = args.type == "process"

    if not components:
        print(f"No components of type '{args.type}' found in this account.")
        _write_json(args.json_out, args.type, [])
        return

    live = {}
    if show_packages:
        for c in components:
            try:
                pkgs = [_package_entry(p) for p in client.list_packages(c["componentId"], limit=MAX_PACKAGES)]
            except Exception as exc:
                print(f"Could not list packages of {c.get('name')}: {type(exc).__name__}: {exc}", file=sys.stderr)
                pkgs = []
            c["packages"] = pkgs
            c["latestPackageId"] = pkgs[0]["packageId"] if pkgs else None
            if not args.no_children:
                c["children"] = sub_process_ids(client, c["componentId"])
        live = live_deployments(client)

    _write_json(args.json_out, args.type, components, live)
    print(f"{len(components)} component(s) of type '{args.type}':\n")
    header = f"{'name':<40} {'componentId':<40}" + (" latestPackageId" if show_packages else "")
    print(header)
    for c in components:
        row = f"{c.get('name', ''):<40} {c.get('componentId', ''):<40}"
        if show_packages:
            row += f" {c.get('latestPackageId') or 'none yet'}"
        print(row)

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(f"## Boomi components (type={args.type})\n\n")
            if show_packages:
                def _v(env, cid):
                    d = live.get(env, {}).get(cid)
                    return f"{d.get('packageVersion') or '?'} ({d.get('deployedDate', '')})" if d else "—"
                f.write("| name | componentId | latestPackageId | live in Dev | live in PD |\n|---|---|---|---|---|\n")
                for c in components:
                    cid = c.get('componentId', '')
                    f.write(f"| {c.get('name', '')} | `{cid}` | "
                            f"`{c.get('latestPackageId') or 'none yet'}` | {_v('dev', cid)} | {_v('prod', cid)} |\n")
                f.write("\n**Live deployment lookup:**\n\n")
                for env in ENVIRONMENTS:
                    f.write(f"- {env}: {LIVE_NOTES.get(env, 'not run')}\n")
            else:
                f.write("| name | componentId |\n|---|---|\n")
                for c in components:
                    f.write(f"| {c.get('name', '')} | `{c.get('componentId', '')}` |\n")


if __name__ == "__main__":
    main()
