"""
Structural diff between two Boomi packages' underlying component
definitions — described in plain terms (element added/removed, attribute
changed from X to Y), not a raw line-by-line XML diff. Supplements the
version/packageId-level "diff" line describe_current.py/
resolve_current_package.py already build for the tracking issue.

Confirmed against a real account: PackagedComponent does expose a
componentVersion field, and Component GET does accept
"{componentId}~{version}" for a historical revision (see
BoomiClient.get_component_xml) — kept failing soft anyway (prints
`xml-diff-available=false` and a reason instead of raising) in case
either behaves differently on some other account.

Boomi returns component XML minified onto a single line, so a raw text
diff is useless (the whole document reads as "one line changed"). This
instead parses both documents and walks them together: child elements
are matched up by tag + an identifying attribute (name/id/key, in that
order) where one exists, or positionally within same-tag groups where it
doesn't, and differences are reported as plain-language bullets (e.g.
"shape 'map1' -> mapping: attribute 'toField' changed from 'dst.name' to
'dst.fullName'") rather than XML syntax. This describes the tree
structure generically — it doesn't know what a Boomi shape/connector
*means*, just what changed in the document.

--from-package-id is optional: omit it for a first-ever deploy (nothing
to diff against). --to-package-id is optional: omit it for ci.yml's
"pending build" case, where the new package doesn't exist yet — this then
diffs against the component's current (unpinned) live definition instead,
i.e. "what's about to be packaged."

On success, prints `xml-diff-available=true`, writes the change list to
--out, and appends it (truncated) to $GITHUB_STEP_SUMMARY if set. If
either document fails to parse as XML, falls back to a raw pretty-printed
line diff instead of the structural summary.

--json-out PATH also writes the result as JSON for qco-boomi-ui:
    {"available": true, "mode": "structural"|"raw", "from_label", "to_label",
     "changes": [{"kind": "added"|"removed"|"changed", "path", "detail", "text"}],
     "side_by_side": {"rows": [[kind, left_no, left_text, right_no, right_text], ...],
                      "from_lines", "to_lines", "collapsed"},
     "sub_processes": {"available", "changed", "truncated", "items": [{"component_id", "name",
                       "depth", "parent", "from_version", "to_version",
                       "status": "changed"|"unchanged"|"added"|"removed"|"unknown",
                       "reason", "changes", "side_by_side"}]}}
or {"available": false, "reason": "..."}.

side_by_side is a plain line diff of both documents, formatted one XML
element per line, for the app's two-column code view. kind is "=" (same),
"-" (only on the left), "+" (only on the right), "~" (line changed) or
"…" (a run of unchanged lines left out: [kind, count]). Unchanged runs are
only left out for very large documents (always, for sub-processes).

Sub-processes: every process the two versions call (processcall/@processId,
any depth up to 8, at most 40) is compared too, at the version each side
used — from the package manifest (PackagedComponentManifest, unverified),
else the sub-process's newest version saved before that package was built;
the "latest saved" side uses each sub-process's latest saved version.
A sub-process that can't be resolved is listed as "unknown" with a reason,
never failing the run. --no-sub-processes turns this off.

Usage:
    python scripts/diff_component_versions.py --component-id X --from-package-id A --to-package-id B
    python scripts/diff_component_versions.py --component-id X --from-package-id A   # to = current live XML
    python scripts/diff_component_versions.py --component-id X                        # first deploy, to = current live XML
"""

import argparse
import difflib
import json
import os
import re
import sys
import xml.dom.minidom
import xml.etree.ElementTree as ET

from boomi_client import BoomiApiError, BoomiClient

PREVIEW_LINES = 400
IDENTIFYING_ATTRS = ("name", "id", "key")
SIDE_BY_SIDE_FULL = 20000  # rows; above this, long unchanged runs are collapsed
SIDE_BY_SIDE_CONTEXT = 6

_PACKAGES = {}


def _package(client, component_id, package_id):
    """The PackagedComponent record for package_id (cached; one list call per component), or None."""
    if component_id not in _PACKAGES:
        _PACKAGES[component_id] = {p.get("packageId"): p for p in client.list_packages(component_id, limit=200)}
    return _PACKAGES[component_id].get(package_id)


def _component_version_for_package(client, component_id, package_id):
    p = _package(client, component_id, package_id)
    return p.get("componentVersion") if p else None


def _label(client, component_id, package_id, component_version):
    p = _package(client, component_id, package_id) or {}
    name = p.get("packageVersion") or f"package {package_id[:8]}"
    return f"{name} (saved version {component_version})"


