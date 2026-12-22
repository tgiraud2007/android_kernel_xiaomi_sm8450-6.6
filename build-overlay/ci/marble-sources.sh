#!/usr/bin/env bash
set -euo pipefail
: "${GITHUB_WORKSPACE:?}" "${RUNNER_TEMP:?}"
repo=$GITHUB_WORKSPACE
root=$RUNNER_TEMP/marble
mkdir -p "$root"
cd "$root"
lock() { jq -er --arg name "$1" --arg field "$2" '.sources[$name][$field]' "$repo/config/upstream-lock.json"; }
nova_lock() { jq -er --arg name "$1" --arg field "$2" '.[$name][$field]' "$repo/config/nova-lock.json"; }
fetch_pinned() {
    local dir=$1 url=$2 rev=$3
    git init -q "$dir"
    for delay in 2 8 16; do
        git -C "$dir" fetch -q --depth=1 --no-tags "$url" "$rev" && break
        sleep "$delay"
    done
    git -C "$dir" checkout -q --detach "$rev"
    test "$(git -C "$dir" rev-parse HEAD)" = "$rev"
}
fetch_source() { fetch_pinned "$1" "$(lock "$2" url)" "$(lock "$2" revision)"; }
fetch_source src kernel
fetch_source modules vendor_modules
ln -s src sm8450
git -C src apply --index "$repo/patches/kernel/stable-6.6.165.patch"
test "$(git -C src write-tree)" = "$(jq -r '.stable.merged_tree' "$repo/config/upstream-lock.json")"
grep -qx 'SUBLEVEL = 165' src/Makefile
git -C src apply "$repo/patches/kernel/ufs-resume.patch"
git -C src apply --exclude='KernelSU/*' "$repo/patches/kernel/seccomp-detached-filter.patch"
git -C src apply "$repo/patches/thinlto/kernel.patch"
git -C src apply "$repo/patches/thinlto/mihw-memlat.patch"
test ! -e src/drivers/mihw
test ! -e src/include/linux/mihw_memlat.h
cp -R "$repo/drivers/mihw" src/drivers/
cp "$repo/include/linux/mihw_memlat.h" src/include/linux/
sha256sum --quiet -c "$repo/config/mihw-sources.sha256"
git -C modules apply "$repo/patches/drivers/0001-0002-group-e.mbox"
# The patch has three trailing blank-line warnings under Git 2.56; they are non-functional.
git -C modules apply --whitespace=nowarn "$repo/patches/thinlto/drivers.patch"
sha256sum --quiet -c "$repo/config/thinlto-sources.sha256"

