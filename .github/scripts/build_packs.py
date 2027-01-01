#!/usr/bin/env python3
"""Build MSE installers and packages.txt from the Trenttouch/data pack source.

The production source is the checked-out data branch itself: pack directories and
magicseteditor.exe live at its root.  The older <repo>/data layout is also
recognised so the script can be exercised from a legacy source checkout.

For each selected pack the script stages a temporary MSE runtime containing the
executable, the selected packs, and their transitive package dependencies.  It
then asks MSE itself to create <pack>.mse-installer, and finally writes a
packages.txt compatible with MSE's DownloadableInstallerList.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

DEFAULT_RELEASE_TAG = "packs"
DEFAULT_ASSET_BASE = (
    "https://github.com/Trenttouch/mse-ttversion-update-dist/"
    f"releases/download/{DEFAULT_RELEASE_TAG}"
)
FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
HEADER_KEYS = {"short name", "full name", "installer group", "position hint", "version", "icon"}


def canonical_version(version: str) -> str:
    """Return the spelling MSE writes back after parsing a Version.

    MSE stores versions as three integers. Date-style versions are serialized
    with zero-padded month/day (2021-5-26 becomes 2021-05-26), so normalize
    before comparing the generated installer metadata or writing the manifest.
    """
    value = version.strip()
    match = re.fullmatch(r"(\d+)([.-])(\d+)\2(\d+)", value)
    if not match:
        return value
    major, separator, minor, revision = match.groups()
    if separator == "-" or int(major) >= 2000:
        return f"{int(major):04d}-{int(minor):02d}-{int(revision):02d}"
    return value


def normalize_installer_zip(path: Path) -> str:
    """Rewrite an MSE installer with stable ZIP metadata and return its SHA-256.

    MSE's native installer writer stamps entries with the current time, so two
    byte-for-byte identical packs produce different archives on every build.
    Rewriting the archive with one fixed timestamp makes unchanged installers
    byte-identical. Entry names, order, data, compression, and attributes are
    preserved.
    """
    temp = path.with_name(f"{path.name}.normalized")
    try:
        with zipfile.ZipFile(path, "r") as source, zipfile.ZipFile(temp, "w") as target:
            for info in source.infolist():
                fixed = zipfile.ZipInfo(info.filename, FIXED_ZIP_TIME)
                fixed.compress_type = info.compress_type
                fixed.create_system = info.create_system
                fixed.external_attr = info.external_attr
                fixed.internal_attr = info.internal_attr
                # Preserve the UTF-8 filename flag; let ZipFile recompute the
                # remaining flags and sizes while streaming the entry.
                fixed.flag_bits = info.flag_bits & 0x800
                with source.open(info, "r") as src, target.open(fixed, "w") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
        temp.replace(path)
    finally:
        if temp.exists():
            temp.unlink()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_header(path: Path) -> tuple[dict[str, str], list[tuple[str, str]], list[str]]:
    fields: dict[str, str] = {}
    deps: list[tuple[str, str]] = []
    read_only: list[str] = []
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        if line[0] in " \t":
            i += 1
            continue
        key, sep, value = line.partition(":")
        if not sep:
            i += 1
            continue
        key = key.strip()
        value = value.strip()
        if key == "depends on":
            if value:
                parts = value.split()
                deps.append((parts[0], parts[1] if len(parts) > 1 else "0.0.0"))
                i += 1
            else:
                i += 1
                block: list[str] = []
                while i < len(lines) and (not lines[i].strip() or lines[i][0] in " \t"):
                    if lines[i].strip():
                        block.append(lines[i].strip())
                    i += 1
                cur_pkg: str | None = None
                cur_ver: str | None = None
                for item in block:
                    k, s, v = item.partition(":")
                    if not s:
                        continue
                    k = k.strip()
                    if k == "package":
                        if cur_pkg is not None:
                            deps.append((cur_pkg, cur_ver or "0.0.0"))
                        cur_pkg, cur_ver = v.strip(), None
                    elif k == "version":
                        cur_ver = v.strip()
                if cur_pkg is not None:
                    deps.append((cur_pkg, cur_ver or "0.0.0"))
            continue
        i += 1
        if key == "read only file":
            if value:
                read_only.append(value)
            continue
        if key in HEADER_KEYS and key not in fields:
            fields[key] = value
    return fields, deps, read_only


def find_header(pack_dir: Path) -> Path:
    # A package's header file is named after its type: style, game,
    # include, symbol-font, locale, ...
    candidates = [pack_dir / pack_dir.name.rsplit(".mse-", 1)[-1], pack_dir / "style", pack_dir / "game"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"no MSE header file found in {pack_dir}")


def resolve_source_root(arg: str | None) -> Path:
    """Return the directory that directly contains the *.mse-* pack folders."""
    root = Path(arg).resolve() if arg else Path(__file__).resolve().parents[2]
    if not any(p.is_dir() for p in root.glob("*.mse-*")) and (root / "data").is_dir():
        root = root / "data"
    return root


def read_spec(pack_dir: Path) -> dict:
    name = pack_dir.name
    header = find_header(pack_dir)
    fields, deps, read_only = parse_header(header)
    version = canonical_version(fields.get("version", "0.0.0"))
    group = fields.get("installer group") or f"Unknown/{name}"
    hint = fields.get("position hint", "10000000")
    short_name = fields.get("short name") or name
    full_name = fields.get("full name") or short_name
    icon_rel = fields.get("icon")
    icon = (pack_dir / icon_rel) if icon_rel else None
    if icon is not None and not icon.is_file():
        raise FileNotFoundError(f"icon {icon_rel!r} listed by {name} does not exist")
    return dict(name=name, dir=pack_dir, version=version, group=group, hint=hint,
                short_name=short_name, full_name=full_name, icon=icon, deps=deps,
                read_only=read_only)


def dependency_closure(selected: list[str], all_specs: dict[str, dict]) -> tuple[set[str], list[tuple[str, str]]]:
    """Include every dependency present in the source checkout, recursively."""
    needed: set[str] = set()
    missing: list[tuple[str, str]] = []
    queue = list(selected)
    while queue:
        name = queue.pop()
        if name in needed:
            continue
        needed.add(name)
        for dep, _version in all_specs[name]["deps"]:
            if dep not in all_specs:
                missing.append((name, dep))
            elif dep not in needed:
                queue.append(dep)
    return needed, sorted(set(missing))


def stage_runtime(temp_parent: Path, source_root: Path, needed: set[str], all_specs: dict[str, dict],
                  runtime_zip: Path | None) -> Path:
    runtime = temp_parent / "runtime"
    if runtime_zip is not None:
        if not runtime_zip.is_file():
            raise FileNotFoundError(f"runtime archive not found: {runtime_zip}")
        with zipfile.ZipFile(runtime_zip) as zf:
            zf.extractall(runtime)
    else:
        exe_candidates = [source_root / "magicseteditor.exe", source_root.parent / "magicseteditor.exe"]
        exe = next((p for p in exe_candidates if p.is_file()), None)
        if exe is None:
            raise FileNotFoundError(
                f"magicseteditor.exe not found in {source_root} or its parent; "
                "the production data branch must keep the checked-in executable at its root"
            )
        (runtime / "data").mkdir(parents=True)
        shutil.copy2(exe, runtime / "magicseteditor.exe")

    for name in sorted(needed):
        target = runtime / "data" / name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(all_specs[name]["dir"], target)
    return runtime


def make_manifest_block(spec: dict, raw_base: str) -> list[str]:
    name = spec["name"]
    lines = [
        "installer:",
        "",
        f"\turl:\t\t\t\t{raw_base}/{name}.mse-installer",
        "\tdownloadable:\t\ttrue",
        "\tpackage:",
        f"\t\tname:\t\t\t\t{name}",
        f"\t\tversion:\t\t\t{spec['version']}",
        f"\t\tinstaller group:\t{spec['group']}",
        f"\t\tposition hint:\t\t{spec['hint']}",
        f"\t\tshort name:\t\t\t{spec['short_name']}",
    ]
    if spec["full_name"] != spec["short_name"]:
        lines.append(f"\t\tfull name:\t\t\t{spec['full_name']}")
    if spec["icon"] is not None:
        lines.append(f"\t\ticon url:\t\t\t{raw_base}/{name}.icon.png")
    for ro in spec["read_only"]:
        lines.append(f"\t\tread only file:\t\t{ro}")
    for dep, ver in spec["deps"]:
        lines.append("\t\tdepends on:")
        lines.append(f"\t\t\tpackage: {dep}")
        lines.append(f"\t\t\tversion: {ver}")
    return lines


def parse_manifest_blocks(text: str) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in text.splitlines():
        if line.strip() == "installer:":
            if current:
                while current and not current[-1].strip():
                    current.pop()
                blocks.append(current)
            current = [line]
        elif current:
            current.append(line)
    if current:
        while current and not current[-1].strip():
            current.pop()
        blocks.append(current)
    return blocks


def manifest_block_name(block: list[str]) -> str | None:
    in_package = False
    for line in block:
        stripped = line.strip()
        if stripped == "package:":
            in_package = True
            continue
        if in_package and stripped.startswith("name:"):
            return stripped.partition(":")[2].strip()
    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", required=True, help="Checkout of the distribution repository")
    parser.add_argument("--source", help="Pack source checkout (default: repository root, or its data/ child)")
    parser.add_argument("--runtime-zip", help="Optional legacy runtime archive; default stages packs from the source checkout")
    parser.add_argument("--only", nargs="*", help="Optional list of pack directory names to build")
    parser.add_argument("--only-env", action="store_true", help="Read optional pack names from the ONLY_PACKS environment variable")
    parser.add_argument("--merge-manifest", action="store_true", help="Keep unbuilt entries from the existing dist/packages.txt")
    parser.add_argument("--assets-dir", help="Write installers and icons here instead of directly into the distribution checkout")
    args = parser.parse_args()

    dist = Path(args.dist).resolve()
    asset_base = os.environ.get("DIST_ASSET_BASE", DEFAULT_ASSET_BASE).rstrip("/")
    assets_dir = Path(args.assets_dir).resolve() if args.assets_dir else dist
    source_root = resolve_source_root(args.source)
    runtime_zip = Path(args.runtime_zip).resolve() if args.runtime_zip else None
    if not any(p.is_dir() for p in source_root.glob("*.mse-*")):
        print(f"error: no pack directories found under {source_root}", file=sys.stderr)
        return 1

    only = list(args.only or [])
    if args.only_env and not only:
        only = os.environ.get("ONLY_PACKS", "").replace(",", " ").split()
    pack_dirs = sorted(p for p in source_root.glob("*.mse-*") if p.is_dir())
    if only:
        wanted = set(only)
        unknown = sorted(wanted - {p.name for p in pack_dirs})
        if unknown:
            print(f"error: --only names not found in {source_root}: {', '.join(unknown)}", file=sys.stderr)
            return 1
        selected_dirs = [p for p in pack_dirs if p.name in wanted]
    else:
        selected_dirs = pack_dirs

    all_specs: dict[str, dict] = {}
    for pack_dir in pack_dirs:
        try:
            all_specs[pack_dir.name] = read_spec(pack_dir)
        except Exception as exc:
            print(f"error while reading {pack_dir.name}: {exc}", file=sys.stderr)
            return 1
    target_specs = [all_specs[p.name] for p in selected_dirs]
    print(f"Pack source: {source_root}")
    print(f"Selected {len(target_specs)} of {len(all_specs)} pack(s)")

    needed, missing = dependency_closure([s["name"] for s in target_specs], all_specs)
    # MSE hard-codes English/Chinese locale keys while loading packages, so its
    # installer builder needs both locales even when the selected pack does not
    # declare them as dependencies.
    needed.update(p.name for p in source_root.glob("*.mse-locale") if p.is_dir())
    # A partial build must still publish its transitive dependencies: a fresh
    # distribution repository has no earlier entries that could satisfy them.
    # Building the complete dependency closure keeps packages.txt installable.
    specs = [all_specs[name] for name in sorted(needed)] if only else target_specs
    print(f"Will build {len(specs)} pack(s), including required dependencies and locales")
    for spec in specs:
        print(f"Found pack {spec['name']} version {spec['version']}, {len(spec['deps'])} dependencies")
    for owner, dep in missing:
        print(f"warning: {owner} declares dependency {dep}, which is not present in the source checkout", file=sys.stderr)
    print(f"Staging {len(needed)} pack(s) (selected + dependencies)")

    dist.mkdir(parents=True, exist_ok=True)
    assets_dir.mkdir(parents=True, exist_ok=True)
    if assets_dir != dist:
        # The upload directory must contain only artifacts from this run.
        for old_asset in [*assets_dir.glob("*.mse-installer"), *assets_dir.glob("*.icon.png")]:
            old_asset.unlink()
    # Keep the staging directory beside dist so it is on the same runner volume as
    # the checkout; it is removed automatically, including on failure.
    with tempfile.TemporaryDirectory(prefix=".mse-pack-ci-", dir=str(dist.parent)) as td:
        try:
            runtime = stage_runtime(Path(td), source_root, needed, all_specs, runtime_zip)
        except Exception as exc:
            print(f"error: could not prepare MSE runtime: {exc}", file=sys.stderr)
            return 1
        exe = runtime / "magicseteditor.exe"
        if not exe.is_file() or not (runtime / "data").is_dir():
            print("error: staged runtime does not contain magicseteditor.exe and data/", file=sys.stderr)
            return 1

        for spec in specs:
            name = spec["name"]
            out_file = runtime / f"{name}.mse-installer"
            if out_file.exists():
                out_file.unlink()
            print(f"Building {name} -> {name}.mse-installer ...", flush=True)
            try:
                proc = subprocess.run([str(exe), "--create-installer", name, out_file.name],
                                      cwd=runtime, capture_output=True, timeout=600)
            except subprocess.TimeoutExpired:
                print(f"error: MSE timed out for {name}", file=sys.stderr)
                return 1
            stdout = proc.stdout.decode("utf-8", errors="replace").strip()
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            if stdout:
                print(stdout)
            if stderr:
                print(stderr, file=sys.stderr)
            if proc.returncode != 0 or not out_file.is_file():
                print(f"error: MSE failed for {name} (exit {proc.returncode})", file=sys.stderr)
                return 1
            sha256 = normalize_installer_zip(out_file)
            with zipfile.ZipFile(out_file) as zf:
                names = zf.namelist()
                if "installer" not in names:
                    print(f"error: {out_file.name} has no installer metadata", file=sys.stderr)
                    return 1
                meta = zf.read("installer").decode("utf-8-sig", errors="replace").splitlines()
            generated_versions = [
                m.strip().partition(":")[2].strip()
                for m in meta
                if m[:1].isspace() and m.strip().startswith("version:")
            ]
            if spec['version'] not in generated_versions:
                print(f"error: generated package metadata versions {generated_versions!r} do not include {spec['version']!r}", file=sys.stderr)
                return 1
            shutil.copy2(out_file, assets_dir / out_file.name)
            icon_target = assets_dir / f"{name}.icon.png"
            if spec["icon"] is not None:
                shutil.copy2(spec["icon"], icon_target)
            elif icon_target.exists():
                icon_target.unlink()
            print(f"  installer: {out_file.stat().st_size} bytes, {len(names)} entries, sha256 {sha256}")

    new_blocks = [make_manifest_block(spec, asset_base) for spec in specs]
    if args.merge_manifest and (dist / "packages.txt").is_file():
        blocks = parse_manifest_blocks((dist / "packages.txt").read_text(encoding="utf-8-sig"))
        positions = {manifest_block_name(block): i for i, block in enumerate(blocks)}
        for block in new_blocks:
            name = manifest_block_name(block)
            if name in positions:
                blocks[positions[name]] = block
            else:
                positions[name] = len(blocks)
                blocks.append(block)
    else:
        blocks = new_blocks
    manifest = "\n\n".join("\n".join(block) for block in blocks) + "\n"
    (dist / "packages.txt").write_text(manifest, encoding="utf-8", newline="\n")
    print(f"Wrote {dist / 'packages.txt'} with {len(blocks)} installer block(s); built {len(specs)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
