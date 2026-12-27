#!/usr/bin/env bash
# Zero-cost cross-branch persistent build cache and base-release publisher
# backed by GitHub Releases (no 7-day expiry, no sibling-branch isolation).
# Never caches build_dir/target-*, staging_dir/target-*, bin/, rootfs, or private data.
set -euo pipefail

TOP="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$TOP"

CACHE_TAG="${AX6000_CACHE_TAG:-ax6000-build-cache}"
BASE_TAG="${AX6000_BASE_TAG:-ax6000-base-latest}"
REPO="${GITHUB_REPOSITORY:-}"

compute_keys() {
  test -f .config || { echo "Run prepare.sh before cache-sync.sh" >&2; exit 1; }
  local os_id host_gcc
  os_id="$(. /etc/os-release 2>/dev/null && echo "${ID:-linux}-${VERSION_ID:-unknown}" || echo unknown)"
  host_gcc="$(gcc -dumpfullversion -dumpversion 2>/dev/null || echo unknown)"
  TOOLS_KEY="$({
    echo "schema=v1"
    echo "pwd=$TOP"
    echo "os=$os_id"
    echo "host_gcc=$host_gcc"
    git rev-parse HEAD:tools HEAD:include HEAD:scripts
    grep -E '^CONFIG_(DEVEL|CCACHE|BPF_TOOLCHAIN|HOST_|USE_LLVM|SDK|IB)' .config | sort
  } | sha256sum | cut -c1-16)"
  TOOLCHAIN_KEY="$({
    echo "schema=v1"
    echo "tools=$TOOLS_KEY"
    git rev-parse HEAD:toolchain
    cat target/linux/generic/kernel-6.12
    grep -E '^CONFIG_(ARCH|CPU_TYPE|TARGET_mediatek|GCC|BINUTILS|MUSL|LIBC|GDB|TOOLCHAIN|USE_MUSL|KERNEL_VERSION)' .config | sort
  } | sha256sum | cut -c1-16)"
  export TOOLS_KEY TOOLCHAIN_KEY
}

have_gh_release_access() {
  command -v gh >/dev/null 2>&1 && [ -n "$REPO" ] && [ -n "${GH_TOKEN:-${GITHUB_TOKEN:-}}" ]
}

ensure_release() {
  local tag="$1" title="$2" notes="$3" prerelease="$4"
  if gh release view "$tag" -R "$REPO" >/dev/null 2>&1; then
    return 0
  fi
  local flags=()
  if [ "$prerelease" = "1" ]; then
    flags+=(--prerelease)
  fi
  gh release create "$tag" -R "$REPO" \
    --target "${GITHUB_SHA:-$(git rev-parse HEAD)}" \
    --title "$title" \
    --notes "$notes" \
    "${flags[@]}"
}

download_asset() {
  local tag="$1" pattern="$2" dest="$3"
  mkdir -p "$dest"
  gh release download "$tag" -R "$REPO" -p "$pattern" -D "$dest" --clobber >/dev/null 2>&1
}

touch_future() {
  local offset="$1"; shift
  local ts
  ts="$(date -u -d "+${offset} seconds" +%Y%m%d%H%M.%S)"
  touch -t "$ts" "$@"
}

prepare_empty_target_staging() {
  local sdir="staging_dir/target-aarch64_cortex-a53_musl"
  local bdir="build_dir/target-aarch64_cortex-a53_musl"
  mkdir -p "$sdir/bin" "$sdir/lib" "$sdir/stamp" "$sdir/usr/include" "$sdir/usr/lib" "$bdir/stamp"
  touch "$sdir/.prepared"
}

cmd_keys() {
  compute_keys
  echo "TOOLS_KEY=$TOOLS_KEY"
  echo "TOOLCHAIN_KEY=$TOOLCHAIN_KEY"
}

