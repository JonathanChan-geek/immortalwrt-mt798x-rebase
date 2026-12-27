#!/usr/bin/env bash
# Fast ~1-2 min userland-only firmware update using the matching verified SDK + ImageBuilder.
# Strictly refuses to run if UPSTREAM_REV or KERNEL_VERSION differs from ax6000-base-latest.
set -euo pipefail

TOP="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$TOP"

source custom/ax6000/versions.env
source custom/ax6000/build-mode.env

BASE_TAG="${AX6000_BASE_TAG:-ax6000-base-latest}"
REPO="${GITHUB_REPOSITORY:-JonathanChan-geek/immortalwrt-mt798x-rebase}"
DEVICE="xiaomi_redmi-router-ax6000-mtkuboot"

WORK="$(mktemp -d "${TMPDIR:-/tmp}/ax6000-fast-XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

echo "=== 1. Download verified public base metadata from $BASE_TAG ==="
gh release download "$BASE_TAG" -R "$REPO" \
  -p "versions.env" \
  -p "firmware-audit.json" \
  -p "ax6000-base-sysupgrade.bin" \
  -p "ax6000-base-sdk.tar.zst" \
  -p "ax6000-base-imagebuilder.tar.zst" \
  -p "ax6000-base-packages.tar.zst" \
  -D "$WORK/base" --clobber

BASE_UPSTREAM="$(grep '^UPSTREAM_REV=' "$WORK/base/versions.env" | cut -d= -f2)"
BASE_KERNEL="$(grep '^KERNEL_VERSION=' "$WORK/base/versions.env" | cut -d= -f2)"
if [ "$BASE_UPSTREAM" != "$UPSTREAM_REV" ] || [ "$BASE_KERNEL" != "$KERNEL_VERSION" ]; then
  echo "ERROR: Base kernel/upstream changed (base=$BASE_KERNEL/$BASE_UPSTREAM vs current=$KERNEL_VERSION/$UPSTREAM_REV)." >&2
  echo "Fast mode is only valid for userland updates on the exact same kernel base; run BUILD_MODE=full." >&2
  exit 1
fi
echo "Base kernel/upstream match confirmed: $KERNEL_VERSION ($UPSTREAM_REV)"

echo "=== 2. Extract SDK and compile updated userland packages: $FAST_PACKAGES ==="
mkdir -p "$WORK/sdk" "$WORK/ib" "$WORK/pkgpool"
tar --zstd -xf "$WORK/base/ax6000-base-sdk.tar.zst" -C "$WORK/sdk"
SDK_DIR="$(find "$WORK/sdk" -mindepth 1 -maxdepth 1 -type d | head -n 1)"

cp custom/ax6000/feeds.lock "$SDK_DIR/feeds.conf"
(
  cd "$SDK_DIR"
  ./scripts/feeds update -a
  test "$(git -C feeds/adzero rev-parse HEAD)" = "$ADZERO_REV"
  test "$(git -C feeds/nikki rev-parse HEAD)" = "$NIKKI_REV"

  python3 "$TOP/custom/ax6000/test-adzero-nikki-patch.py"
  python3 "$TOP/custom/ax6000/patch-adzero-nikki.py" feeds/adzero/luci-app-adzero/root/usr/libexec/adzero/adapter.uc

  cp "$TOP/custom/ax6000/mihomo-meta.Makefile" feeds/nikki/mihomo-meta/Makefile
  grep -qx "PKG_VERSION:=$MIHOMO_VERSION" feeds/nikki/mihomo-meta/Makefile
  ./scripts/feeds update -i nikki

  cp "$TOP/custom/ax6000/yq.Makefile" feeds/packages/utils/yq/Makefile
  grep -qx "PKG_VERSION:=$YQ_VERSION" feeds/packages/utils/yq/Makefile
  ./scripts/feeds update -i packages

  ./scripts/feeds install -a
  ./scripts/feeds install -f -p nikki nikki luci-app-nikki mihomo-meta
  ./scripts/feeds install -f -p adzero luci-app-adzero
  ./scripts/feeds install -f -p packages yq

  make defconfig
  for pkg in $FAST_PACKAGES; do
    echo "--- SDK compiling $pkg ---"
    make "package/${pkg}/compile" -j"$(nproc)" V=s
  done
)

