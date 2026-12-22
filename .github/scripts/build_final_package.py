#!/usr/bin/env python3
"""Patch only the profile preflight in the verified Marble recovery installer and repack."""
# Package CI re-run: AVB fixture now uses the exact footer placement.
import argparse
import ast
import hashlib
import json
import pathlib
import struct
import tempfile
import zipfile

SOURCE_SHA256 = "edbc1fcdd9e046153c0e558f828eee1d98a01c1b07eb11c122099df5a633a304"
STAGE_INPUT_SHA256 = "afe3784712115130df4e8d76d6e1c2143ed0855c12d83966b66bec3b276878fe"

# Installer files verified byte-for-byte against the first Skyward ZIP.
BASELINE = {
    "install.sh": "4c767d0cc62cb0496e761e77e4e11a4c38e37cb39ac34c7e6a750cacda23ca7a",
    "META-INF/com/google/android/update-binary": "973a562556e91b9c07b055c2c2ad365ed1bcd6af899dd9fbb17767541e424cdb",
    "META-INF/com/google/android/updater-script": "aadb4a21a91cf06e84560ceb7ee115f76f412747cb0bbb418e5cab51c6956aa6",
    "LICENSE.AnyKernel3": "df6f65da47d459fdf2a2ef0eadb34f37d838befc91352b64a84f35507bea95cd",
    "tools/zipstore": "a9873ec0e1e648f1e7102ed4dd0d8b4a0dda8c4b17297fde793ef660e72992d2",
    "tools/lptools": "28f288a0312fecbab4422d3d425d9c973591f92400036a19d9536f7f22299d67",
    "tools/marble-tool": "1c9e39aec94e1de645882df309d2c7af14f7c3b83b6469d69ec1a663f1a3ee15",
    "tools/busybox": "c2f279d1d5640a0f327890d41cad594c0f059f3fed3f96dd72fdcc4f5e18ec02",
    "stage/recipes.py": "569727734da4a6d05b7e91e0d477de9a8c64ad696533887caa9c8677dfb8e7a9",
    "stage/image_layout.py": "4564803ce464e6b29a81c1c52f76cb56c34031092000c5133c882545be14775c",
    "stage/avbtool.py": "1183d0d19467b24b064e59191e3040260ede45f2bacaa8aa44f47be460909bb5",
    "stage/standby.py": "1e3d71b7367ee6223f205bfa314a721b4093c19d418b8a70f090bf4d24e862e0",
    "stage/compat.py": "d11b9b2d3c5808799cc52a23ab2b98497cf6fab8e6c4145169efe718844785a6",
    "stage/module_deps.py": "66ecfa99df118379636689704c04dd9d7b12e43b96b939cd61af5c2c2ecbbf96",
    "recovery/skyward-v4": "726f0cbf6c30bf144968c5fc0ff4a9c54c9085b6597e99cda23af165a12f5ad5",
    "recovery/skyward-avb-footer": "0173aadedb6073e1ecd4aa2a115b48b5c312799293c81360f95977bb762ade3d",
}