def _side_by_side(from_xml, to_xml):
    a = _pretty(from_xml).splitlines() if from_xml.strip() else []
    b = _pretty(to_xml).splitlines() if to_xml.strip() else []
    rows = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            rows += [["=", i1 + k + 1, a[i1 + k], j1 + k + 1, b[j1 + k]] for k in range(i2 - i1)]
        elif op == "delete":
            rows += [["-", i + 1, a[i], None, None] for i in range(i1, i2)]
        elif op == "insert":
            rows += [["+", None, None, j + 1, b[j]] for j in range(j1, j2)]
        else:  # replace: pair lines up, the longer side runs on alone
            for k in range(max(i2 - i1, j2 - j1)):
                i, j = i1 + k, j1 + k
                left = [i + 1, a[i]] if i < i2 else [None, None]
                right = [j + 1, b[j]] if j < j2 else [None, None]
                kind = "~" if i < i2 and j < j2 else ("-" if i < i2 else "+")
                rows.append([kind, *left, *right])
    collapsed = len(rows) > SIDE_BY_SIDE_FULL
    if collapsed:
        rows = _collapse(rows, SIDE_BY_SIDE_CONTEXT)
    return {"rows": rows, "from_lines": len(a), "to_lines": len(b), "collapsed": collapsed}


def _collapse(rows, ctx):
    """Replace long runs of unchanged rows with ["…", count], keeping ctx rows next to each change."""
    out, i, n = [], 0, len(rows)
    while i < n:
        if rows[i][0] != "=":
            out.append(rows[i])
            i += 1
            continue
        j = i
        while j < n and rows[j][0] == "=":
            j += 1
        run = rows[i:j]
        head = ctx if i > 0 else 0   # lines after the previous change
        tail = ctx if j < n else 0   # lines before the next change
        if len(run) > head + tail + 1:
            out += run[:head]
            out.append(["…", len(run) - head - tail])
            out += run[len(run) - tail:]
        else:
            out += run
        i = j
    return out


def _strip_ns(tag):
    return tag.split("}", 1)[-1] if tag.startswith("{") else tag


def _identify(elem):
    """Short human label for one element, e.g. shape 'map1', or just its tag if it has no identifying attribute."""
    tag = _strip_ns(elem.tag)
    for key in IDENTIFYING_ATTRS:
        if key in elem.attrib:
            return f"{tag} '{elem.attrib[key]}'"
    return tag


def _child_key(elem):
    """Key used to match a child between the two trees, or None if it has no identifying attribute (matched positionally instead)."""
    for key in IDENTIFYING_ATTRS:
        if key in elem.attrib:
            return (_strip_ns(elem.tag), key, elem.attrib[key])
    return None


def _attrs_str(elem):
    """All of an element's attributes, compact and readable, for context on what an added/removed node actually was."""
    if not elem.attrib:
        return ""
    return ", ".join(f"{k}='{v}'" for k, v in elem.attrib.items())


def _diff_elements(from_el, to_el, path, changes):
    from_attrs = from_el.attrib if from_el is not None else {}
    to_attrs = to_el.attrib if to_el is not None else {}
    for key in sorted(set(from_attrs) | set(to_attrs)):
        old, new = from_attrs.get(key), to_attrs.get(key)
        if old == new:
            continue
        if old is None:
            changes.append(f"{path}: attribute '{key}' added = '{new}'")
        elif new is None:
            changes.append(f"{path}: attribute '{key}' removed (was '{old}')")
        else:
            changes.append(f"{path}: attribute '{key}' changed from '{old}' to '{new}'")

    from_children = list(from_el) if from_el is not None else []
    to_children = list(to_el) if to_el is not None else []
    if not from_children and not to_children:
        old_text = (from_el.text or "").strip() if from_el is not None else ""
        new_text = (to_el.text or "").strip() if to_el is not None else ""
        if old_text != new_text and (old_text or new_text):
            changes.append(f"{path}: value changed from '{old_text}' to '{new_text}'")

    from_named, from_unnamed = {}, []
    for c in from_children:
        k = _child_key(c)
        if k:
            from_named[k] = c
        else:
            from_unnamed.append(c)

    to_named, to_unnamed = {}, []
    for c in to_children:
        k = _child_key(c)
        if k:
            to_named[k] = c
        else:
            to_unnamed.append(c)

    for k, c in from_named.items():
        if k not in to_named:
            attrs = _attrs_str(c)
            changes.append(f"{path} -> {_identify(c)}: removed" + (f" ({attrs})" if attrs else ""))
    for k, c in to_named.items():
        if k not in from_named:
            attrs = _attrs_str(c)
            changes.append(f"{path} -> {_identify(c)}: added" + (f" ({attrs})" if attrs else ""))
    for k in from_named:
        if k in to_named:
            _diff_elements(from_named[k], to_named[k], f"{path} -> {_identify(to_named[k])}", changes)

    from_by_tag, to_by_tag = {}, {}
    for c in from_unnamed:
        from_by_tag.setdefault(_strip_ns(c.tag), []).append(c)
    for c in to_unnamed:
        to_by_tag.setdefault(_strip_ns(c.tag), []).append(c)
    for tag in sorted(set(from_by_tag) | set(to_by_tag)):
        froms, tos = from_by_tag.get(tag, []), to_by_tag.get(tag, [])
        if len(froms) != len(tos):
            changes.append(f"{path}: number of <{tag}> elements changed from {len(froms)} to {len(tos)}")
        # Only disambiguate with an index when there's genuinely more than
        # one sibling of this tag — "process[0]" when there's only ever
        # one <process> is noise, not information.
        needs_index = len(froms) > 1 or len(tos) > 1
        for i in range(min(len(froms), len(tos))):
            child_path = f"{path} -> {tag}[{i}]" if needs_index else f"{path} -> {tag}"
            _diff_elements(froms[i], tos[i], child_path, changes)


