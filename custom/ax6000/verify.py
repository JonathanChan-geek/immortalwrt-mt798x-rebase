#!/usr/bin/env python3
"""Check effective configuration, then inspect the actual produced sysupgrade."""
import json
import lzma
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
from pathlib import Path

TOP = Path(__file__).resolve().parents[2]
DEVICE = "xiaomi_redmi-router-ax6000-mtkuboot"
EVIDENCE = TOP / "bin/ax6000-evidence"
PINS = dict(re.findall(r"^([A-Z_]+)=(\S+)$", (TOP / "custom/ax6000/versions.env").read_text(), re.M))
FORBIDDEN_PACKAGES = {"honk", "luci-app-honk", "luci-lib-daeuniverse",
                      "luci-i18n-daeuniverse-zh-cn", "vmlinux-btf-builtin",
                      "sqm-scripts", "luci-app-sqm", "kmod-sched-cake"}


def config(path):
    return dict(re.findall(r"^(CONFIG_\S+)=(.*)$", path.read_text(), re.M))


def check_config():
    actual = config(TOP / ".config")
    required = config(TOP / "custom/ax6000/config.seed")
    missing = {k: (v, actual.get(k)) for k, v in required.items() if actual.get(k) != v}
    assert not missing, f"defconfig dropped/changed requested settings: {missing}"
    assert actual.get("CONFIG_KERNEL_DEBUG_INFO_REDUCED") != "y"
    assert actual.get("CONFIG_TARGET_MULTI_PROFILE") != "y"
    assert actual.get("CONFIG_MTK_MT_WIFI_DRIVER_VERSION_7673") == "y"
    assert actual.get("CONFIG_GDB") != "y", "Disable unused cross gdb to speed up toolchain build"
    assert actual.get("CONFIG_BPF_TOOLCHAIN_NONE") == "y"
    assert actual.get("CONFIG_SDK") == "y"
    for name in FORBIDDEN_PACKAGES:
        assert actual.get("CONFIG_PACKAGE_" + name) not in ("y", "m"), name
    targets = [k for k, v in actual.items() if k.startswith("CONFIG_TARGET_mediatek_filogic_DEVICE_") and v == "y"]
    assert targets == [f"CONFIG_TARGET_mediatek_filogic_DEVICE_{DEVICE}"], targets
    print(f"Effective build configuration: {len(required)} required settings present")


def fdt_nodes(blob):
    magic, size, offset, strings, _, _, _, _, strings_size, struct_size = struct.unpack_from(">10I", blob)
    assert magic == 0xD00DFEED and size <= len(blob), "Invalid FDT"
    end = offset + struct_size
    names = blob[strings:strings + strings_size]
    nodes, stack = {}, []
    while offset < end:
        token, = struct.unpack_from(">I", blob, offset)
        offset += 4
        if token == 1:
            zero = blob.index(b"\0", offset)
            stack.append(blob[offset:zero].decode())
            offset = (zero + 4) & ~3
            nodes["/" + "/".join(stack[1:])] = {}
        elif token == 2:
            stack.pop()
        elif token == 3:
            length, name_offset = struct.unpack_from(">II", blob, offset)
            offset += 8
            name = names[name_offset:names.index(b"\0", name_offset)].decode()
            nodes["/" + "/".join(stack[1:])][name] = blob[offset:offset + length]
            offset = (offset + length + 3) & ~3
        elif token == 4:
            continue
        elif token == 9:
            return nodes
        else:
            raise AssertionError(f"Invalid FDT token {token}")
    raise AssertionError("FDT end token missing")