HELPER = r'''

def validate_profile_source(source, archive, prefix, input_dtb):
    """Accept only the exact stock profile input or this package's migrated state."""
    if not prefix:
        return
    profile = json.loads(archive.read(prefix + "profile.json"))
    target_dtbo = archive.read(prefix + "dtbo")
    target_dtb = archive.read(prefix + "dtb")
    target_dtbo_hash = hashlib.sha256(target_dtbo).hexdigest()
    target_dtb_hash = hashlib.sha256(target_dtb).hexdigest()
    if target_dtbo_hash != profile["trees"]["dtbo"]:
        raise ValueError("Selected profile DTBO digest is invalid")
    if target_dtb_hash != profile["trees"]["dtb"]:
        raise ValueError("Selected profile DTB digest is invalid")

    with source["dtbo"].open("rb") as stream:
        header = stream.read(32)
        if len(header) != 32:
            raise ValueError("Installed DTBO header is truncated")
        total = struct.unpack_from(">I", header, 4)[0]
        if not 0 < total <= 32 * 1024**2:
            raise ValueError("Installed DTBO table length is invalid")
        stream.seek(0)
        table = stream.read(total)
    if len(table) != total:
        raise ValueError("Installed DTBO table is truncated")

    source_dtbo = profile["dtbo_source"]
    accepted_dtbo = {
        (source_dtbo["bytes"], source_dtbo["sha256"]),
        (len(target_dtbo), target_dtbo_hash),
    }
    actual_dtbo = (len(table), hashlib.sha256(table).hexdigest())
    if actual_dtbo not in accepted_dtbo:
        raise ValueError("Installed DTBO does not match the selected ROM profile")

    accepted_vendor_boot_dtbs = {
        profile["vendor_boot_dtb_sha256"],
        target_dtb_hash,
    }
    if input_dtb not in accepted_vendor_boot_dtbs:
        raise ValueError("Installed vendor_boot DTB does not match the selected ROM profile")
'''

def patch_stage(data):
    actual = hashlib.sha256(data).hexdigest()
    if actual != STAGE_INPUT_SHA256:
        raise SystemExit(f"Unexpected stage.py input digest: {actual}")
    text = data.decode("utf-8")
    anchor = "\ndef check_installed_rom(source, limits, config, profile=None, *, overwrite=False):\n"
    if text.count(anchor) != 1:
        raise SystemExit("stage.py profile helper insertion point changed")
    text = text.replace(anchor, HELPER + anchor, 1)

    old_stage = "    overwrite, prefix, input_dtb = detect(source, limits)\n"
    new_stage = old_stage + "    validate_profile_source(source, archive, prefix, input_dtb)\n"
    if text.count(old_stage) != 1:
        raise SystemExit("stage() call site changed")
    text = text.replace(old_stage, new_stage, 1)

    old_inspect = (
        "            result, _, _ = detect(source, limits)\n"
        "            print(install_mode(result, source, args.private))"
    )
    new_inspect = (
        "            result, prefix, input_dtb = detect(source, limits)\n"
        "            validate_profile_source(source, archive, prefix, input_dtb)\n"
        "            print(install_mode(result, source, args.private))"
    )
    if text.count(old_inspect) != 1:
        raise SystemExit("--inspect call site changed")
    text = text.replace(old_inspect, new_inspect, 1)
    return text.encode("utf-8")