def _structural_diff(from_xml, to_xml):
    """Returns a list of change bullets, or None if either document didn't parse as XML."""
    try:
        from_root = ET.fromstring(from_xml) if from_xml.strip() else None
        to_root = ET.fromstring(to_xml) if to_xml.strip() else None
    except ET.ParseError:
        return None
    if from_root is None and to_root is None:
        return []
    changes = []
    root_label = _identify(to_root if to_root is not None else from_root)
    _diff_elements(from_root, to_root, root_label, changes)
    return changes


def _pretty(xml_text):
    """Fallback: indent minified XML into one node per line for a line diff, if structural parsing fails."""
    if not xml_text.strip():
        return xml_text
    try:
        pretty = xml.dom.minidom.parseString(xml_text).toprettyxml(indent="  ")
    except Exception:
        return xml_text
    return "\n".join(line for line in pretty.splitlines() if line.strip()) + "\n"


SUB_MAX_DEPTH = 8
SUB_MAX_COUNT = 40
_UUID = re.compile(r"^[0-9a-fA-F-]{36}$")


def _called_ids(xml_text):
    """processcall/@processId of every sub-process a component calls, in document order."""
    try:
        root = ET.fromstring(xml_text) if xml_text.strip() else None
    except ET.ParseError:
        return []
    out = []
    for el in root.iter() if root is not None else []:
        pid = el.attrib.get("processId", "")
        if _strip_ns(el.tag) == "processcall" and _UUID.match(pid) and pid not in out:
            out.append(pid)
    return out


def _root_attr(xml_text, key):
    try:
        return ET.fromstring(xml_text).attrib.get(key, "") if xml_text.strip() else ""
    except ET.ParseError:
        return ""


class _Side:
    """Which saved version of a sub-process one side of the comparison used.

    A package side looks it up in the package manifest; if that's unavailable,
    it takes the sub-process's newest version saved before the parent's package
    was built. The "latest saved" side (package_id None) always means latest.
    """

    def __init__(self, client, parent_id, package_id):
        self.client, self.package_id = client, package_id
        self._manifest = None
        self._built = ((_package(client, parent_id, package_id) or {}).get("createdDate", "")
                       if package_id else "")

    def version(self, component_id):
        """(version or None for "latest", how it was found); raises LookupError if unknown."""
        if not self.package_id:
            return None, "latest"
        if self._manifest is None:
            try:
                self._manifest = self.client.get_package_manifest(self.package_id)
            except Exception as exc:  # unverified call: any failure just means "use the fallback"
                print(f"Package manifest unavailable for {self.package_id}: {exc}", file=sys.stderr)
                self._manifest = {}
        if component_id in self._manifest:
            return self._manifest[component_id], "package"
        if self._built:
            saved = [v for v in self.client.list_component_versions(component_id)
                     if (v.get("modifiedDate") or v.get("createdDate") or "") <= self._built]
            if saved:
                return str(saved[-1].get("version")), "saved before the package was built"
        raise LookupError("couldn't tell which version this package used")