cmd_restore() {
  compute_keys
  echo "Cache keys: TOOLS_KEY=$TOOLS_KEY TOOLCHAIN_KEY=$TOOLCHAIN_KEY"
  if ! have_gh_release_access; then
    echo "GitHub Release cache unavailable (no gh/token/repo); continuing without remote restore."
    return 0
  fi
  if ! gh release view "$CACHE_TAG" -R "$REPO" >/dev/null 2>&1; then
    echo "No existing $CACHE_TAG release yet; cold build will populate it after verification."
    return 0
  fi

  local tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN

  # Create tmp/.build before touching restored stamps so make honors them.
  make prereq >/dev/null

  # 1. Restore downloads (non-destructive merge)
  if download_asset "$CACHE_TAG" "ax6000-dl.tar.zst" "$tmp"; then
    mkdir -p dl
    if tar --zstd -xf "$tmp/ax6000-dl.tar.zst" --skip-old-files 2>/dev/null; then
      echo "DL_CACHE=hit ($(du -sh dl | cut -f1))"
    else
      echo "DL_CACHE=corrupt_skipped"
    fi
    rm -f "$tmp/ax6000-dl.tar.zst"
  else
    echo "DL_CACHE=miss"
  fi

  # 2. Restore compressed ccache
  if download_asset "$CACHE_TAG" "ax6000-ccache.tar.zst" "$tmp"; then
    mkdir -p .ccache
    if tar --zstd -xf "$tmp/ax6000-ccache.tar.zst" 2>/dev/null; then
      echo "CCACHE_CACHE=hit ($(du -sh .ccache | cut -f1))"
    else
      rm -rf .ccache
      mkdir -p .ccache
      echo "CCACHE_CACHE=corrupt_cleared"
    fi
    rm -f "$tmp/ax6000-ccache.tar.zst"
  else
    echo "CCACHE_CACHE=miss"
  fi

  # 3. Restore host tools when TOOLS_KEY matches exactly
  local tools_hit=0
  local tools_asset="ax6000-tools-${TOOLS_KEY}.tar.zst"
  if download_asset "$CACHE_TAG" "$tools_asset" "$tmp"; then
    rm -rf staging_dir/host build_dir/host
    if tar --zstd -xf "$tmp/$tools_asset" \
      && [ -d staging_dir/host/stamp ] \
      && [ -d build_dir/host ] \
      && ls staging_dir/host/stamp/.tools_compile_* >/dev/null 2>&1; then
      prepare_empty_target_staging
      local now_host
      now_host="$(date -u -d '+2 seconds' +%Y%m%d%H%M.%S)"
      find -H build_dir/host staging_dir/host/stamp -type f -empty -print0 | xargs -0 -r touch -t "$now_host"
      touch -t "$now_host" staging_dir/host/.prepared staging_dir/host/stamp/.tools_compile_*
      printf '%s\n' "$TOOLS_KEY" > .ax6000-tools-restored
      tools_hit=1
      echo "TOOLS_CACHE=hit ($tools_asset)"
    else
      rm -rf staging_dir/host build_dir/host .ax6000-tools-restored
      echo "TOOLS_CACHE=corrupt_cleared"
    fi
    rm -f "$tmp/$tools_asset"
  else
    echo "TOOLS_CACHE=miss ($tools_asset)"
  fi

  # 4. Restore cross-toolchain only when TOOLS_KEY also hit and TOOLCHAIN_KEY matches exactly
  local tc_asset="ax6000-toolchain-${TOOLCHAIN_KEY}.tar.zst"
  if [ "$tools_hit" = "1" ] && download_asset "$CACHE_TAG" "$tc_asset" "$tmp"; then
    rm -rf staging_dir/toolchain-*
    if tar --zstd -xf "$tmp/$tc_asset" \
      && ls staging_dir/toolchain-*/stamp/.toolchain_compile >/dev/null 2>&1 \
      && ls staging_dir/toolchain-*/stamp/.gcc_final_installed >/dev/null 2>&1; then
      local tc_dir
      tc_dir="$(ls -d staging_dir/toolchain-* | head -n 1)"
      touch_future 3 "$tc_dir/info.mk" "$tc_dir/stamp/.gcc_final_installed"
      find -H "$tc_dir/stamp" -type f -empty -print0 | xargs -0 -r touch -t "$(date -u -d '+3 seconds' +%Y%m%d%H%M.%S)"
      touch_future 4 "$tc_dir/stamp/.toolchain_compile"
      printf '%s\n' "$TOOLCHAIN_KEY" > .ax6000-toolchain-restored
      echo "TOOLCHAIN_CACHE=hit ($tc_asset)"
    else
      rm -rf staging_dir/toolchain-* .ax6000-toolchain-restored
      echo "TOOLCHAIN_CACHE=corrupt_cleared"
    fi
    rm -f "$tmp/$tc_asset"
  else
    echo "TOOLCHAIN_CACHE=miss ($tc_asset)"
  fi
}

