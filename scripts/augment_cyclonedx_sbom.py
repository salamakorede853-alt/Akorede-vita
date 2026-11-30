#!/usr/bin/env python3
"""Augment Syft CycloneDX output with verified binary and vcpkg evidence.

The resulting document is a preliminary binary/package evidence inventory. It
does not infer static linkage, final shipped inclusion, or licence compliance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def binary_format(path: Path) -> str | None:
    """Return a format only when the file has a recognized executable signature."""
    try:
        with path.open("rb") as stream:
            header = stream.read(4)
    except OSError:
        return None
    if header.startswith(b"\x7fELF"):
        return "ELF"
    if header[:2] == b"MZ":
        return "PE"
    return None


def add_component(bom: dict, component: dict, seen: set[str]) -> None:
    ref = component["bom-ref"]
    if ref not in seen:
        bom.setdefault("components", []).append(component)
        seen.add(ref)


def parse_vcpkg_records(args: argparse.Namespace) -> dict[tuple[str, str, str], str]:
    packages: dict[tuple[str, str, str], str] = {}

    if args.vcpkg_log and args.vcpkg_log.is_file():
        text = args.vcpkg_log.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            match = re.search(
                r"Installing\s+\d+/\d+\s+([A-Za-z0-9_.+-]+):"
                r"([A-Za-z0-9_-]+)@([^\s]+)",
                line,
            )
            if not match:
                continue
            name, triplet, version = match.groups()
            version = version.rstrip(".,;)")
            if triplet in args.allowed_triplets:
                packages[(name, version, triplet)] = "vcpkg resolution log"

    if args.vcpkg_list and args.vcpkg_list.is_file():
        for line in args.vcpkg_list.read_text(
            encoding="utf-8", errors="replace"
        ).splitlines():
            match = re.match(
                r"\s*([A-Za-z0-9_.+-]+):([A-Za-z0-9_-]+)\s+([^\s]+)",
                line,
            )
            if not match:
                continue
            name, triplet, version = match.groups()
            if triplet in args.allowed_triplets:
                packages[(name, version, triplet)] = "vcpkg installed package list"

    return packages


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bom", type=Path, required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--binary-root", type=Path, required=True)
    parser.add_argument("--vcpkg-log", type=Path)
    parser.add_argument("--vcpkg-list", type=Path)
    args = parser.parse_args()

    target_triplets = {
        "android-arm64": {"arm64-android"},
        "android-x86_64": {"x64-android"},
        "windows-x64": {"x64-windows-static-md"},
    }
    if args.target not in target_triplets:
        raise SystemExit(f"Unsupported SBOM target: {args.target}")
    args.allowed_triplets = target_triplets[args.target]

    if not args.bom.is_file():
        raise SystemExit(f"Syft CycloneDX report not found: {args.bom}")
    if not args.binary_root.is_dir():
        raise SystemExit(f"Binary evidence directory not found: {args.binary_root}")

    bom = json.loads(args.bom.read_text(encoding="utf-8"))
    if bom.get("bomFormat") != "CycloneDX":
        raise SystemExit("SBOM validation failed: expected CycloneDX JSON")

    seen = {item.get("bom-ref") for item in bom.get("components", [])}
    binary_count = 0
    binary_records = []
    for file_path in sorted(args.binary_root.rglob("*")):
        if not file_path.is_file():
            continue
        detected_format = binary_format(file_path)
        if not detected_format:
            continue
        if args.target.startswith("android") and detected_format != "ELF":
            continue
        if args.target == "windows-x64" and detected_format != "PE":
            continue

        digest = sha256(file_path)
        relative_path = file_path.relative_to(args.binary_root).as_posix()
        ref = f"urn:sha256:{digest}"
        add_component(
            bom,
            {
                "type": "file",
                "name": file_path.name,
                "bom-ref": ref,
                "hashes": [{"alg": "SHA-256", "content": digest}],
                "properties": [
                    {"name": "akorede:evidence:target", "value": args.target},
                    {"name": "akorede:evidence:path", "value": relative_path},
                    {"name": "akorede:evidence:binary-format", "value": detected_format},
                    {"name": "akorede:evidence:size-bytes", "value": str(file_path.stat().st_size)},
                ],
            },
            seen,
        )
        binary_count += 1
        binary_records.append(
            {"path": relative_path, "format": detected_format, "sha256": digest}
        )

    if binary_count == 0:
        raise SystemExit(
            f"SBOM validation failed for {args.target}: no recognized "
            f"{'ELF' if args.target.startswith('android') else 'PE'} binaries "
            f"found under {args.binary_root}"
        )

    if args.target == "windows-x64" and not any(
        record["path"].lower().endswith("vita3k.exe") for record in binary_records
    ):
        raise SystemExit(
            "SBOM validation failed for windows-x64: Vita3K.exe was not found "
            "or did not have a valid PE signature"
        )

    packages = parse_vcpkg_records(args)
    for (name, version, triplet), source in sorted(packages.items()):
        purl = f"pkg:generic/vcpkg/{name}@{version}?triplet={triplet}"
        add_component(
            bom,
            {
                "type": "library",
                "name": name,
                "version": version,
                "bom-ref": purl,
                "purl": purl,
                "properties": [
                    {"name": "akorede:evidence:source", "value": source},
                    {"name": "akorede:evidence:triplet", "value": triplet},
                    {
                        "name": "akorede:evidence:scope",
                        "value": "Resolved package; final link and shipping inclusion are not established",
                    },
                ],
            },
            seen,
        )

    metadata = bom.setdefault("metadata", {})
    properties = metadata.setdefault("properties", [])
    properties.extend(
        [
            {"name": "akorede:sbom:target", "value": args.target},
            {"name": "akorede:sbom:verified-binary-count", "value": str(binary_count)},
            {"name": "akorede:sbom:vcpkg-package-records", "value": str(len(packages))},
            {
                "name": "akorede:sbom:limitations",
                "value": (
                    "This is a binary/package evidence inventory. It does not prove "
                    "static linkage, final package inclusion, complete dependency "
                    "closure, or licence compliance."
                ),
            },
        ]
    )

    if not bom.get("components"):
        raise SystemExit(f"SBOM validation failed: {args.target} has zero components")

    args.bom.write_text(json.dumps(bom, indent=2) + "\n", encoding="utf-8")
    print(
        f"{args.target}: validated {binary_count} executable binaries and "
        f"added {len(packages)} vcpkg package records; "
        f"{len(bom.get('components', []))} total CycloneDX components"
    )


if __name__ == "__main__":
    main()
