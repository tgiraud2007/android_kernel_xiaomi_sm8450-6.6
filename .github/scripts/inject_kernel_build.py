#!/usr/bin/env python3
"""Bind a freshly built AMD Image/module set into the verified Skyward ZIP."""
import argparse
import hashlib
import io
import json
import pathlib
import subprocess
import tarfile
import zipfile

AMD_COMMIT = "6f8cff6878d021a70ec225a44e0b7a9099f859c5"
KERNEL_COMMIT = "828187e31c110a2b29df6927cf7e07aaaf287242"
MODULE_COMMIT = "65014260f19ab34922f2a3a2069a90fc0191bf95"
BASELINE = {
    "install.sh": "4c767d0cc62cb0496e761e77e4e11a4c38e37cb39ac34c7e6a750cacda23ca7a",
    "META-INF/com/google/android/update-binary": "973a562556e91b9c07b055c2c2ad365ed1bcd6af899dd9fbb17767541e424cdb",
    "META-INF/com/google/android/updater-script": "aadb4a21a91cf06e84560ceb7ee115f76f412747cb0bbb418e5cab51c6956aa6",
    "recovery/skyward-v4": "726f0cbf6c30bf144968c5fc0ff4a9c54c9085b6597e99cda23af165a12f5ad5",
    "recovery/skyward-avb-footer": "0173aadedb6073e1ecd4aa2a115b48b5c312799293c81360f95977bb762ade3d",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def modules_from_tar(artifact, member, prefix, module_info):
    raw = subprocess.check_output(["zstd", "-q", "-d", "-c"], input=artifact.read(member))
    result = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for item in archive.getmembers():
            if not item.isfile() or not item.name.startswith(prefix) or not item.name.endswith(".ko"):
                continue
            stream = archive.extractfile(item)
            if stream is None:
                raise ValueError(f"Cannot read {item.name}")
            blob = stream.read()
            name = module_info(blob)[0]
            if name in result:
                raise ValueError(f"Duplicate module provider {name} in {member}")
            result[name] = blob
    if not result:
        raise ValueError(f"No .ko files found in {member}")
    return result


def rewrite_components(component_bytes, layout_bytes, artifact, variant, module_info):
    source = zipfile.ZipFile(io.BytesIO(component_bytes))
    recipe = json.loads(source.read("recipe.json"))
    layout = json.loads(layout_bytes)
    early = modules_from_tar(artifact, "early.tar.zst", "early/lib/modules/", module_info)
    dlkm = modules_from_tar(artifact, "modules.tar.zst", "modules/", module_info)
    boot_actions = recipe["vendor_boot"]["paths"]
    dlkm_actions = recipe["filesystem"]["vendor_dlkm"]

    def inventory(actions):
        result = {}
        for path, action in actions.items():
            if path.endswith(".ko"):
                name = module_info(source.read(action["payload"]))[0]
                if name in result:
                    raise ValueError(f"{variant}: duplicate old provider {name}")
                result[name] = path
        return result

    old_early, old_dlkm = inventory(boot_actions), inventory(dlkm_actions)
    if set(old_early) != set(early):
        raise ValueError(f"{variant}: early module set changed; missing={sorted(set(old_early)-set(early))[:8]} extra={sorted(set(early)-set(old_early))[:8]}")
    if set(old_dlkm) != set(dlkm):
        raise ValueError(f"{variant}: vendor_dlkm module set changed; missing={sorted(set(old_dlkm)-set(dlkm))[:8]} extra={sorted(set(dlkm)-set(old_dlkm))[:8]}")

    extra = {}

    def put(label, actions, path, blob):
        key = "files/" + digest(blob)
        extra[key] = blob
        actions[path]["payload"] = key
        if label == "vendor_boot":
            fields = layout[label][path]
            if len(fields) != 13:
                raise ValueError(f"Unexpected CPIO metadata for {path}")
            fields[6] = len(blob)
        else:
            layout[label][path]["sha256"] = digest(blob)

    for name, path in old_early.items():
        put("vendor_boot", boot_actions, path, early[name])
    for name, path in old_dlkm.items():
        put("vendor_dlkm", dlkm_actions, path, dlkm[name])

    # Rebuild alias/softdep indexes from the newly compiled .modinfo sections.
    for label, actions, modules in (
        ("vendor_boot", boot_actions, early),
        ("vendor_dlkm", dlkm_actions, dlkm),
    ):
        aliases, softdeps = [], []
        for name, blob in sorted(modules.items()):
            _, _, module_aliases, module_softdeps = module_info(blob)
            aliases.extend(f"alias {alias} {name}" for alias in module_aliases)
            softdeps.extend(f"softdep {name} {row}" for row in module_softdeps)
        for filename, lines in (("modules.alias", aliases), ("modules.softdep", softdeps)):
            path = "lib/modules/" + filename
            if path not in actions:
                raise ValueError(f"Missing {label}/{path}")
            put(label, actions, path, (("\n".join(sorted(set(lines))) + "\n") if lines else "").encode("ascii"))

    # Keep the existing load order only if every entry still resolves.
    for label, actions, modules in (
        ("vendor_boot", boot_actions, early),
        ("vendor_dlkm", dlkm_actions, dlkm),
    ):
        load_path = "lib/modules/modules.load"
        loaded = source.read(actions[load_path]["payload"]).decode("ascii").splitlines()
        available = {name.replace("-", "_") for name in modules}
        missing = [name for name in loaded if name and name.replace("-", "_") not in available]
        if missing:
            raise ValueError(f"{variant}: {label} modules.load has missing providers: {missing[:8]}")

    recipe_blob = (json.dumps(recipe, sort_keys=True, separators=(",", ":")) + "\n").encode()
    layout_blob = (json.dumps(layout, sort_keys=True, separators=(",", ":")) + "\n").encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", allowZip64=True) as target:
        present = set()
        for info in source.infolist():
            if info.filename == "recipe.json":
                blob = recipe_blob
            elif info.filename in extra:
                blob = extra[info.filename]
            else:
                blob = source.read(info.filename)
            target.writestr(info, blob, compress_type=info.compress_type, compresslevel=1)
            present.add(info.filename)
        for name, blob in extra.items():
            if name not in present:
                target.writestr(name, blob, compress_type=zipfile.ZIP_STORED)
    return output.getvalue(), layout_blob, len(early), len(dlkm)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--rootless", required=True)
    parser.add_argument("--nova", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()

    with zipfile.ZipFile(args.source) as source:
        for name, expected in BASELINE.items():
            if digest(source.read(name)) != expected:
                raise SystemExit(f"Installer/Recovery baseline mismatch: {name}")
        parser_source = source.read("stage/module_deps.py")
        profile = json.loads(source.read("profile.json"))
    namespace = {}
    exec(compile(parser_source, "stage/module_deps.py", "exec"), namespace)
    module_info = namespace["module_info"]

    updates = {}
    for variant, artifact_path in (("rootless", args.rootless), ("nova", args.nova)):
        with zipfile.ZipFile(artifact_path) as artifact, zipfile.ZipFile(args.source) as source:
            image = artifact.read("Image")
            dtbo = artifact.read("dtbo.img")
            if digest(dtbo) != digest(source.read("hardware/HyperT.img")):
                raise ValueError(f"{variant}: DTBO differs from the verified HyperT profile")
            config = artifact.read(".config").decode("utf-8", "replace")
            for required in ("CONFIG_LTO_CLANG_THIN=y", "CONFIG_MI_DCVS_ARBI=y", "CONFIG_MARBLE_MILLET=y"):
                if required not in config:
                    raise ValueError(f"{variant}: missing {required}")
            if variant == "nova" and ("CONFIG_KSU=y" not in config or "CONFIG_KPM=y" not in config):
                raise ValueError("Nova Image lacks KSU/KPM")
            if variant == "rootless" and "CONFIG_KSU=y" in config:
                raise ValueError("Rootless Image unexpectedly contains KSU")
            cert = artifact.read("certs/signing_key.x509")
            comp_name = f"payload/{variant}/components.zip"
            layout_name = f"payload/{variant}/module-layout.json"
            component, layout, early_count, dlkm_count = rewrite_components(
                source.read(comp_name), source.read(layout_name), artifact, variant, module_info
            )
            updates[f"kernels/{variant}"] = image
            updates[comp_name] = component
            updates[layout_name] = layout
            profile.setdefault("run50836339879", {}).setdefault(variant, {}).update({
                "image": digest(image),
                "components": digest(component),
                "layout": digest(layout),
                "cert": digest(cert),
            })
            print(f"{variant}: {early_count} early + {dlkm_count} vendor_dlkm modules rebound.")

    profile["developer_actions_run"] = args.run_id
    profile["developer_commit"] = args.commit
    profile["amd_build_commit"] = AMD_COMMIT
    profile["kernel_source_commit"] = KERNEL_COMMIT
    profile["module_source_commit"] = MODULE_COMMIT
    profile["release_revision"] = "6.6.165-r1-marble-amd-patched"
    profile["patch_overlay"] = [
        "stable-6.6.165 Bluetooth fixes",
        "UFS/ICE resume rollback",
        "Legacy ALS/light_events",
        "Waipio platform Kbuild/config and Synx ipclite guard",
        "CWB idle route fix",
        "Sixzone v1.7 ABI compatibility",
        "IPA/VIDC/pinctrl softdep guards",
        "11 previously audited Marble kernel fixes",
    ]
    updates["profile.json"] = (json.dumps(profile, sort_keys=True, indent=2) + "\n").encode()

    with zipfile.ZipFile(args.source) as source, zipfile.ZipFile(args.output, "w", allowZip64=True) as target:
        for info in source.infolist():
            blob = updates.get(info.filename)
            if blob is None:
                blob = source.read(info.filename)
            target.writestr(info, blob, compress_type=info.compress_type, compresslevel=1)

    with zipfile.ZipFile(args.output) as final, zipfile.ZipFile(args.source) as original:
        if final.testzip() is not None:
            raise SystemExit("Final ZIP CRC failure")
        for name, expected in BASELINE.items():
            if digest(final.read(name)) != expected:
                raise SystemExit(f"Installer/Recovery changed: {name}")
        changed = {
            info.filename for info in original.infolist()
            if digest(original.read(info.filename)) != digest(final.read(info.filename))
        }
        allowed = {
            "kernels/nova", "kernels/rootless",
            "payload/nova/components.zip", "payload/rootless/components.zip",
            "payload/nova/module-layout.json", "payload/rootless/module-layout.json",
            "profile.json",
        }
        if not changed <= allowed:
            raise SystemExit(f"Unexpected changed ZIP members: {sorted(changed - allowed)}")
        required = allowed - {"kernels/nova", "kernels/rootless"}
        if not required <= changed:
            raise SystemExit(f"Expected package members were not updated: {sorted(required - changed)}")
    print("Final ZIP integrity and installer immutability checks passed.")
    print("SHA256:", digest(pathlib.Path(args.output).read_bytes()))
    print("SIZE:", pathlib.Path(args.output).stat().st_size)


if __name__ == "__main__":
    main()