def metadata(blob):
    tail = blob[-8192:].decode("utf-8", errors="replace")
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", tail):
        try:
            value, _ = decoder.raw_decode(tail[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "supported_devices" in value:
            return value
    raise AssertionError("fwtool metadata missing")


def btf_offsets(blob):
    result = []
    for match in re.finditer(b"\x9f\xeb\x01\x00", blob):
        pos = match.start()
        if pos + 24 > len(blob):
            continue
        _, _, _, header, types, type_len, strings, string_len = struct.unpack_from("<HBB5I", blob, pos)
        if (header == 24 and type_len > 0 and string_len > 0
                and pos + header + max(types + type_len, strings + string_len) <= len(blob)
                and blob[pos + header + strings] == 0):
            result.append(pos)
    return result


def package_db(path):
    packages = {}
    for block in path.read_text().split("\n\n"):
        fields = dict(line.split(":", 1) for line in block.splitlines() if len(line) > 1 and line[1] == ":" and line[0] in "PVD")
        if "P" in fields:
            packages[fields["P"]] = fields
    return packages


def check_artifacts():
    check_config()
    target = TOP / "bin/targets/mediatek/filogic"
    images = list(target.glob(f"*-{DEVICE}-squashfs-sysupgrade.bin"))
    factories = list(target.glob(f"*-{DEVICE}-squashfs-factory.bin"))
    assert len(images) == len(factories) == 1, (images, factories)
    image, factory = images[0], factories[0]
    assert 0 < factory.stat().st_size <= 110 * 1024 * 1024
    info = metadata(image.read_bytes())
    assert info["supported_devices"] == [DEVICE.replace("xiaomi_", "xiaomi,", 1)], info
    with tarfile.open(image) as archive:
        kernels = [m for m in archive.getmembers() if m.name.endswith("/kernel")]
        roots = [m for m in archive.getmembers() if m.name.endswith("/root")]
        assert len(kernels) == len(roots) == 1
        fit = fdt_nodes(archive.extractfile(kernels[0]).read())
        root_data = archive.extractfile(roots[0]).read()
    kernels = [p for n, p in fit.items() if n.startswith("/images/") and p.get("type") == b"kernel\0"]
    dtbs = [p for n, p in fit.items() if n.startswith("/images/") and p.get("type") == b"flat_dt\0"]
    assert len(kernels) == len(dtbs) == 1
    assert kernels[0]["compression"] == b"lzma\0"
    linux = lzma.decompress(kernels[0]["data"])
    kver = PINS["KERNEL_VERSION"]
    banner = re.search(rb"Linux version [^\0\n]+", linux).group().decode()
    assert f"Linux version {kver} " in banner, banner
    btf = btf_offsets(linux)
    assert btf, "Produced kernel has no embedded BTF"
    dtb = fdt_nodes(dtbs[0]["data"])
    ubi = [p for p in dtb.values() if p.get("label") == b"ubi\0"]
    assert len(ubi) == 1 and struct.unpack(">II", ubi[0]["reg"]) == (0x600000, 0x6E00000)
    assert any("mediatek,nmbm" in p for p in dtb.values()), "NMBM missing"

    kernel_paths = list((TOP / "build_dir").glob(f"target-*/linux-mediatek_filogic/linux-{kver}/.config"))
    assert len(kernel_paths) == 1, kernel_paths
    kconf = config(kernel_paths[0])
    core = "BPF BPF_SYSCALL BPF_JIT CGROUPS CGROUP_BPF NET_SCHED NET_CLS_ACT NET_XGRESS NET_NS NETKIT DEBUG_INFO_BTF FORTIFY_SOURCE".split()
    assert all(kconf.get("CONFIG_" + name) == "y" for name in core), {name: kconf.get("CONFIG_" + name) for name in core}
    for name in "VETH NFT_QUEUE NETFILTER_NETLINK_QUEUE NET_CLS_BPF NET_ACT_BPF TUN DUMMY".split():
        assert kconf.get("CONFIG_" + name) in ("y", "m"), name

    # Test the prepared source that produced these drivers, not patch files alone.
    drivers = list((TOP / "build_dir").glob("target-*/linux-mediatek_filogic/mt_wifi"))
    assert len(drivers) == 1, drivers
    warps = list((TOP / "build_dir").glob("target-*/linux-mediatek_filogic/warp"))
    assert len(warps) == 1, warps
    query_test = json.loads(subprocess.check_output(
        [sys.executable, str(TOP / "custom/ax6000/test-wnm-query.py"), str(drivers[0])], text=True))
    reload_test = json.loads(subprocess.check_output(
        [sys.executable, str(TOP / "custom/ax6000/test-wifi-reload-safety.py"), str(drivers[0]), str(warps[0])], text=True))

    work = TOP / ".custom-audit"
    work.mkdir(exist_ok=False)
    (work / "root.squashfs").write_bytes(root_data)
    root = work / "rootfs"
    # No device nodes are needed; avoid creating /dev/console on the build host.
    subprocess.run(["unsquashfs", "-no-progress", "-d", str(root), str(work / "root.squashfs"), "etc", "usr", "lib", "bin", "sbin", "www"], check=True)
    packages = package_db(root / "lib/apk/db/installed")
    wanted = re.findall(r"^CONFIG_PACKAGE_([a-z][\w+-]*)=y$", (TOP / "custom/ax6000/config.seed").read_text(), re.M)
    absent = sorted(set(wanted) - packages.keys())
    assert not absent, f"Missing installed packages: {absent}"
    assert not FORBIDDEN_PACKAGES & packages.keys(), "Retired or unwanted package in image"
    kernel = packages["kernel"]["V"]
    for name, package in packages.items():
        if name.startswith("kmod-"):
            assert f"kernel={kernel}" in package.get("D", "").split(), (name, package)
    assert packages["kmod-mt_wifi"]["V"].startswith(f"{kver}.7.6.7.3"), packages["kmod-mt_wifi"]
    assert packages["kmod-mt_wifi"]["V"].endswith("-r3"), "Missing wifi-reload safety mt_wifi driver revision"
    assert packages["kmod-warp"]["V"].startswith(f"{kver}.20250408"), packages["kmod-warp"]
    assert packages["kmod-warp"]["V"].endswith("-r2"), "Missing wifi-reload safety warp driver revision"
    assert packages["mihomo-meta"]["V"] == PINS["MIHOMO_VERSION"] + "-r1"
    assert packages["nikki"]["V"] == "2026.12.12-r1", packages["nikki"]
    assert packages["luci-app-nikki"]["V"] == "1.27.0-r1", packages["luci-app-nikki"]
    assert packages["luci-app-adzero"]["V"] == PINS["ADZERO_TAG"].removeprefix("v") + "-r1"
    assert packages["adblock-fast"]["V"] == "1.2.4-r4"
    for path in ("usr/libexec/mihomo", "usr/bin/yq", "usr/bin/iperf3", "usr/libexec/bpftool-minimal", "usr/sbin/iwconfig"):
        binary = (root / path).read_bytes()
        assert binary[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<H", binary, 18)[0] == 183, path
    assert (root / "usr/sbin/iwpriv").is_symlink()
    assert (root / "usr/sbin/iwpriv").readlink() == Path("iwconfig")
    assert "wireless-tools" in packages["mtwifi-cfg-ucode"]["D"].split()
    assert packages["mtwifi-cfg-ucode"]["V"] == "3-r4"
    assert 'if (value == null) value = def_val;' in (root / "usr/share/ucode/mtwifi/converter.uc").read_text()
    qemu = os.environ.get("QEMU_AARCH64", "qemu-aarch64")
    core_version = subprocess.check_output(
        [qemu, str(root / "usr/libexec/mihomo"), "-v"], text=True, timeout=30).strip()
    assert "Mihomo Meta v" + PINS["MIHOMO_VERSION"] + " " in core_version, core_version
    assert "with_gvisor" in core_version, core_version
    yq_version = subprocess.check_output(
        [qemu, str(root / "usr/bin/yq"), "--version"], text=True, timeout=30).strip()
    assert f"version v{PINS['YQ_VERSION']}" in yq_version or f"version {PINS['YQ_VERSION']}" in yq_version, yq_version
    for path in ("usr/bin/honk", "usr/bin/honk-core", "etc/honk", "etc/config/honk",
                 "etc/init.d/honk", "etc/init.d/honk-feed", "etc/init.d/home-access",
                 "etc/home-access", "etc/uci-defaults/90-honk-autostart"):
        assert not (root / path).exists() and not (root / path).is_symlink(), path
    for name in ("adzero", "adblock-fast"):
        text = (root / "etc/config" / name).read_text()
        assert re.search(r"option\s+'?enabled'?\s+'?0'?(?:\s|$)", text), name
    adzero_config = (root / "etc/config/adzero").read_text()
    assert re.search(r"option\s+routing_enabled\s+'0'", adzero_config)
    assert "dns_profile" not in adzero_config and "dns_enhance" not in adzero_config
    for path in ("usr/libexec/adzero/ctl", "usr/libexec/adzero/adapter.uc",
                 "usr/share/rpcd/acl.d/luci-app-adzero.json", "etc/init.d/adzero",
                 "www/luci-static/resources/view/adzero/overview.js"):
        assert (root / path).is_file(), path
    adapter_text = (root / "usr/libexec/adzero/adapter.uc").read_text()
    assert "nikki-rules" in adapter_text
    assert "AX6000: stopping an unregistered" in adapter_text
    assert re.search(r"option\s+'?enabled'?\s+'?0'?", (root / "etc/config/nikki").read_text())
    assert re.search(r"option\s+'?enabled'?\s+'?0'?", (root / "etc/config/wrtbwmon").read_text())
    assert "192.168.6.1" in (root / "bin/config_generate").read_text()
    root_shadow = next(line for line in (root / "etc/shadow").read_text().splitlines() if line.startswith("root:"))
    assert root_shadow.split(":")[1] in ("", "!", "*"), "Image contains a preset root password"
    assert not (root / "etc/dropbear/authorized_keys").exists(), "Private SSH identity must not be preinstalled"
    module_names = {p.name for p in (root / "lib/modules").rglob("*.ko")}
    builtin = "\n".join(p.read_text() for p in (root / "lib/modules").rglob("modules.builtin"))
    for name in "veth cls_bpf act_bpf nft_queue nfnetlink_queue dummy tun mt_wifi mtk_warp mtk_warp_proxy".split():
        assert name + ".ko" in module_names or "/" + name + ".ko" in builtin, name

    sdks = list(target.glob("*sdk*.tar.zst"))
    assert len(sdks) == 1, sdks
    report = {"metadata": info, "kernel_banner": banner, "kernel_package": kernel,
              "btf_offsets_in_image": btf, "ubi_offset": "0x600000", "ubi_bytes": 110 * 1024 * 1024,
              "factory_bytes": factory.stat().st_size, "sysupgrade_bytes": image.stat().st_size,
              "packages": {name: p["V"] for name, p in sorted(packages.items())},
              "wnm_query_regression": query_test,
              "wifi_reload_safety_regression": reload_test,
              "mihomo_actual_version": core_version,
              "yq_actual_version": yq_version,
              "sdk_archive": sdks[0].name,
              "honk_absent": True, "adzero_default_disabled": True,
              "runtime_validation": "not flashed; offline checks only"}
    EVIDENCE.mkdir(exist_ok=True, parents=True)
    (EVIDENCE / "firmware-audit.json").write_text(json.dumps(report, indent=2) + "\n")
    shutil.copy2(kernel_paths[0], EVIDENCE / "kernel.config")
    (EVIDENCE / "board.dtb").write_bytes(dtbs[0]["data"])
    (EVIDENCE / "module-inventory.txt").write_text("\n".join(sorted(module_names)) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "packages"}, indent=2))
    print(f"Verified {len(packages)} installed packages and {len(module_names)} modules")
    assert work.resolve() == TOP / ".custom-audit"
    shutil.rmtree(work)


if __name__ == "__main__":
    if sys.argv[1:] == ["config"]:
        check_config()
    elif sys.argv[1:] == ["artifacts"]:
        check_artifacts()
    else:
        raise SystemExit("usage: verify.py config|artifacts")
