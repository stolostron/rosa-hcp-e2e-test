#!/usr/bin/env python3
"""Resolve the template file an OpenShift version uses.

The lookup order is:

  templates/versions/<version>/<category>/<name><extension>
  templates/versions/<version>/features/<name><extension>
  templates/common/<name><extension>

The feature path is skipped when the category is already "features". A version
that needs a different template can keep a file in its own directory; everything
else comes from the shared bases in templates/common.

Supported versions are read from
templates/schemas/version-compatibility.yml. This module is the only
implementation of the rule: tasks/template_resolver.yml runs it and the tests
import it, so playbooks and tests resolve identically.

    scripts/resolve_template.py 5.1 rosa-controlplane --category features
    scripts/resolve_template.py 5.1 --list
    scripts/resolve_template.py 5.1 rosa-role-config --category features --json
"""

import argparse
import json
import sys
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATES_ROOT = BASE / "templates"


class TemplateResolutionError(Exception):
    """Base class for resolution failures."""


class VersionNotSupported(TemplateResolutionError):
    """The requested major.minor version is not in supported_versions."""


class TemplateNotFound(TemplateResolutionError):
    """No file matched anywhere in the lookup order."""


def version_key(version):
    """Numeric sort key: 4.9 < 4.22 < 5.0 < 5.1, never string order."""
    return tuple(int(part) for part in str(version).split("."))


def load_supported_versions(templates_root=DEFAULT_TEMPLATES_ROOT):
    """Read supported_versions from the compatibility file."""
    compat = Path(templates_root).resolve() / "schemas" / "version-compatibility.yml"
    data = yaml.safe_load(compat.read_text())
    if not isinstance(data, dict):
        raise TemplateResolutionError(f"Invalid compatibility file: {compat}")
    return [str(version) for version in data.get("supported_versions", [])]


def candidates(
    version,
    name,
    category="cluster-configs",
    extension=".yaml.j2",
    templates_root=DEFAULT_TEMPLATES_ROOT,
):
    """Every place to look, in order, as (path, source, source version)."""
    root = Path(templates_root).resolve()
    version_dir = root / "versions" / str(version)
    found = [
        (
            version_dir / category / f"{name}{extension}",
            "version-specific",
            str(version),
        )
    ]
    if category != "features":
        found.append(
            (
                version_dir / "features" / f"{name}{extension}",
                "feature-specific",
                str(version),
            )
        )
    found.append((root / "common" / f"{name}{extension}", "common", None))
    return found


def resolve(
    version,
    name,
    category="cluster-configs",
    extension=".yaml.j2",
    templates_root=DEFAULT_TEMPLATES_ROOT,
    supported_versions=None,
):
    """Return the first existing template as path/source/version/requested."""
    version = str(version)
    supported = (
        load_supported_versions(templates_root)
        if supported_versions is None
        else [str(item) for item in supported_versions]
    )
    if version not in supported:
        raise VersionNotSupported(
            f"OpenShift version '{version}' is not supported. "
            f"Supported versions: {', '.join(supported)}"
        )

    tried = candidates(version, name, category, extension, templates_root)
    for path, source, source_version in tried:
        if path.is_file():
            return {
                "path": str(path),
                "source": source,
                "version": source_version,
                "requested": version,
            }

    raise TemplateNotFound(
        f"Template '{name}' not found for OpenShift {version}. Looked in:\n"
        + "\n".join(f"  - {path}" for path, _, _ in tried)
    )


def available(
    version,
    templates_root=DEFAULT_TEMPLATES_ROOT,
    supported_versions=None,
):
    """Every template a version can use: relative path -> source version.

    Version files are keyed relative to their version directory. Common files
    are prefixed with ``common/`` so they cannot collide with version paths.
    """
    version = str(version)
    supported = (
        load_supported_versions(templates_root)
        if supported_versions is None
        else [str(item) for item in supported_versions]
    )
    if version not in supported:
        raise VersionNotSupported(
            f"OpenShift version '{version}' is not supported. "
            f"Supported versions: {', '.join(supported)}"
        )

    root = Path(templates_root).resolve()
    files = {}
    version_dir = root / "versions" / version
    if version_dir.is_dir():
        for path in sorted(version_dir.rglob("*")):
            if path.is_file():
                files[str(path.relative_to(version_dir))] = version

    common_dir = root / "common"
    if common_dir.is_dir():
        for path in sorted(common_dir.rglob("*")):
            if path.is_file():
                files[f"common/{path.relative_to(common_dir)}"] = None
    return files


def redundant_copies(
    version,
    templates_root=DEFAULT_TEMPLATES_ROOT,
    supported_versions=None,
):
    """Version files that are byte-identical to a same-named common base."""
    version = str(version)
    root = Path(templates_root).resolve()
    version_dir = root / "versions" / version
    common_dir = root / "common"
    if not version_dir.is_dir() or not common_dir.is_dir():
        return []

    redundant = []
    for path in sorted(version_dir.rglob("*")):
        if not path.is_file():
            continue
        common_path = common_dir / path.name
        if common_path.is_file() and path.read_bytes() == common_path.read_bytes():
            redundant.append(
                f"{version}/{path.relative_to(version_dir)} == common/{path.name}"
            )
    return redundant


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("version", help="OpenShift major.minor, e.g. 5.1")
    parser.add_argument("name", nargs="?", help="template name without extension")
    parser.add_argument("--category", default="cluster-configs")
    parser.add_argument("--extension", default=".yaml.j2")
    parser.add_argument(
        "--templates-root",
        default=str(DEFAULT_TEMPLATES_ROOT),
        help="template root directory (default: the repository's templates/)",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--list", action="store_true", help="list every usable template"
    )
    args = parser.parse_args(argv)

    try:
        if args.list:
            for relative, source_version in available(
                args.version, templates_root=args.templates_root
            ).items():
                note = "common" if source_version is None else source_version
                print(f"{relative}   ({note})")
            return 0
        if not args.name:
            parser.error("a template name is required unless --list is given")
        found = resolve(
            args.version,
            args.name,
            args.category,
            args.extension,
            templates_root=args.templates_root,
        )
    except (OSError, yaml.YAMLError, TemplateResolutionError) as err:
        print(err, file=sys.stderr)
        return 1

    print(json.dumps(found) if args.json else found["path"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
