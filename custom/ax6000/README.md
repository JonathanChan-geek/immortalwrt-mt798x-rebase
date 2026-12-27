# 红米 AX6000：Nikki 单核心 + AdZero

在 GitHub Actions 选择 **Redmi AX6000 Nikki and AdZero firmware** 手动构建。下载 `ax6000-nikki-adzero-<run-id>`，其中有 factory/sysupgrade、同批次 APK/kmods、独立 ImageBuilder 和 `ax6000-evidence/`。

分支构建命令：`gh workflow run ax6000-honk.yml --ref codex/ax6000-nikki-adzero`。文件名沿用已注册的旧工作流入口，避免为构建更改仓库默认分支；实际执行本分支的新配置，不包含 honk。

## 设备和基础

只适用于红米 AX6000 的 **MTK U-Boot、110 MiB 单 UBI** 布局，UBI 起点 `0x600000`、长度 `0x6e00000`、保留 NMBM。不是小米 AX6000，也不是另一种 stock/ubootmod 布局。保留 Linux 6.12（当前固定 6.12.122）、闭源 mt_wifi 7.6.7.3 及现有无线编译配置，不提供强刷命令。

mt_wifi r2 修复 BTM query 零长尾数组引起的 FORTIFY 告警，保留14字节头与内核保护；r3 与 warp r2 修复 MT7986 固件加载碎片 OOM 与 RX/TX BM 清理崩溃，云端对实际准备的驱动源码运行16项 WNM 与10项 ASan/UBSan 回归用例。mtwifi-cfg-ucode r4 合并上游快配热重载与凭据日志清理，并保留 wireless-tools/iwpriv 依赖及 WHNAT 数值序列化/显式 false 修复。兼容修复不等于已证明无线吞吐提升。

## 预装功能

- Nikki 1.27.0、服务 2026.12.12-r1；唯一 Mihomo v1.19.36 with_gvisor。设备专用 APK 使用官方 ARM64 二进制，固定发布摘要作下载校验，元数据与实际核心一致。定义见 `mihomo-meta.Makefile`。
- AdZero 0.23.11、adblock-fast 1.2.4-r4，依赖由本固件一起构建。**保护和自动分流默认关闭**，不预置严格/增强 DNS。固件不含 honk、其专用 UI/标记包和独立 home-access。
- 闭源无线、EQoS、TurboACC、UPnP、wrtbwmon、ksmbd、Argon、拨号/双栈/存储工具和原有按需诊断模块。BTF、iperf3、bpftool-minimal 保留，不自启测速。

不加 SQM/CAKE 或固定带宽限制。wrtbwmon 固定 LuCI 2.0.13/后端 1.2.1-r3、默认关闭，使用 iptables-nft/ip6tables-nft，不把它的统计当作 HNAT 全流量证明。

公共底包 LAN 为 **192.168.6.1**，不含密码、订阅、Wi-Fi/PPPoE 凭据或 SSH 身份；Nikki 默认 `enabled=0`。私人版从当前单核心现网配置组装，启用 Nikki 并保留原回家、手机订阅、选组和面板，不复用旧 honk overlay。

## AdZero 怎么接入

LuCI → 服务 → AdZero。日后开启保护前，先确认当前 Nikki 模式可用；本家庭方案采用一份完整 HaGeZi Pro，不叠加同系列名单。官方适配通过 `mixin.yaml`/`nikki-rules` 添加域名 provider、DNS NXDOMAIN 策略及 Fake-IP 排除，保留原完整路由规则。core_only、禁用但非空的混入、Fake-IP whitelist 等会拒绝自动接入，不能强开绕过。

`patch-adzero-nikki.py` 修复 0.23.10 的 Nikki DNS 策略顺序：普通过滤时将原生有效策略完整保留在混入文件，并把广告拒绝策略放在宽泛的国内外 rule-set 策略前。使用原生覆盖选项和 AdZero 的恢复日志管理 UCI 状态；暂停/关闭时恢复原策略和开关。构建准备阶段固定应用此补丁，上游代码变化时拒绝猜测套用。实机验收必须检查广告样本 A/AAAA 返回 NXDOMAIN，不能仅凭 UI 开启或 provider 条数通过。

本家庭私人部署另有 `adzero-cache-sync.sh`：仅在既有 `/etc/ax6000-private/controller.curl` 存在、且 AdZero 触发 Nikki 重启后运行。等待实际广告 provider 加载条数就绪（关闭时等待 provider 消失），再调用 Mihomo `POST /cache/dns/flush`，避免撤销放行后继续使用加载期间的旧 DNS 答案。它不清 Fake-IP 映射或连接，不增加守护进程/定时任务；公共部署无私人认证文件时保持原路径。认证文件不进入本仓库。该修复已部署实机，本地构建入口已接入，尚未据此重新构建发布。