# The pinned AMD ThinLTO driver patch already carries the complete Marble
# display/platform fix set. Verify its post-patch tree; never apply duplicate
# patches on top of it (the same hunks are present in the reference patch files).
test -s modules/qcom/opensource/display-drivers/msm/dsi/dsi_display_legacy_als.c
test -s modules/qcom/opensource/display-drivers/msm/dsi/dsi_display_legacy_als.h
test -s modules/qcom/opensource/display-drivers/msm/dsi/dsi_display_legacy_als_abi.h
grep -q 'MARBLE_LEGACY_ALS' modules/qcom/opensource/display-drivers/msm/Kbuild
grep -q 'dsi_legacy_als_notify' modules/qcom/opensource/display-drivers/msm/dsi/dsi_display_legacy_als.c
grep -q 'cstate->cwb_enc_mask' modules/qcom/opensource/display-drivers/msm/sde/sde_encoder_phys_wb.c
grep -q 'sde_sixzone_blob_len_valid' modules/qcom/opensource/display-drivers/msm/sde/sde_color_processing.c
grep -q 'CONFIG_ARCH_WAIPIO' modules/qcom/opensource/datarmnet/core/Kbuild
grep -Fq 'obj-m := frpc-adsprpc.o cdsp-loader.o' modules/qcom/opensource/dsp-kernel/Kbuild
grep -q 'ifneq ($(CONFIG_ARCH_WAIPIO), y)' modules/qcom/opensource/synx-kernel-v1/msm/Kbuild
grep -q 'CONFIG_SND_SOC_WSA881X=n' modules/qcom/opensource/audio-kernel/config/waipioauto.conf
grep -q 'CONFIG_SND_SOC_WCD937X=n' modules/qcom/opensource/audio-kernel/config/waipioauto.conf
grep -q 'CONFIG_SND_SOC_CS35L43=n' modules/qcom/opensource/audio-kernel/config/waipioauto.conf
grep -q 'CONFIG_TOUCHSCREEN_GOODIX_BRL=y' modules/qcom/opensource/touch-drivers/config/gki_waipiotouch.conf
grep -q 'int athdiag_procfs_init(void *scn);' modules/qcom/opensource/wlan/qca-wifi-host-cmn/hif/src/ath_procfs.c
grep -q '!IS_ENABLED(CONFIG_QCOM_MDT_LOADER)' modules/qcom/opensource/dataipa/drivers/platform/msm/ipa/ipa_v3/ipa.c
grep -q 'MODULE_SOFTDEP("pre: arm_smmu")' modules/qcom/opensource/dataipa/drivers/platform/msm/ipa/ipa_v3/ipa.c
grep -q 'MODULE_SOFTDEP("pre: msm-mmrm")' modules/qcom/opensource/video-driver/driver/vidc/src/msm_vidc_probe.c
git -C src apply "$repo/patches/kernel/marble-fp.patch"
cp "$repo/drivers/input/fingerprint/xiaomi_fingerprint.c" src/drivers/input/fingerprint/
case "$VARIANT" in
nova)
    # The Nova variant builds the builtin-new branch. It is a single-unit
    # kernel/ tree, not the old drivers/kernelsu Kbuild layout, so the
    # in-tree drivers/kernelsu slot becomes a symlink to it.
    fetch_pinned src/Nova "$(nova_lock nova url)" "$(nova_lock nova revision)"
    echo "$(nova_lock nova maintenance_patch_sha256)  $repo/$(nova_lock nova maintenance_patch)" |
        sha256sum --quiet -c -
    git -C src/Nova apply "$repo/$(nova_lock nova maintenance_patch)"
    test -d src/drivers/kernelsu && test ! -L src/drivers/kernelsu
    mv src/drivers/kernelsu "$root/unused-kernelsu"
    ln -s ../Nova/kernel src/drivers/kernelsu
    test src/drivers/kernelsu/Makefile -ef src/Nova/kernel/Makefile
    test src/drivers/kernelsu/ksu.c -ef src/Nova/kernel/ksu.c
    grep -qx 'int __init ksu_init(void)' src/Nova/kernel/ksu.c
    grep -qx 'config KSU_MANUAL_HOOK' src/Nova/kernel/Kconfig
    echo "$(nova_lock susfs patch_sha256)  $repo/$(nova_lock susfs patch)" |
        sha256sum --quiet -c -
    git -C src apply "$repo/$(nova_lock susfs patch)"
    test -f src/fs/susfs.c
    ;;
rootless) ;;
*) exit 2 ;;
esac
git -C src apply "$repo/patches/kernel/marble-millet.patch"
cp "$repo/drivers/android/"{marble_millet.c,millet_wire.h} src/drivers/android/
git -C src apply "$repo/patches/kernel/icc-debugfs.patch"
git -C src apply "$repo/patches/kernel/marble-minet.patch"
cp "$repo/net/"{marble_flow.h,marble_minet.c,marble_miwill.c} src/net/
cp "$repo/config/kernels/abi_symbollist.raw" src/
mkdir out
fragments=("$repo/config/kernels/$VARIANT.config" "$repo/config/kernels/marble66-thin.fragment")
if [ "$VARIANT" = nova ]; then
    fragments+=("$repo/config/kernels/nova-full.fragment")
fi
bash src/scripts/kconfig/merge_config.sh -m -O out "${fragments[@]}"

url=$(lock clang url)
rev=$(lock clang revision)
tc=$(lock clang toolchain)
mkdir -p "llvm/$tc"
if curl -fLsS --retry 2 --connect-timeout 20 --max-time 420 \
    "$url/+archive/$rev/$tc.tar.gz" -o clang.tar.gz && tar -xzf clang.tar.gz -C "llvm/$tc"; then
    bin="$root/llvm/$tc/bin"
else
    git init -q prebuilt
    git -C prebuilt fetch --filter=blob:none --depth=1 --no-tags "$url" "$rev"
    git -C prebuilt remote add aosp "$url"
    git -C prebuilt config remote.aosp.promisor true
    git -C prebuilt config remote.aosp.partialclonefilter blob:none
    git -C prebuilt checkout "$rev" -- "$tc"
    bin="$root/prebuilt/$tc/bin"
fi
"$bin/clang" --version | tee clang-version.txt
grep -F 'r510928' clang-version.txt
for tool in ld.lld llvm-ar llvm-nm llvm-objcopy llvm-strip; do test -x "$bin/$tool"; done
echo "$bin" >> "$GITHUB_PATH"
