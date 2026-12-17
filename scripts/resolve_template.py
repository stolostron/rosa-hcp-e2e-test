#!/usr/bin/env python3
"""Resolve which template file an OpenShift version uses.

Every OpenShift version has a directory under templates/versions/. A version
listed under `template_inherits` in templates/schemas/version-compatibility.yml
does not need its own copy of a file that is the same as its parent's: for any
file its own directory lacks, the lookup continues in the parent's directory, then
the parent's parent, and so on. A version that is NOT listed looks only in its own
directory, exactly as it always has.

Within each directory the order is unchanged: `<category>/<name>`, then
`features/<name>`. `templates/common/<name>` is the last resort for every version.

This is the only implementation of the rule. The Ansible resolver
(tasks/template_resolver.yml) runs this script, and the tests import it, so the
playbooks and the tests cannot resolve differently.

    scripts/resolve_template.py 5.1 rosa-controlplane-only --category features
    scripts/resolve_template.py 5.1 --list      # every template 5.1 can use, and where from
    scripts/resolve_template.py 5.1 rosa-role-config --category features --json
"""

import argparse
import json
import sys
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent.parent
COMPAT = "templates/schemas/version-compatibility.yml"


class TemplateNotFound(Exception):
    """No file matched anywhere in the lookup order."""


def version_key(version):
    """Numeric sort key: 4.9 < 4.22 < 5.0 < 5.1, never string order."""
    return tuple(int(part) for part in str(version).split("."))


def load_inherits(base=BASE):
    """The `template_inherits` map: version -> the version it falls back to."""
    compat = yaml.safe_load((Path(base) / COMPAT).read_text())
    return {str(k): str(v) for k, v in (compat.get("template_inherits") or {}).items()}


def chain(version, inherits):
    """The versions to look in, nearest first: [version, parent, grandparent, ...]."""
    version = str(version)
    seen = [version]
    while seen[-1] in inherits:
        parent = inherits[seen[-1]]
        if parent in seen:
            raise ValueError(
                f"template_inherits has a cycle: {' -> '.join(seen + [parent])}"
            )
        if version_key(parent) >= version_key(seen[-1]):
            raise ValueError(
                f"template_inherits: {seen[-1]} must inherit from an OLDER version, "
                f"not {parent}"
            )
        seen.append(parent)
    return seen


def candidates(version, name, category="cluster-configs", extension=".yaml.j2",
               base=BASE, inherits=None):
    """Every place to look, in order, as (path, source, version)."""
    base = Path(base)
    inherits = load_inherits(base) if inherits is None else inherits
    out = []
    for v in chain(version, inherits):
        root = base / "templates" / "versions" / v
        out.append((root / category / f"{name}{extension}", "version-specific", v))
        # With category "features" this is the same path; do not look (or report) twice.
        if category != "features":
            out.append((root / "features" / f"{name}{extension}", "feature-specific", v))
    out.append((base / "templates" / "common" / f"{name}{extension}", "common", None))
    return out


def resolve(version, name, category="cluster-configs", extension=".yaml.j2",
            base=BASE, inherits=None):
    """The first existing candidate: {path, source, version, requested}."""
    tried = candidates(version, name, category, extension, base, inherits)
    for path, source, v in tried:
        if path.is_file():
            return {
                "path": str(path),
                "source": source,
                "version": v,
                "requested": str(version),
            }
    raise TemplateNotFound(
        f"Template '{name}' not found for OpenShift {version}. Looked in:\n"
        + "\n".join(f"  - {p}" for p, _, _ in tried)
    )


def available(version, base=BASE, inherits=None):
    """Every template file `version` can use: {path under the version dir: version}.

    A file in a newer directory replaces the same path in an older one.
    """
    base = Path(base)
    inherits = load_inherits(base) if inherits is None else inherits
    files = {}
    for v in reversed(chain(version, inherits)):
        root = base / "templates" / "versions" / v
        if root.is_dir():
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    files[str(p.relative_to(root))] = v
    return files


def redundant_copies(version, base=BASE, inherits=None):
    """Files in `version`'s own directory that are byte-identical to what it inherits.

    A copy like that is a second place to fix every bug. A version should hold a file
    only when it DIFFERS from what it would inherit. Returns "ver/path == parent/path"
    strings, empty when there is nothing to delete.
    """
    base = Path(base)
    inherits = load_inherits(base) if inherits is None else inherits
    own_dir = base / "templates" / "versions" / str(version)
    if str(version) not in inherits or not own_dir.is_dir():
        return []
    inherited = available(inherits[str(version)], base=base, inherits=inherits)
    redundant = []
    for path in sorted(p for p in own_dir.rglob("*") if p.is_file()):
        rel = str(path.relative_to(own_dir))
        if rel in inherited:
            parent_file = base / "templates" / "versions" / inherited[rel] / rel
            if path.read_bytes() == parent_file.read_bytes():
                redundant.append(f"{version}/{rel} == {inherited[rel]}/{rel}")
    return redundant


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("version", help="OpenShift major.minor, e.g. 5.1")
    parser.add_argument("name", nargs="?", help="template name without extension")
    parser.add_argument("--category", default="cluster-configs")
    parser.add_argument("--extension", default=".yaml.j2")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--list", action="store_true", help="list every usable template")
    args = parser.parse_args(argv)

    if args.list:
        for rel, v in available(args.version).items():
            note = "" if v == args.version else f"   (inherited from {v})"
            print(f"{rel}{note}")
        return 0
    if not args.name:
        parser.error("a template name is required unless --list is given")
    try:
        found = resolve(args.version, args.name, args.category, args.extension)
    except (TemplateNotFound, ValueError) as err:
        print(err, file=sys.stderr)
        return 1
    print(json.dumps(found) if args.json else found["path"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
