#!/usr/bin/env python3
"""Augment Syft CycloneDX output with traceable binary and vcpkg inventory evidence.

This does not infer licence expressions or claim that every package is shipped.
"""
from __future__ import annotations
import argparse, hashlib, json, re
from pathlib import Path

def sha(path: Path) -> str:
    h=hashlib.sha256()
    with path.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""): h.update(b)
    return h.hexdigest()

def add_component(bom, component, seen):
    ref=component["bom-ref"]
    if ref not in seen:
        bom.setdefault("components",[]).append(component); seen.add(ref)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--bom",type=Path,required=True)
    p.add_argument("--target",required=True)
    p.add_argument("--binary-root",type=Path)
    p.add_argument("--vcpkg-log",type=Path)
    p.add_argument("--vcpkg-list",type=Path)
    a=p.parse_args()
    bom=json.loads(a.bom.read_text(encoding="utf-8"))
    seen={x.get("bom-ref") for x in bom.get("components",[])}
    binary_count=0
    if a.binary_root:
        for f in sorted(a.binary_root.rglob("*")):
            if not f.is_file() or f.suffix.lower() not in {".so",".dll",".exe"}: continue
            digest=sha(f); ref="urn:sha256:"+digest
            add_component(bom,{"type":"file","name":f.name,"version":None,"bom-ref":ref,
                "hashes":[{"alg":"SHA-256","content":digest}],
                "properties":[{"name":"akorede:evidence:target","value":a.target},
                    {"name":"akorede:evidence:path","value":str(f)}]},seen)
            binary_count+=1
    package_map={}
    if a.vcpkg_log and a.vcpkg_log.exists():
        text=a.vcpkg_log.read_text(encoding="utf-8",errors="replace")
        # vcpkg build logs emit lines such as Installing 12/58 port:triplet@version...
        for line in text.splitlines():
            m=re.search(r"Installing\s+\d+/\d+\s+([A-Za-z0-9_.+-]+):([A-Za-z0-9_-]+)@([^\s.]+(?:#[0-9]+)?)",line)
            if m and m.group(2) in ({"arm64-android"} if a.target=="android-arm64" else {"x64-android"} if a.target=="android-x86_64" else {"x64-windows-static-md"}):
                name,triplet,version=m.groups()
                package_map[(name,version,triplet)]=None
    if a.vcpkg_list and a.vcpkg_list.exists():
        for line in a.vcpkg_list.read_text(encoding="utf-8",errors="replace").splitlines():
            m=re.match(r"\s*([A-Za-z0-9_.+-]+):([A-Za-z0-9_-]+)\s+([^\s]+)",line)
            if m:
                name,triplet,version=m.groups()
                if (a.target=="windows-x64" and triplet=="x64-windows-static-md") or (a.target.startswith("android") and triplet in {"arm64-android","x64-android"}):
                    package_map[(name,version,triplet)]=None
    for name,version,triplet in sorted(package_map):
        ref=f"pkg:generic/vcpkg/{name}@{version}?triplet={triplet}"
        add_component(bom,{"type":"library","name":name,"version":version,"bom-ref":ref,
            "purl":ref,"properties":[{"name":"akorede:evidence:source","value":"vcpkg resolution log or installed package list"},
                {"name":"akorede:evidence:triplet","value":triplet},
                {"name":"akorede:evidence:scope","value":"Resolved package; final link/shipping inclusion not established"}]},seen)
    bom.setdefault("metadata",{}).setdefault("properties",[]).extend([
        {"name":"akorede:sbom:target","value":a.target},
        {"name":"akorede:sbom:binary_files_count","value":str(binary_count)},
        {"name":"akorede:sbom:vcpkg_package_records","value":str(len(package_map))},
        {"name":"akorede:sbom:limitations","value":"Binary files and resolved package records are evidence inventories. Static linkage, final inclusion, and licence expressions are not inferred."}
    ])
    if binary_count==0 and not package_map:
        raise SystemExit(f"SBOM validation failed: no binary files or package records for {a.target}")
    a.bom.write_text(json.dumps(bom,indent=2)+"\n",encoding="utf-8")
    print(f"{a.target}: added {binary_count} binary-file records and {len(package_map)} vcpkg package records")
if __name__=="__main__": main()