def _sub_processes(client, root_id, from_side, to_side, from_xml, to_xml):
    """Compare every sub-process (any depth) between the two sides. Never raises."""
    items, seen = [], {root_id}
    queue = [(cid, 1, "", cid in _called_ids(from_xml) if from_side else False, cid in _called_ids(to_xml))
             for cid in dict.fromkeys(_called_ids(from_xml) + _called_ids(to_xml))]
    truncated = False
    while queue:
        cid, depth, parent, in_from, in_to = queue.pop(0)
        if cid in seen:
            continue
        if len(items) >= SUB_MAX_COUNT:
            truncated = True
            break
        seen.add(cid)
        item = {"component_id": cid, "name": "", "depth": depth, "parent": parent,
                "from_version": None, "to_version": None, "status": "unknown", "reason": "",
                "changes": [], "side_by_side": None}
        items.append(item)
        fx = tx = ""
        same = False
        try:
            if in_to:
                tv, _ = to_side.version(cid)
                tx = client.get_component_xml(cid, version=tv)
                item["to_version"] = tv or _root_attr(tx, "version") or None
            if in_from:
                fv, _ = from_side.version(cid)
                item["from_version"] = fv
                same = in_to and str(fv) == str(item["to_version"])
                fx = tx if same else client.get_component_xml(cid, version=fv)
            item["name"] = _root_attr(tx or fx, "name")
            if in_from and not in_to:
                item["status"] = "removed"
            elif in_to and not in_from:
                item["status"] = "added"
            elif same:
                item["status"] = "unchanged"
            else:
                changes = _structural_diff(fx, tx)
                item["changes"] = [_classify(c) for c in changes] if changes is not None else []
                item["status"] = "changed" if changes != [] else "unchanged"
                if item["status"] == "changed":
                    sbs = _side_by_side(fx, tx)
                    if not sbs["collapsed"]:
                        sbs["rows"], sbs["collapsed"] = _collapse(sbs["rows"], SIDE_BY_SIDE_CONTEXT), True
                    item["side_by_side"] = sbs
        except (LookupError, BoomiApiError) as exc:
            item["status"], item["reason"] = "unknown", str(exc)
        if depth < SUB_MAX_DEPTH:
            f_calls, t_calls = _called_ids(fx), _called_ids(tx)
            # Depth-first, so each sub-process is listed right under the one that calls it.
            queue[0:0] = [(k, depth + 1, item["name"] or cid, k in f_calls, k in t_calls)
                          for k in dict.fromkeys(f_calls + t_calls)]
    return {"available": True, "items": items, "truncated": truncated,
            "changed": sum(i["status"] in ("changed", "added", "removed") for i in items)}


def _sub_text(subs):
    lines = []
    for i in subs["items"]:
        name = i["name"] or i["component_id"]
        ver = f"{i['from_version'] or '-'} -> {i['to_version'] or '-'}"
        lines.append(f"{'  ' * (i['depth'] - 1)}- {name} ({ver}): {i['status']}"
                     + (f", {len(i['changes'])} change(s)" if i["status"] == "changed" else "")
                     + (f" — {i['reason']}" if i["reason"] else ""))
    return lines


_JSON_OUT = None
_LINE =re.compile(r"^(?P<path>.*?): (?P<detail>(?:attribute '|value changed|added|removed|number of ).*)$", re.S)


def _write_json(obj):
    if _JSON_OUT:
        with open(_JSON_OUT, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=2)


def _classify(line):
    """Split one structural-diff line into path / detail and an added/removed/changed kind."""
    m = _LINE.match(line)
    path, detail = (m.group("path"), m.group("detail")) if m else ("", line)
    if detail.startswith("added") or re.match(r"attribute '[^']*' added", detail):
        kind = "added"
    elif detail.startswith("removed") or re.match(r"attribute '[^']*' removed", detail):
        kind = "removed"
    else:
        kind = "changed"
    return {"kind": kind, "path": path, "detail": detail, "text": line}