2026-11-15 本地补丁另修复 `adzero-dns` 幂等停止：先读取 procd 注册状态，未注册时不执行 stop；RPC 查询异常或真实停止失败仍报错。已在原生 ucode 中以替身服务验证六个正常/错误分支，并无重启部署现网。`test-adzero-pool-stop.py --ssh root@<router>` 只运行替身，不操作真实服务。Actions 43695501997 先于此补丁，公共产物不含本次新增逻辑；私人当前状态重组显式带入，清单记录程序覆盖。

保护开启后有同步、DNS handoff 和 tcpdump/ucode 观察进程；规则内容变化可能重启 Nikki，内容未变不会重复重载。它是广告管理能力，不是提速插件。公共固件不替用户迁移旧规则；本家庭的单独配置任务将旧广告层迁出，统一由 AdZero 管理。自动分流/严格 DNS/增强入口本构建不启用。

## 固定构建与私人打包

`versions.env`、`feeds.lock` 固定源；`wifi.config`/`config.seed` 定义设备与能力。仅复用下载和编译缓存，不复用旧固件。匹配内核模块必须使用这次构建的 APK，不强制忽略 kernel ABI 依赖。

在 Linux/WSL 解开本次 ImageBuilder，用 `make image PROFILE=xiaomi_redmi-router-ax6000-mtkuboot FILES=/absolute/private-overlay PACKAGES="... -dnsmasq"` 重组；完整包清单取本次 `ax6000-evidence/firmware-audit.json`。WSL 使用命令级 `env PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`，避免带空格 Windows PATH 干扰。私人输入与输出只留本地，不能放进公共仓库或 Actions。

不要直接复制整个旧系统。保留新包程序，对照当前网络/无线格式；不复制活跃 cache.db、旧包数据库或旧核心。私人重组核验完整 kernel FIT、全包版本、文件权限、订阅可读权限与首启服务。Actions 产物保留30天，应下载归档。

## 验收

`verify.py config` 拒绝漏包和被禁止包；`verify.py artifacts` 读取实际镜像的 kernel/BTF/分区/包/模块/ELF，使用 QEMU 运行 ARM64 Mihomo `-v`，确认 AdZero 默认关闭及 honk 文件不存在。`verify-imagebuilder.py` 实际注入无秘密标记并检查包集合与内核不变。命令通过 pipefail 传递失败，上传不能掩盖失败。

离线通过表示构建候选合格。刷机、客户端过滤、Wi-Fi 稳定性、HNAT 吞吐和手机公网回家属于后续实机验收，不能用构建绿色状态代替。

## 维护构建与零成本加速

本维护分支固定滚动在 `ax6000-build`（当前合入上游 `0d8b624d`，Linux 6.12.122、`dnsmasq 2.93-r6`/`openssl 3.5.10`/`dropbear 2026.95`/`procd`/`ustream-ssl` 安全修复、OpenWrt `v25.12.7` 与 2026-12-18 MTK Feeds / 20+ 项 `mt_wifi 7.6.7.3` 无线协议安全补丁），并固化已实机验证的 `mt_wifi r3` / `warp r2` 热重载修复、`mtwifi-cfg-ucode r4`、`Nikki 1.27.0`、`Mihomo 1.19.36`、`yq 4.54.1` 与 `AdZero 0.23.11` 补丁。

全免费构建加速体系：
- **削减无效编译**：`yq.Makefile` 使用官方静态 ARM64 二进制（消除整套 `golang-bootstrap` + `golang1.26` 编译）；关闭交叉 `CONFIG_GDB`、`CONFIG_BPF_TOOLCHAIN_NONE=y` 与 8 个非本机的 `trusted-firmware-a-mt798*-ram-*`。
- **跨分支永不过期 Release 持久缓存**（`cache-sync.sh`，tag `ax6000-build-cache`）：仅在全部门禁通过后更新 `dl`、6 GiB zstd 压缩 `.ccache`、以及按严格源码/配置指纹隔离的 `tools`（升内核仍命中）与 `toolchain`（同内核命中）。绝不缓存 `build_dir/target-*`、`staging_dir/target-*`、rootfs 或私人数据。
- **SDK + ImageBuilder 1～2 分钟快轨升级**（`fast-update.sh`，底座发布至 `ax6000-base-latest`）：开启 `CONFIG_SDK=y`。仅升级 Mihomo/Nikki/AdZero/yq 等用户态包且内核/上游不变时，可将 `build-mode.env` 切换为 `BUILD_MODE=fast` 触发快轨；若内核变化则自动拒绝并要求完整构建。

每次构建记录 runner CPU/内存和 ccache 实际命中统计。仅更新私人配置、订阅或 AdZero 设置时，应直接复用已验收的同批次 ImageBuilder 重组，不触发整套工具链/内核编译。内核/驱动变化才需要新的完整底包。