echo "=== 3. Merge rebuilt APKs into offline ImageBuilder ==="
tar --zstd -xf "$WORK/base/ax6000-base-imagebuilder.tar.zst" -C "$WORK/ib"
IB_DIR="$(find "$WORK/ib" -mindepth 1 -maxdepth 1 -type d | head -n 1)"

# Replace matching base packages in ImageBuilder's local package store with freshly built APKs.
python3 - "$SDK_DIR/bin" "$IB_DIR/packages" <<'PY'
import re
import shutil
import sys
from pathlib import Path

sdk_bin = Path(sys.argv[1])
ib_pkgs = Path(sys.argv[2])
rebuilt = sorted(sdk_bin.rglob("*.apk"))
assert rebuilt, "SDK produced no APK files"

def pkg_name(path: Path) -> str:
    m = re.match(r'^(.+)-(\d[^/]*)\.apk$', path.name)
    assert m, f"Unexpected APK filename: {path.name}"
    return m.group(1)

replaced = []
for apk in rebuilt:
    name = pkg_name(apk)
    for old in ib_pkgs.glob(f"{name}-*.apk"):
        if pkg_name(old) == name:
            old.unlink()
    shutil.copy2(apk, ib_pkgs / apk.name)
    replaced.append(apk.name)
print("Updated APKs in ImageBuilder:", ", ".join(sorted(replaced)))
PY

# Trust SDK's build signing key in ImageBuilder and rebuild local APK index (offline, no remote feeds).
if [ -d "$IB_DIR/keys" ]; then
  cp -f "$SDK_DIR"/public-key.pem "$SDK_DIR"/key-build.pub "$IB_DIR/keys/" 2>/dev/null || true
fi
: > "$IB_DIR/repositories"
if [ -x "$IB_DIR/staging_dir/host/bin/apk" ]; then
  SIGN_ARGS=()
  if [ -f "$SDK_DIR/private-key.pem" ]; then
    SIGN_ARGS=(--sign-key "$SDK_DIR/private-key.pem")
  fi
  (cd "$IB_DIR/packages" && "$IB_DIR/staging_dir/host/bin/apk" mkndx "${SIGN_ARGS[@]}" --allow-untrusted --output packages.adb *.apk)
fi

mkdir -p "$WORK/files/etc/nikki/scripts"
install -Dm755 custom/ax6000/adzero-cache-sync.sh "$WORK/files/etc/nikki/scripts/adzero-cache-sync.sh"

PACKAGES_LIST="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(" ".join(d["packages"].keys()))' "$WORK/base/firmware-audit.json")"
make -C "$IB_DIR" image \
  PROFILE="$DEVICE" \
  PACKAGES="$PACKAGES_LIST -dnsmasq" \
  FILES="$WORK/files" \
  DISABLED_SERVICES="adzero adzero-dns adblock-fast"