def _fail(reason):
    print("xml-diff-available=false")
    print(reason, file=sys.stderr)
    _write_json({"available": False, "reason": reason})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--component-id", required=True)
    parser.add_argument("--from-package-id", default="")
    parser.add_argument("--to-package-id", default="")
    parser.add_argument("--out", default="component_diff.txt")
    parser.add_argument("--json-out", default="", help="also write the result as JSON (for qco-boomi-ui)")
    parser.add_argument("--no-sub-processes", action="store_true",
                        help="don't compare the sub-processes this process calls")
    args = parser.parse_args()
    global _JSON_OUT
    _JSON_OUT = args.json_out or None

    client = BoomiClient()

    from_label = "(nothing — first deploy)"
    from_xml = ""
    if args.from_package_id:
        from_version = _component_version_for_package(client, args.component_id, args.from_package_id)
        if from_version is None:
            _fail(
                f"Could not resolve a componentVersion for package {args.from_package_id} — "
                "PackagedComponent may not expose that field on this account."
            )
            return
        try:
            from_xml = client.get_component_xml(args.component_id, version=from_version)
        except BoomiApiError as exc:
            _fail(f"Fetching component XML for version {from_version} failed: {exc}")
            return
        from_label = _label(client, args.component_id, args.from_package_id, from_version)

    to_label = "latest saved version"
    if args.to_package_id:
        to_version = _component_version_for_package(client, args.component_id, args.to_package_id)
        if to_version is None:
            _fail(
                f"Could not resolve a componentVersion for package {args.to_package_id} — "
                "PackagedComponent may not expose that field on this account."
            )
            return
        to_label = _label(client, args.component_id, args.to_package_id, to_version)
    else:
        to_version = None

    try:
        to_xml = client.get_component_xml(args.component_id, version=to_version)
    except BoomiApiError as exc:
        _fail(f"Fetching component XML ({to_label}) failed: {exc}")
        return

    changes = _structural_diff(from_xml, to_xml)

    subs = {"available": False, "reason": "not requested"}
    if not args.no_sub_processes:
        try:
            subs = _sub_processes(client, args.component_id,
                                  _Side(client, args.component_id, args.from_package_id) if args.from_package_id else None,
                                  _Side(client, args.component_id, args.to_package_id or None), from_xml, to_xml)
        except Exception as exc:  # never let the sub-process part cost the main diff
            subs = {"available": False, "reason": f"Comparing sub-processes failed: {exc}"}
            print(subs["reason"], file=sys.stderr)
    sub_lines = _sub_text(subs) if subs.get("available") else []

    print("xml-diff-available=true")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    side_by_side = _side_by_side(from_xml, to_xml) if _JSON_OUT else None

    if changes is not None:
        _write_json({"available": True, "mode": "structural", "from_label": from_label, "to_label": to_label,
                     "changes": [_classify(c) for c in changes], "side_by_side": side_by_side,
                     "sub_processes": subs})
        with open(args.out, "w") as f:
            f.write(f"{from_label} -> {to_label}\n\n")
            if changes:
                f.write("\n".join(changes) + "\n")
            else:
                f.write("(no differences)\n")
            if sub_lines:
                f.write("\nSub-processes:\n" + "\n".join(sub_lines) + "\n")
        print(f"{len(changes)} change(s) written to {args.out}", file=sys.stderr)

        if summary_path:
            preview = changes[:PREVIEW_LINES]
            with open(summary_path, "a") as f:
                f.write(f"\n<details><summary>Process diff: {from_label} -> {to_label}</summary>\n\n")
                if not changes:
                    f.write("(no differences)\n")
                else:
                    for line in preview:
                        f.write(f"- {line}\n")
                    if len(changes) > len(preview):
                        f.write(f"\n... truncated, {len(changes) - len(preview)} more change(s) — see the {args.out} artifact\n")
                f.write("\n</details>\n")
                if sub_lines:
                    f.write(f"\n<details><summary>Sub-processes ({subs['changed']} changed)</summary>\n\n"
                            + "\n".join(sub_lines) + "\n\n</details>\n")
        return

    # Fallback: one or both documents didn't parse as XML — a raw pretty-printed line diff beats nothing.
    diff_lines = list(
        difflib.unified_diff(
            _pretty(from_xml).splitlines(keepends=True),
            _pretty(to_xml).splitlines(keepends=True),
            fromfile=from_label,
            tofile=to_label,
        )
    )
    with open(args.out, "w") as f:
        f.writelines(diff_lines)
    _write_json({"available": True, "mode": "raw", "from_label": from_label, "to_label": to_label,
                 "changes": [{"kind": "added" if l.startswith("+") else "removed", "path": "", "detail": l[1:].rstrip("\n"),
                              "text": l.rstrip("\n")}
                             for l in diff_lines[2:] if l[:1] in "+-"],
                 "side_by_side": side_by_side, "sub_processes": subs})
    print(f"Structural diff unavailable (XML didn't parse) — wrote a raw line diff to {args.out} instead", file=sys.stderr)

    if summary_path:
        preview = diff_lines[:PREVIEW_LINES]
        with open(summary_path, "a") as f:
            f.write(f"\n<details><summary>Component XML diff (raw — structural parse failed): {from_label} -> {to_label}</summary>\n\n")
            if not diff_lines:
                f.write("(no differences)\n")
            else:
                f.write("```diff\n")
                f.writelines(preview)
                if len(diff_lines) > len(preview):
                    f.write(f"\n... truncated, {len(diff_lines) - len(preview)} more line(s) — see the {args.out} artifact\n")
                f.write("```\n")
            f.write("\n</details>\n")


if __name__ == "__main__":
    main()
