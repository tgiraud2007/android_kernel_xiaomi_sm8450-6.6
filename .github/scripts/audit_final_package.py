#!/usr/bin/env python3
"""Static package audit: installer immutability, modules, KMI, configs and AVB."""
import collections
import gzip
import hashlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import zipfile

BASELINE = {
    "install.sh": "4c767d0cc62cb0496e761e77e4e11a4c38e37cb39ac34c7e6a750cacda23ca7a",
    "META-INF/com/google/android/update-binary": "973a562556e91b9c07b055c2c2ad365ed1bcd6af899dd9fbb17767541e424cdb",
    "META-INF/com/google/android/updater-script": "aadb4a21a91cf06e84560ceb7ee115f76f412747cb0bbb418e5cab51c6956aa6",
    "recovery/skyward-v4": "726f0cbf6c30bf144968c5fc0ff4a9c54c9085b6597e99cda23af165a12f5ad5",
    "recovery/skyward-avb-footer": "0173aadedb6073e1ecd4aa2a115b48b5c312799293c81360f95977bb762ade3d",
}
VM = "6.6.165-4k-marble-r1 SMP preempt mod_unload modversions aarch64"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def module_audit(blob, name):
    with tempfile.NamedTemporaryFile(suffix=".ko") as f:
        f.write(blob)
        f.flush()
        info = subprocess.check_output(["modinfo", f.name], text=True, stderr=subprocess.DEVNULL)
        fields = {}
        for line in info.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                fields.setdefault(key, []).append(value.strip())
        if fields.get("vermagic", [""])[0] != VM:
            raise ValueError(f"{name}: bad vermagic {fields.get('vermagic')}")
        if not fields.get("signer", [""])[0]:
            raise ValueError(f"{name}: unsigned module")
        raw = subprocess.check_output(["modprobe", "--dump-modversions", f.name], text=True,
                                      stderr=subprocess.DEVNULL)
        imports = []
        for line in raw.splitlines():
            crc, symbol = line.split(None, 1)
            imports.append((symbol, crc))
        return imports


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: audit_final_package.py FINAL.zip")
    path = pathlib.Path(sys.argv[1])
    with zipfile.ZipFile(path) as archive:
        if archive.testzip() is not None:
            raise SystemExit("Outer ZIP CRC failure")
        for name, expected in BASELINE.items():
            if sha(archive.read(name)) != expected:
                raise SystemExit(f"Installer/Recovery baseline changed: {name}")
        ns = {}
        exec(compile(archive.read("stage/module_deps.py"), "module_deps.py", "exec"), ns)
        module_info = ns["module_info"]
        variants = {}
        for variant in ("nova", "rootless"):
            components = zipfile.ZipFile(io.BytesIO(archive.read(f"payload/{variant}/components.zip")))
            if components.testzip() is not None:
                raise SystemExit(f"{variant}: components ZIP CRC failure")
            recipe = json.loads(components.read("recipe.json"))
            metadata = json.loads(archive.read(f"payload/{variant}/module-layout.json"))
            boot = recipe["vendor_boot"]["paths"]
            dlkm = recipe["filesystem"]["vendor_dlkm"]
            if sum(p.endswith(".ko") for p in boot) != 86:
                raise ValueError(f"{variant}: expected 86 early modules")
            if sum(p.endswith(".ko") for p in dlkm) != 441:
                raise ValueError(f"{variant}: expected 441 vendor_dlkm modules")
            inventory = {}
            crc_map = collections.defaultdict(set)
            for label, actions in (("vendor_boot", boot), ("vendor_dlkm", dlkm)):
                current = {}
                for path_name, action in actions.items():
                    if not path_name.endswith(".ko"):
                        continue
                    blob = components.read(action["payload"])
                    name, hard, aliases, soft = module_info(blob)
                    if name in current:
                        raise ValueError(f"{variant}/{label}: duplicate module {name}")
                    current[name] = {"hard": hard, "soft": soft}
                    for symbol, crc in module_audit(blob, name):
                        crc_map[symbol].add(crc)
                inventory[label] = current
                load = components.read(actions["lib/modules/modules.load"]["payload"]).decode().splitlines()
                absent = [x for x in load if x and x.replace("-", "_") not in current]
                if absent:
                    raise ValueError(f"{variant}/{label}: modules.load misses {absent[:8]}")
            conflicts = {symbol: values for symbol, values in crc_map.items() if len(values) > 1}
            if conflicts:
                raise ValueError(f"{variant}: conflicting imported CRCs {list(conflicts)[:8]}")
            soft = components.read(dlkm["lib/modules/modules.softdep"]["payload"]).decode().splitlines()
            for row in soft:
                if not row.startswith("softdep "):
                    continue
                tokens = row.split()
                for dep in tokens[2:]:
                    if dep not in ("pre:", "post:") and dep.replace("-", "_") not in (set(inventory["vendor_dlkm"]) | set(inventory["vendor_boot"])):
                        raise ValueError(f"{variant}: unresolved softdep {dep} in {row}")
            resolved = ns["resolve_components"](
                components, recipe, metadata, None,
                lambda z, action: z.read(action["payload"])
            )
            resolved_early = {
                module_info(resolved.read(action["payload"]))[0]
                for p, action in boot.items() if p.endswith(".ko")
            }
            for p, action in boot.items():
                if p.endswith(".ko"):
                    _, hard, _, _ = module_info(resolved.read(action["payload"]))
                    if any(dep not in resolved_early for dep in hard):
                        raise ValueError(f"{variant}: early module dependency not promoted: {p}")
            image = archive.read(f"kernels/{variant}")
            start = image.index(b"IKCFG_ST") + 8
            end = image.index(b"IKCFG_ED", start)
            config = gzip.decompress(image[start:end]).decode()
            required = ("CONFIG_LTO_CLANG_THIN=y", "CONFIG_MI_DCVS_ARBI=y",
                        "CONFIG_MARBLE_MILLET=y", "CONFIG_SCHED_WALT=m",
                        "CONFIG_ZRAM_WRITEBACK=y", "# CONFIG_MI_WIRELESS is not set")
            absent = [x for x in required if x not in config]
            if absent:
                raise ValueError(f"{variant}: embedded config misses {absent}")
            if variant == "nova" and ("CONFIG_KSU=y" not in config or "CONFIG_KPM=y" not in config):
                raise ValueError("Nova config lacks KSU/KPM")
            if variant == "rootless" and "CONFIG_KSU=y" in config:
                raise ValueError("Rootless config contains KSU")
            variants[variant] = (inventory, dict(crc_map))
            print(f"{variant}: 86 early + 441 vendor_dlkm; signatures, vermagic, dependencies, CRCs and config OK.")
        nova, rootless = variants["nova"], variants["rootless"]
        if set(nova[0]["vendor_boot"]) != set(rootless[0]["vendor_boot"]) or set(nova[0]["vendor_dlkm"]) != set(rootless[0]["vendor_dlkm"]):
            raise ValueError("Nova/Rootless module sets differ")
        if nova[1] != rootless[1]:
            raise ValueError("Nova/Rootless imported KMI CRC maps differ")
        print("Nova/Rootless module sets and imported CRC maps match.")

        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            avbtool = td / "avbtool.py"
            avbtool.write_bytes(archive.read("stage/avbtool.py"))
            dtbo = td / "HyperT.img"
            dtbo.write_bytes(archive.read("hardware/HyperT.img"))
            subprocess.run([sys.executable, str(avbtool), "verify_image", "--image", str(dtbo)], check=True)
            recovery = td / "recovery.img"
            recovery.write_bytes(archive.read("recovery/skyward-v4") + b"\0" * 40 + archive.read("recovery/skyward-avb-footer"))
            subprocess.run([sys.executable, str(avbtool), "verify_image", "--image", str(recovery)], check=True)
        print("AVB: HyperT DTBO and Skyward Recovery verified.")
    print("ALL STATIC PACKAGE CHECKS PASSED. Device runtime/boot test remains required.")


if __name__ == "__main__":
    main()