echo "=== 4. Stage outputs and run strict fast-update verification ==="
rm -rf bin
mkdir -p bin/targets/mediatek/filogic bin/ax6000-evidence
cp "$IB_DIR"/bin/targets/mediatek/filogic/*"$DEVICE"-squashfs-*.bin bin/targets/mediatek/filogic/
cp "$WORK/base/ax6000-base-imagebuilder.tar.zst" bin/targets/mediatek/filogic/immortalwrt-imagebuilder-mediatek-filogic.Linux-x86_64.tar.zst
cp "$WORK/base/ax6000-base-sdk.tar.zst" bin/targets/mediatek/filogic/immortalwrt-sdk-mediatek-filogic.Linux-x86_64.tar.zst

# Repack updated standalone ImageBuilder containing the newly compiled APKs so local private repacks use them!
(
  cd "$WORK/ib"
  tar -I "zstd -T0 -3" -cf "$TOP/bin/targets/mediatek/filogic/immortalwrt-imagebuilder-mediatek-filogic.Linux-x86_64.tar.zst" "$(basename "$IB_DIR")"
)

cp custom/ax6000/{versions.env,feeds.lock,wifi.config,config.seed} bin/ax6000-evidence/
git rev-parse HEAD > bin/ax6000-evidence/source-revision.txt

python3 - "$TOP" "$WORK/base/ax6000-base-sysupgrade.bin" "$WORK/base/firmware-audit.json" <<'PY'
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

top = Path(sys.argv[1])
base_sysup = Path(sys.argv[2])
base_audit = json.loads(Path(sys.argv[3]).read_text())

spec = importlib.util.spec_from_file_location("verify", top / "custom/ax6000/verify.py")
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)

target = top / "bin/targets/mediatek/filogic"
image = next(target.glob(f"*-{v.DEVICE}-squashfs-sysupgrade.bin"))
factory = next(target.glob(f"*-{v.DEVICE}-squashfs-factory.bin"))
assert 0 < factory.stat().st_size <= 110 * 1024 * 1024

def split_image(path: Path):
    with tarfile.open(path) as arc:
        k = next(m for m in arc.getmembers() if m.name.endswith("/kernel"))
        r = next(m for m in arc.getmembers() if m.name.endswith("/root"))
        return arc.extractfile(k).read(), arc.extractfile(r).read()

base_k, _ = split_image(base_sysup)
new_k, new_r = split_image(image)
assert new_k == base_k, "Fast update unexpectedly changed kernel FIT"

with tempfile.TemporaryDirectory(prefix="ax6000-fast-audit-") as td:
    work = Path(td)
    (work / "root.squashfs").write_bytes(new_r)
    root = work / "rootfs"
    subprocess.run(["unsquashfs", "-no-progress", "-d", str(root), str(work / "root.squashfs"), "etc", "usr", "lib", "bin", "sbin", "www"], check=True)
    pkgs = v.package_db(root / "lib/apk/db/installed")
    assert not v.FORBIDDEN_PACKAGES & pkgs.keys()
    # All kernel modules must remain byte-for-byte identical in version to base_audit.
    for name, ver in base_audit["packages"].items():
        if name.startswith("kmod-") or name == "kernel":
            assert pkgs[name]["V"] == ver, f"Kernel/kmod drift in fast mode: {name}"
    assert pkgs["mihomo-meta"]["V"] == v.PINS["MIHOMO_VERSION"] + "-r1"
    assert pkgs["luci-app-adzero"]["V"] == v.PINS["ADZERO_TAG"].removeprefix("v") + "-r1"
    qemu = os.environ.get("QEMU_AARCH64", "qemu-aarch64")
    core_v = subprocess.check_output([qemu, str(root / "usr/libexec/mihomo"), "-v"], text=True, timeout=30).strip()
    assert "Mihomo Meta v" + v.PINS["MIHOMO_VERSION"] + " " in core_v and "with_gvisor" in core_v, core_v
    yq_v = subprocess.check_output([qemu, str(root / "usr/bin/yq"), "--version"], text=True, timeout=30).strip()
    assert f"version v{v.PINS['YQ_VERSION']}" in yq_v or f"version {v.PINS['YQ_VERSION']}" in yq_v, yq_v
    adapter = (root / "usr/libexec/adzero/adapter.uc").read_text()
    assert "nikki-rules" in adapter and "AX6000: stopping an unregistered" in adapter
    assert (root / "etc/nikki/scripts/adzero-cache-sync.sh").is_file()
    for p in ("usr/bin/honk", "etc/config/honk", "etc/dropbear/authorized_keys"):
        assert not (root / p).exists()

    report = dict(base_audit)
    report.update({
        "factory_bytes": factory.stat().st_size,
        "sysupgrade_bytes": image.stat().st_size,
        "packages": {name: p["V"] for name, p in sorted(pkgs.items())},
        "mihomo_actual_version": core_v,
        "yq_actual_version": yq_v,
        "fast_update_mode": True,
        "kernel_fit_identical_to_base": True,
        "runtime_validation": "not flashed; offline fast-update checks only",
    })
    (top / "bin/ax6000-evidence/firmware-audit.json").write_text(json.dumps(report, indent=2) + "\n")
    print("Fast update audit passed:", core_v, "|", yq_v)
PY

python3 custom/ax6000/verify-imagebuilder.py
echo "Fast update complete!"