def test_helper(stage_bytes):
    tree = ast.parse(stage_bytes.decode("utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == "validate_profile_source")
    namespace = {"json": json, "hashlib": hashlib, "struct": struct}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "<profile-guard>", "exec"), namespace)
    validate = namespace["validate_profile_source"]

    def dtbo_table(payload):
        return struct.pack(">8I", 0xD7B7AB1E, 64, 32, 32, 1, 32, 2048, 0) + payload[:32].ljust(32, b"\0")

    source_table = dtbo_table(b"stock-table-payload")
    target_table = dtbo_table(b"migrated-table-data")
    stock_dtb = b"stock-vendor-boot-dtb"
    target_dtb = b"marble-target-dtb"
    profile = {
        "dtbo_source": {"bytes": len(source_table),
                        "sha256": hashlib.sha256(source_table).hexdigest()},
        "trees": {"dtbo": hashlib.sha256(target_table).hexdigest(),
                  "dtb": hashlib.sha256(target_dtb).hexdigest()},
        "vendor_boot_dtb_sha256": hashlib.sha256(stock_dtb).hexdigest(),
    }
    with tempfile.TemporaryDirectory() as folder:
        root = pathlib.Path(folder)
        archive_path = root / "profile.zip"
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("profiles/test/profile.json", json.dumps(profile))
            archive.writestr("profiles/test/dtbo", target_table)
            archive.writestr("profiles/test/dtb", target_dtb)
        source_path = root / "dtbo.img"
        source_path.write_bytes(source_table)
        with zipfile.ZipFile(archive_path) as archive:
            # Fresh stock ROM state.
            validate({"dtbo": source_path}, archive, "profiles/test/",
                     hashlib.sha256(stock_dtb).hexdigest())
            # Already migrated by the first Skyward ZIP.
            source_path.write_bytes(target_table)
            validate({"dtbo": source_path}, archive, "profiles/test/",
                     hashlib.sha256(target_dtb).hexdigest())
            # Wrong DTBO and wrong vendor_boot DTB must both be rejected.
            source_path.write_bytes(b"wrong-dtbo")
            try:
                validate({"dtbo": source_path}, archive, "profiles/test/",
                         hashlib.sha256(target_dtb).hexdigest())
            except ValueError:
                pass
            else:
                raise SystemExit("Profile guard accepted an unknown DTBO")
            source_path.write_bytes(target_table)
            try:
                validate({"dtbo": source_path}, archive, "profiles/test/",
                         hashlib.sha256(b"wrong-dtb").hexdigest())
            except ValueError:
                pass
            else:
                raise SystemExit("Profile guard accepted an unknown vendor_boot DTB")
            validate({"dtbo": source_path}, archive, "", "unused")
    print("Profile guard tests passed: stock, migrated, wrong-DTBO, wrong-DTB, generic.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="source.zip")
    parser.add_argument("--output", default="Marble-6.6.165-HyperT-OS4.0.6-Skyward-final.zip")
    args = parser.parse_args()
    source_path = pathlib.Path(args.source)
    output_path = pathlib.Path(args.output)

    source_hash = hashlib.sha256(source_path.read_bytes()).hexdigest()
    if source_hash != SOURCE_SHA256:
        raise SystemExit(f"Source release digest mismatch: {source_hash}")

    with zipfile.ZipFile(source_path) as src:
        names = [item.filename for item in src.infolist()]
        if len(names) != len(set(names)):
            raise SystemExit("Duplicate ZIP paths")
        if any(n.startswith("/") or ".." in pathlib.PurePosixPath(n).parts for n in names):
            raise SystemExit("Unsafe ZIP path")
        for name, expected in BASELINE.items():
            got = hashlib.sha256(src.read(name)).hexdigest()
            if got != expected:
                raise SystemExit(f"Installer baseline mismatch for {name}: {got}")
        stage_in = src.read("stage/stage.py")
        stage_out = patch_stage(stage_in)
        compile(stage_out, "stage/stage.py", "exec")
        test_helper(stage_out)

        with zipfile.ZipFile(output_path, "w", allowZip64=True) as dst:
            for info in src.infolist():
                blob = stage_out if info.filename == "stage/stage.py" else src.read(info)
                dst.writestr(info, blob, compress_type=info.compress_type, compresslevel=6)

    with zipfile.ZipFile(source_path) as src, zipfile.ZipFile(output_path) as dst:
        if dst.testzip() is not None:
            raise SystemExit("Final ZIP integrity test failed")
        if [i.filename for i in src.infolist()] != [i.filename for i in dst.infolist()]:
            raise SystemExit("ZIP entry order or names changed")
        changed = []
        for info in src.infolist():
            a = src.read(info.filename)
            b = dst.read(info.filename)
            if a != b:
                if info.filename != "stage/stage.py":
                    raise SystemExit(f"Unexpected changed payload: {info.filename}")
                changed.append(info.filename)
        if changed != ["stage/stage.py"]:
            raise SystemExit(f"Unexpected modified-file set: {changed}")
        for name, expected in BASELINE.items():
            if hashlib.sha256(dst.read(name)).hexdigest() != expected:
                raise SystemExit(f"Final installer regression: {name}")
        print("Final ZIP integrity passed.")
        print(f"Entries: {len(dst.infolist())}; only modified member: stage/stage.py")
        print(f"Final SHA-256: {hashlib.sha256(output_path.read_bytes()).hexdigest()}")
        print(f"Final size: {output_path.stat().st_size} bytes")


if __name__ == "__main__":
    main()
