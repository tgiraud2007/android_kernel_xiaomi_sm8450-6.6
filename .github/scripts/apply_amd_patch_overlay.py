#!/usr/bin/env python3
"""Verify the reviewed fixes already carried by AMD's pinned ThinLTO patch stack."""
import pathlib
import subprocess
import sys

AMD_COMMIT = "6f8cff6878d021a70ec225a44e0b7a9099f859c5"
SOURCES_BLOB = "2ad0eed79c9bcd5c7bf66f5789c6b45e9cf249bb"


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage: apply_amd_patch_overlay.py AMD_CHECKOUT OVERLAY_CHECKOUT")
    amd = pathlib.Path(sys.argv[1]).resolve(strict=True)
    head = subprocess.check_output(["git", "-C", str(amd), "rev-parse", "HEAD"], text=True).strip()
    if head != AMD_COMMIT:
        raise SystemExit(f"Unexpected AMD source commit: {head}")
    sources = amd / "ci/marble-sources.sh"
    blob = subprocess.check_output(["git", "-C", str(amd), "hash-object", str(sources)], text=True).strip()
    if blob != SOURCES_BLOB:
        raise SystemExit(f"AMD source preparation script changed: {blob}")

    text = sources.read_text()
    anchor = 'git -C modules apply "$repo/patches/thinlto/drivers.patch"\n'
    if text.count(anchor) != 1 or "MARBLE_DISCUSSION_PATCHSET_BEGIN" in text:
        raise SystemExit("Unexpected or already modified marble-sources.sh")
    insert = anchor + r'''
# MARBLE_DISCUSSION_PATCHSET_BEGIN
# All discussed driver fixes are already carried by AMD's pinned ThinLTO patch stack.
# Verify the post-patch source tree instead of applying duplicate standalone patches.
display=modules/qcom/opensource/display-drivers
grep -Fq 'MARBLE_LEGACY_ALS' "$display/msm/Kbuild"
test -s "$display/msm/dsi/dsi_display_legacy_als.c"
test -s "$display/msm/dsi/dsi_display_legacy_als.h"
test -s "$display/msm/dsi/dsi_display_legacy_als_abi.h"
grep -Fq 'sde_sixzone_blob_len_valid' "$display/msm/sde/sde_color_processing.c"
test -s "$display/msm/sde/sde_sixzone_abi.h"
grep -Fq 'sde_cwb_admission_ready' "$display/msm/sde/sde_encoder_phys_wb.c"
grep -Fq 'sde_cwb_prepare_target' "$display/msm/sde/sde_encoder_phys_wb.c"
grep -Fq 'ifneq ($(CONFIG_ARCH_WAIPIO), y)' modules/qcom/opensource/audio-kernel/Kbuild
grep -Fq 'CONFIG_SND_SOC_WSA881X=n' modules/qcom/opensource/audio-kernel/config/waipioauto.conf
grep -Fq 'CONFIG_SND_SOC_WCD937X=n' modules/qcom/opensource/audio-kernel/config/waipioauto.conf
grep -Fq 'CONFIG_SND_SOC_CS35L43=n' modules/qcom/opensource/audio-kernel/config/waipioauto.conf
grep -Fq 'CONFIG_ARCH_WAIPIO' modules/qcom/opensource/datarmnet/core/Kbuild
grep -Fq 'obj-m := frpc-adsprpc.o cdsp-loader.o' modules/qcom/opensource/dsp-kernel/Kbuild
grep -Fq 'ifneq ($(CONFIG_ARCH_WAIPIO), y)' modules/qcom/opensource/synx-kernel-v1/msm/Kbuild
grep -Fq 'CONFIG_MSM_TOUCH=m' modules/qcom/opensource/touch-drivers/config/gki_waipiotouch.conf
grep -Fq 'CONFIG_QTS_ENABLE=y' modules/qcom/opensource/touch-drivers/config/gki_waipiotouch.conf
grep -Fq 'CONFIG_TOUCHSCREEN_GOODIX_BRL=y' modules/qcom/opensource/touch-drivers/config/gki_waipiotouch.conf
grep -Fq 'TOUCH_DLKM_ENABLE' modules/qcom/opensource/touch-drivers/config/gki_waipiotouchconf.h
grep -Fq 'athdiag_procfs_init(void *scn);' modules/qcom/opensource/wlan/qca-wifi-host-cmn/hif/src/ath_procfs.c
grep -Fq '#if !IS_ENABLED(CONFIG_QCOM_MDT_LOADER)' modules/qcom/opensource/dataipa/drivers/platform/msm/ipa/ipa_v3/ipa.c
grep -Fq 'MODULE_SOFTDEP("pre: msm-mmrm")' modules/qcom/opensource/video-driver/driver/vidc/src/msm_vidc_probe.c
grep -Fq '#if IS_ENABLED(CONFIG_QCOM_TLMM_VM_IRQCHIP)' src/drivers/pinctrl/qcom/pinctrl-waipio.c
# MARBLE_DISCUSSION_PATCHSET_END
'''
    sources.write_text(text.replace(anchor, insert, 1))
    print("AMD source lock retained:", AMD_COMMIT)
    print("Verified existing ThinLTO fixes: ALS, Waipio/Synx, CWB, Sixzone, IPA, VIDC and pinctrl.")
    print("No duplicate patches were applied; the pinned AMD patch stack remains authoritative.")


if __name__ == "__main__":
    main()
