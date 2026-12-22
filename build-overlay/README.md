# Marble 6.6.165 patch audit overlay

The builder is pinned to AMD178B/Marble-6.6-Porting commit
6f8cff6878d021a70ec225a44e0b7a9099f859c5. Kernel and external-module sources
remain pinned by its upstream-lock.json.

Important: the AMD builder's existing patches/thinlto/drivers.patch already
contains the Marble-specific display/platform fix set:
- Legacy ALS/light_events and ABI files.
- CWB idle/writeback route handling.
- Sixzone v1.7 ABI length compatibility.
- Waipio audio, rmnet, DSP, touch and WLAN build/config corrections.
- Synx ipclite Waipio guard.
- IPA and VIDC softdep corrections.
- Additional DSI/AOD/brightness/ESD/panel-lock fixes.

The overlay keeps reference copies of the corresponding standalone AMD patch
files, but does not apply them a second time. ci/marble-sources.sh asserts that
the post-ThinLTO source tree contains every required marker. This avoids
duplicate-hunk failures and preserves the exact tested AMD patch ordering.

Bluetooth and UFS/ICE fixes are also applied by the AMD source-preparation
script. Eleven previously audited Marble kernel fixes are already present in
the pinned kernel source.

The generic pinctrl softdep hunk is not applied: pinctrl-waipio.c does not
exist in either pinned source repository. The build must pass the unchanged
441-module inventory, signer/CMS, vermagic, KMI/CRC, DTBO, and final package
audits before a ZIP is published.