prune_old_prefixed_assets() {
  local tag="$1" prefix="$2" keep="$3"
  local assets
  assets="$(gh release view "$tag" -R "$REPO" --json assets --jq '.assets[].name' 2>/dev/null || true)"
  for name in $assets; do
    if [[ "$name" == ${prefix}* ]] && [ "$name" != "$keep" ]; then
      gh release delete-asset "$tag" "$name" -R "$REPO" --yes >/dev/null 2>&1 || true
    fi
  done
}

cmd_save() {
  compute_keys
  if ! have_gh_release_access; then
    echo "GitHub Release cache save skipped (no gh/token/repo)."
    return 0
  fi

  ensure_release "$CACHE_TAG" \
    "AX6000 Persistent Build Cache" \
    "Automated non-private build cache (dl, ccache, verified tools/toolchain). No household secrets." \
    1

  local tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN

  # 1. Save dl/ (fast zstd -1 since tarballs are already compressed)
  if [ -d dl ]; then
    tar -I "zstd -T0 -1" -cf "$tmp/ax6000-dl.tar.zst" dl
    local dl_bytes
    dl_bytes="$(stat -c%s "$tmp/ax6000-dl.tar.zst")"
    if [ "$dl_bytes" -lt 2040000000 ]; then
      gh release upload "$CACHE_TAG" "$tmp/ax6000-dl.tar.zst" -R "$REPO" --clobber
      echo "Saved ax6000-dl.tar.zst ($dl_bytes bytes)"
    else
      echo "WARNING: ax6000-dl.tar.zst exceeded 2 GiB ($dl_bytes bytes); skipped upload"
    fi
    rm -f "$tmp/ax6000-dl.tar.zst"
  fi

  # 2. Cleanup and save compressed ccache
  if [ -d .ccache ]; then
    if [ -x staging_dir/host/bin/ccache ]; then
      CCACHE_DIR="$TOP/.ccache" staging_dir/host/bin/ccache -c >/dev/null 2>&1 || true
    fi
    tar -I "zstd -T0 -3" -cf "$tmp/ax6000-ccache.tar.zst" .ccache
    local cc_bytes
    cc_bytes="$(stat -c%s "$tmp/ax6000-ccache.tar.zst")"
    if [ "$cc_bytes" -lt 2040000000 ]; then
      gh release upload "$CACHE_TAG" "$tmp/ax6000-ccache.tar.zst" -R "$REPO" --clobber
      echo "Saved ax6000-ccache.tar.zst ($cc_bytes bytes)"
    else
      echo "WARNING: ax6000-ccache.tar.zst exceeded 2 GiB ($cc_bytes bytes); skipped upload"
    fi
    rm -f "$tmp/ax6000-ccache.tar.zst"
  fi

  # 3. Save host tools (only staging_dir/host + empty stamp files under build_dir/host)
  local tools_asset="ax6000-tools-${TOOLS_KEY}.tar.zst"
  if [ "$(cat .ax6000-tools-restored 2>/dev/null || true)" != "$TOOLS_KEY" ] \
     && [ -d staging_dir/host/stamp ] \
     && ls staging_dir/host/stamp/.tools_compile_* >/dev/null 2>&1; then
    {
      echo "staging_dir/host"
      find build_dir/host -type f \( -empty -o -name '.*built*' -o -name '.*installed*' -o -name '.*prepared*' -o -name '.*configured*' \)
    } > "$tmp/tools.list"
    tar -I "zstd -T0 -3" -cf "$tmp/$tools_asset" -T "$tmp/tools.list"
    gh release upload "$CACHE_TAG" "$tmp/$tools_asset" -R "$REPO" --clobber
    prune_old_prefixed_assets "$CACHE_TAG" "ax6000-tools-" "$tools_asset"
    echo "Saved $tools_asset ($(stat -c%s "$tmp/$tools_asset") bytes)"
    rm -f "$tmp/$tools_asset"
  else
    echo "Host tools cache already current ($tools_asset)"
  fi

  # 4. Save cross-toolchain (staging_dir/toolchain-* only; zero target/package state)
  local tc_asset="ax6000-toolchain-${TOOLCHAIN_KEY}.tar.zst"
  if [ "$(cat .ax6000-toolchain-restored 2>/dev/null || true)" != "$TOOLCHAIN_KEY" ] \
     && ls staging_dir/toolchain-*/stamp/.toolchain_compile >/dev/null 2>&1; then
    tar -I "zstd -T0 -3" -cf "$tmp/$tc_asset" staging_dir/toolchain-*
    gh release upload "$CACHE_TAG" "$tmp/$tc_asset" -R "$REPO" --clobber
    prune_old_prefixed_assets "$CACHE_TAG" "ax6000-toolchain-" "$tc_asset"
    echo "Saved $tc_asset ($(stat -c%s "$tmp/$tc_asset") bytes)"
    rm -f "$tmp/$tc_asset"
  else
    echo "Toolchain cache already current ($tc_asset)"
  fi
}

