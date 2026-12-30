# sycc 排错机制与 SylixOS ABI 避坑

## 商业版 `cc1`、物理路径与 `lcsproxy` 授权

- `sycc` 通过扫描 `cc1` 是否含 `ACOINFO_DOCKER_LICENSE` 区分商业版与非商业版（非商业版豁免 `/compiler/` 路径与 SHM 强检）。
- 商业版 `cc1` 校验 `/proc/<pid>/exe` 物理路径是否含 `/compiler/`，软链无法绕过（否则报 `license invalid`），须物理安放在 `<root>/compiler/<toolchain-dir>`。
- 商业版 `cc1` 通过 SysV SHM 键 `0x348651fe`（查 `/proc/sysvipc/shm`）联系 `lcsproxy`；缺失时先查 `systemctl status lcsproxy`。`/etc/lcsproxy/lcsproxy.conf` 为 `lcs_type = server` 时可安全卸载 `senseshield`/`virboxlcc`，但绝不可停止 `lcsproxy`。

## Base、`abi_hash` 与 `libstdc++.so` 诊断

- Base 元数据位于 `<base>/.sycc-base.json` 与 `<base>/libsylixos/<OUTDIR>/.sycc-abi.json`（无清单的存量 Base 由 `sycc` 只读探测并缓存至 `$XDG_CACHE_HOME/sycc/inferred-abi/`，不写脏源 Base）。
- 下游 `klib` 将 `abi_hash` 写入 `.sycc-klib.json`；`bsp build`/`bsp verify` 强校验 `base.abi_hash == klib.base_abi_hash`，不匹配必须重编上游。
- `base inspect` / `base build` 后置体检强检 `libstdc++.so` 非自引用且导出 `__emutls_v._ZSt11__once_call`（缺失报 `missing-libstdcxx-emutls`），并检查 `symbol.c` 无重复、`symbol.h` `SYM_TABLE_SIZE` 匹配及 `symbol.ld` 全覆盖。
- **跨 GCC 版本兼容旧 Base**：工具链 GCC 主版本高于目标 Base `libstdc++.so` 且未传 `-static-libstdc++` 时，`sycc` 会告警提示可能缺 C++20/23 或 `_GLIBCXX_ASSERTIONS` 运行时符号；需时改用 `-static-libstdc++`（勿在同一进程混用静态与动态 `libstdc++`）。x86-64 下对已 strip 且静态链接 `libstdc++` 的产物做 80-bit `long double` 扫描可能降级为告警，应在 strip 前跑 `sycc verify`。

## `sycc verify` 6 大检查域与 `--base-self-check`

- **检查域**：`elf-format`（SysV `DT_HASH`、`main` 导出；`plt-reloc-none` 无条件 `FAIL`，`dyn-reloc-none` 仅 `DF_1_PIE` 下拦截空槽）、`host-pollution`（放行多目标交叉编译的宿主 Clang/LLD/`mold` `.comment`，拦截带宿主 Linux triple 的 Clang/LLD 及全部宿主 GCC `.comment`）、`no-symver`、`symbols`（含 `.so` 隐式 `libvpmpdm.so` 池、`global`+`scoped` 传递闭包与可选 `.ko` 归因）、`x86_64-abi`（零 red-zone + 64-bit `long double` + FPU ABI）、`arm64-abi`（LP64 + `x18` 保留 + FPU ABI）。
- **`--base-self-check`**（专用于 Base 系统库自检）：
  - **绝不豁免**：x86-64 `redzone-*` 始终 `FAIL`；ARM64 强制开启 `x18` 扫描且固定 `FAIL`（覆盖 `--x18 warn|off`）；`elf-format`/`host-pollution`/`no-symver` 与自引用空壳不豁免。
  - **仅在严格前置条件下记 `INFO` 的 3 类基线项**：
    1. `known-toolchain-ld80-baseline`：`libstdc++.so`/`libstdcpp.so` 且 `x86_64-sylixos-elf-gcc -print-multi-lib` 无 `long-double-64` multilib 时的 80-bit `long double`；
    2. `base-flat-runtime-symbol`：`libstdc++.so`/`libstdcpp.so` 且目标 Base `libcextern.so` 导出 `__mb_cur_max`；
    3. `base-symbol-ld-whitelisted`：`libcextern.so` 未解析导入命中目标 Base `symbol.ld` 白名单。
- **可选 `.ko` 符号**：默认不纳入 `xsiipc.ko` 等可选模块符号，避免未加载板卡运行期报 `[ld] can not find symbol`；确认目标板已加载时传 `--allow-ko` 或配置 `build.allow_ko`。

## SylixOS ABI 与手工构建避坑

- **编译宏边界**：全架构强制 `-fsigned-char -fno-short-enums`，不私自注入 `_GNU_SOURCE` 或 `LWIP_POSIX_SOCKETS_IO_NAMES=0`。
- **App 与 `.so` 链接差异**：App 必须保持 `-Wl,-shared -fPIC -shared`（禁 `-pie`）、链接 `libvpmpdm.so` 并导出 `main`；`-fvisibility=hidden` 下脱离 `sycc` 手工构建时需给 `main` 标注 `__attribute__((visibility("default")))`。`.so` 严禁链接 `libvpmpdm.so`。
- **Clang / `ld.lld` / `mold` 关键链接标志**：勿手工移除 `--hash-style=sysv`、`--pack-dyn-relocs=none`、`--apply-dynamic-relocs`、`--no-rosegment`、`-z norelro`、`-mllvm -emulated-tls`（LoongArch64 除外）；旧版官方 GCC 10.2.1 `crtend.o` 缺失 `.ctors`/`.dtors` 0 终结符，脱离 `sycc` 跳过 `crtend0.o` 会导致真机 `_init()` 越界触发 `SIGILL`。
- **禁 GNU 哈希与符号版本**：SylixOS 加载器仅支持 SysV `DT_HASH`，不支持 `--hash-style=gnu` 与命名 `--version-script`。
- **核心架构 ABI 底线**：
  - ARM64 用户态：`-mstrict-align -ffixed-x18 -fno-omit-frame-pointer`；`.ko`：`-mgeneral-regs-only -mcmodel=large`。
  - x86-64 用户态：`-m64 -mhard-float -mlong-double-64 -mno-red-zone`；`.ko`：`-msoft-float -mno-sse* -mcmodel=large`。
- **勿手工编源 Base**：易触发 `gcc.mk` `./null` 残留、`makesymbol.sh` 宿主 `nm`/`$objsfile` 拼写错及 `libstdc++.so` 自引用空壳（`DT_NEEDED: libstdc++.so`、导出符号 `<= 20`）；统一用 `sycc base build`。部署切勿上传 `.a`/`.h`/`symbol.*` 或历史遗留 `libstdcpp.so`。
- **CMake 4.x 与系统补丁**：手工调用 `cmake` 可能受 `/usr/share/cmake-*/Modules/Platform/SylixOS*.cmake` 残留的 `CMP0017` 劫持，优先走 `sycc build` / `sycc cmake`；旧工程传 `--policy-min 3.5`（或 `[build.cmake].policy_version_minimum`）。
- **Armory 说明**：`.sycc/ARMORY_README.md` 仅面向板端使用者，不写入内部构建步骤。