cmd_publish_base() {
  if ! have_gh_release_access; then
    echo "Base release publish skipped (no gh/token/repo)."
    return 0
  fi
  test -f bin/ax6000-evidence/firmware-audit.json
  test -f bin/ax6000-evidence/imagebuilder-audit.json

  ensure_release "$BASE_TAG" \
    "AX6000 Verified Public Base (SDK + ImageBuilder + APKs)" \
    "Latest gate-verified public AX6000 base for fast userland rebuilds. Contains no private configuration or credentials." \
    1

  local tmp
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' RETURN

  local target="bin/targets/mediatek/filogic"
  local ib sdk sysup
  ib="$(ls "$target"/*imagebuilder*.tar.zst | head -n 1)"
  sdk="$(ls "$target"/*sdk*.tar.zst | head -n 1)"
  sysup="$(ls "$target"/*xiaomi_redmi-router-ax6000-mtkuboot-squashfs-sysupgrade.bin | head -n 1)"

  # Bundle all matching APKs for offline ImageBuilder & fast-update use.
  tar -I "zstd -T0 -3" -cf "$tmp/ax6000-base-packages.tar.zst" \
    bin/targets/mediatek/filogic/packages \
    bin/packages/aarch64_cortex-a53

  cp "$ib" "$tmp/ax6000-base-imagebuilder.tar.zst"
  cp "$sdk" "$tmp/ax6000-base-sdk.tar.zst"
  cp "$sysup" "$tmp/ax6000-base-sysupgrade.bin"
  cp bin/ax6000-evidence/firmware-audit.json "$tmp/firmware-audit.json"
  cp bin/ax6000-evidence/imagebuilder-audit.json "$tmp/imagebuilder-audit.json"
  cp bin/ax6000-evidence/versions.env "$tmp/versions.env"
  cp bin/ax6000-evidence/feeds.lock "$tmp/feeds.lock"
  cp bin/ax6000-evidence/source-revision.txt "$tmp/source-revision.txt"

  gh release upload "$BASE_TAG" \
    "$tmp/ax6000-base-imagebuilder.tar.zst" \
    "$tmp/ax6000-base-sdk.tar.zst" \
    "$tmp/ax6000-base-sysupgrade.bin" \
    "$tmp/ax6000-base-packages.tar.zst" \
    "$tmp/firmware-audit.json" \
    "$tmp/imagebuilder-audit.json" \
    "$tmp/versions.env" \
    "$tmp/feeds.lock" \
    "$tmp/source-revision.txt" \
    -R "$REPO" --clobber
  echo "Published verified public base to release $BASE_TAG"
}

case "${1:-}" in
  keys) cmd_keys ;;
  restore) cmd_restore ;;
  save) cmd_save ;;
  publish-base) cmd_publish_base ;;
  *) echo "Usage: $0 keys|restore|save|publish-base" >&2; exit 2 ;;
esac
