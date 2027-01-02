---
name: colab-strata
description: >-
  管理通过 Google Colab GPU 与 GCP G4（RTX PRO 6000 Blackwell）运行 Strata 远程推理服务并接入 Tailscale、本地 Magpie 与远端 pi 的自动化环境（colab_strata.py / gcp_strata.py）。
  触发场景：启停/状态巡检/切换 Colab GPU 实例（A100 80G/G4/H100）或 GCP G4 Spot + Hyperdisk 实例、部署或切换 NemoChonk 或 Muse-Glimmer-1.5-30B 无审查模型、排查 GCP GPU 配额锁死与支持工单路径、同步本地 Magpie 远程供应商或远端主机 pi、排查 Tailscale 连通/ACL 隔离/控制面残留节点、分析远端 Strata 延迟与吞吐。
  不用于本地 localhost:8080 的 Strata 模型管理（不改本地 strata 供应商与本地切换配置），也不用于 SylixOS 开发板任务。
---

# Colab + Strata 远程推理运维

## 工具入口与凭据边界

- 脚本目录由 `colab_strata.py`（主 CLI：`models` / `provision` / `deploy` / `connect-magpie` / `connect-pi` / `up` / `status` / `tailscale-cleanup` / `down`）、`colab-mcp-proxy.py`（Colab 官方托管 MCP stdio 代理）和 `workflow.py`（编排脚本）组成，零第三方依赖，运行时加 `-B` 避免残留 `__pycache__`。
- GCP 入口为同目录 `gcp_strata.py`（子命令：`models` / `quotas` / `create` / `start` / `stop` / `deploy` / `connect-magpie` / `connect-pi` / `up` / `status` / `tailscale-cleanup` / `down`），复用 `colab_strata.py` 与 `~/.config/colab-mcp/credentials.json`（需含 `cloud-platform` scope），独立状态与专用 SSH 密钥位于 `~/.config/gcp-strata/`。
- 凭据与状态文件（严禁打印明文）：
  - Colab OAuth：`~/.config/colab-mcp/credentials.json`
  - 运行状态：`~/.config/colab-strata/state.json`
  - Tailscale 控制面 API Key：环境变量 `TAILSCALE_API_KEY`（Windows 下同时兜底读取用户/系统注册表，兼容 `~/.config/colab-strata/tailscale.json`）

## 常用命令

```powershell
# 查看已注册模型（nemochonk / glimmer）与默认卡型顺位
python -B colab_strata.py models

# 检查在线实例、端点健康与 Magpie 状态
python -B colab_strata.py status

# 一键启动（默认 --access auto 自动走 Tailscale + tag:colab-strata，A100 上默认 --sm80-patch auto 自动启用补丁引擎并缓存）
python -B colab_strata.py up --model CHiPS-Ultra --context 256k --pi-host <ssh-host>
python -B colab_strata.py up --model CHiPS-Q8_0 --context 256k --pi-host <ssh-host>
python -B colab_strata.py up --model CHiPS-UD-Q4_K_XL --context 256k --kv q8_0 --draft-k 8 --pi-host <ssh-host>

# 原地重部署（不销毁实例、免重下已存在的权重；Glimmer 默认 --slot-cache-mib 32768、--sm80-patch auto，传 off/0 关闭，--sm80-rebuild 强制重编）
python -B colab_strata.py deploy --model CHiPS-Ultra --context 256k
python -B colab_strata.py deploy --model CHiPS-UD-Q4_K_XL --context 256k --kv q8_0 --slot-cache-mib 32768 --draft-k 8

# 单独同步本地 Magpie 或远端 pi
python -B colab_strata.py connect-magpie
python -B colab_strata.py connect-pi --ssh-host <ssh-host>

# 管理低频 execute_code 保活（Windows 计划任务 ColabStrataKeepalive，默认每 600s 一次、上限 6h）
python -B colab_strata.py keepalive start
python -B colab_strata.py keepalive status
python -B colab_strata.py keepalive stop

# 停机销毁并清理 Tailscale 控制面节点与本地 Magpie 供应商（务必核验 remaining_runtimes=[]、remaining=[] 与 magpie_provider_cleanup.remaining=false）
python -B colab_strata.py down

# 仅清理 Tailscale 控制面残留节点
python -B colab_strata.py tailscale-cleanup

# GCP G4：查询配额与可用区、一键建机/开机部署、停机保盘、变配开机与删机
python -B gcp_strata.py quotas
python -B gcp_strata.py up --model CHiPS-Q8_0 --context 256k --pi-host <ssh-host>
python -B gcp_strata.py stop
python -B gcp_strata.py start --machine g4-standard-24
python -B gcp_strata.py down
```

## 关键架构约定与踩坑边界

### 1. Tailscale 用户态接入与安全隔离
- Colab 容器无 `/dev/net/tun` 且无 `CAP_NET_ADMIN`，禁止调用 `strata launch --access tailscale`（会因 bind `100.x.y.z` 报 `EADDRNOTAVAIL`）。正确方式是安装官方静态 `tailscale`/`tailscaled`，以 `--tun=userspace-networking --socket=/tmp/tailscaled.sock` 启动，Strata 用 `--access local` 监听空闲端口（自动避开 Colab 占用的 `8080`，通常落 `8081`），由 netstack 透传端口，不通时自动回退 `tailscale serve --bg --http=80`。
- 节点必须绑定隔离标签（默认 `tag:colab-strata`），ACL 仅放行授权来源单向访问推理端口（`tcp:80`、`tcp:8080-8099`）且 Colab 零出站权限；不要去掉默认 tag，否则公有云容器会落入普通成员组暴露内网并导致带 tag 的远端主机入站被 ACL 丢弃。
- `auth_key` 须经 `0600` 临时文件通过 `--auth-key=file:...` 传入并在 `finally` 中删除；原地重登须先 `serve reset` + `logout` 再 `--force-reauth`，避免复用旧节点身份与旧 tag。
- Magpie 与远端 `pi` 一律写入固定 MagicDNS 地址（`http://<hostname>.<tailnet>.ts.net:<port>`），避免换卡换 IP 后已打开的客户端断连；`deploy` 阶段健康探测直连新 `http://<tailscale_ip>:<port>` 避开短 TTL DNS 缓存。

### 2. 抢卡、换卡与停机清理
- 默认起步卡型固定为 A100 80G（`A100:SHAPE_HIGHMEM`），全模型默认顺位为 `A100:SHAPE_HIGHMEM,G4:SHAPE_STANDARD,H100:SHAPE_STANDARD`（默认不再分配 A100 40G `A100:SHAPE_STANDARD` 或 L4；传 `--accelerator A100` / `--specs A100` 同样默认解析为 `A100:SHAPE_HIGHMEM`）。
- 已有在线实例时切卡，应先 `provision --fresh --specs ...` 试抢；若报 `FAILED_PRECONDITION`，既可能是区域无库存也可能是账号高端 GPU 并发上限为 1，未经用户确认禁止先销毁在线实例。
- 仅探测单一稀缺卡型库存（如 Colab G4）时，必须显式传 `--specs G4:SHAPE_STANDARD --retries 1`，避免默认 specs 自动回退抢到 A100 80G/H100 产生意外计费；若抢到稀缺卡应先回报配置并确认部署或 `down`，不擅自释放或静默闲置。
- `down` 必须三端清理并复核 0 残留：先远端 `tailscale logout`，销毁 Colab runtime 后调控制面 `DELETE /api/v2/device/{id}` 并二次拉取设备列表确认 `remaining == []`，同时调用 `magpie.com provider rm` 移除本地 Magpie 对应的远程供应商并复核 `magpie_provider_cleanup.remaining == false`（`gcp_strata.py stop` / `down` 同理；下次 `up` / `connect-magpie` 会自动重建）。
- Colab 闲置 60–90 分钟会自动回收清盘（纯走 Tailscale 无 `execute_code` 活动时实测约 20–30 分钟就可能被判空闲回收）；Windows 下 `up` 默认通过原生计划任务 `ColabStrataKeepalive` + `pythonw.exe` 每 10 分钟执行单次 `keepalive beat`（零常驻进程、不受终端/Job Object 关闭影响，默认 6 小时安全上限防忘关扣费，到期/实例回收/`down` 均自动卸载计划任务，可用 `--no-keepalive` / `--keepalive-hours` 调整）。不用时及时 `down` 停计费。

### 3. 远端 `pi` 与本地 Magpie 边界
- 远端主机登录 shell 可能为 `zsh`，通过 SSH 执行多行 Python 时必须 base64 编码脚本并通过 `stdin` 传 JSON payload，避免 `zsh` 解析花括号报错及命令行泄露密钥。
- `pi` 配置文件位于 `~/.pi/agent/models.json`（权限 `0600`）与 `~/.pi/agent/settings.json`（增量更新，保留已有 `packages` 等字段）；若已打开的 `pi` 会话缓存了旧地址，在会话内执行 `/model` 重新选中模型即可无损重载。
- 所有 Magpie 变更只走 `magpie.com` CLI，只维护独立的远程供应商（默认 `colab-strata`），不触碰本地 `strata` 及未指定 agent 的模型指向；停机时直接移除该远程供应商（非仅 `off` 留存），且内置拒绝删除本地 `strata` 保护。

### 4. 模型与性能实测边界
- `NemoChonk-Nano-95B-A7B`：
  - 原生块缩放 MXFP4 MMA / Wave-2/3 / FP8 KV 仅 Blackwell `sm_120a`（`G4`）开启；A100 `sm_80` 走 `int8 dp4a` 且复用 RTX 3090 调度表。
  - 单用户不要开 `--parallel > 1`（引擎会强制 `drafting off` 关闭 DMTP-5，单路速度腰斩）。
  - 原生仅 4 个思考状态：`off`/`none`、`low`、`high`（默认）、`max`（`medium` 映射到 `high`）；会话中切换真实档位会改动前缀 `[MODEL_SETTINGS]` 触发全量 prefill。
- `Muse-Glimmer-1.5-30B`：
  - `colab_strata.py` 中 Glimmer 权重已默认指向 Kujirachan CHiPS V3（2026-12-29，在 V2 仓库原地更新，远端文件名保留 `-V2-`，本地沿用规范名），下载与复用均执行流式 SHA-256 校验；V3 修复了工具参数 JSON 数组后的闭合标签缺失问题。
  - A100 实测性能边界（`sm_80`）：
    - 原版 `strata-glimmer 0.1.99` 未将 `tiled86` 与 `splitk>=108` 覆盖到 A100 `sm_80`，`Q4_K` 带宽仅约 609–620 GB/s（约 30% HBM2e）。`CHiPS-Q8_0`（27.58 GiB）常规服务（`temp=1.0`）单轮约 46.3 ms（`--temp 0` 下因 `bp_head=1` 约 58.6 ms），短上下文中位 ~91 tok/s，100k+ 低接受率跌至 40–55 tok/s；未打补丁的 `CHiPS-UD-Q4_K_XL`（14.60 GiB）+ `--kv q8_0` 单轮约 34.7 ms（短突发 203–232 tok/s，256-tok 中文/代码 86–93 tok/s）。
    - `colab_strata.py` 已内置零精度损失 `sm_80` 补丁（默认 `--sm80-patch auto`，仅 `compute_cap == 8.0` 生效，支持 `--sm80-patch on|off`、`--sm80-rebuild` 与 `--draft-k 4|7|8|15`）：适配 Strata `v0.2.49`（`0.1.101`），因上游已原生对 `sm_80` 启用 `uses_inplace_tiles`/`amp86`/`r4t_arch`，当前补丁（`SM80_PATCH_ID: 58346f7780c8`）仅补齐 `use_q4k_group_repack`、`tile_deq_pool_bytes`（256 MiB）、`multi_ok`/`dmulti_ok`、`glimmer_tc16_wide.cuh`（`== 86` 与 `sm_count < 128`）和 `glimmer_iq_repack.cuh`（`sm_minor == 6` 与 `sm_count >= 128`），仍不改 `any_sm86` 以保留精确 BF16 prefill。首次在远端后台编译，按 Strata 原生本地组件规范写入 `~/.local/share/strata/components/shapes/glimmer/engine/<folder>/` 与 `.updates/state.json` `engine.pinned`，启动时设 `STRATA_NO_AUTO_UPDATE=1` 防止自动更新覆盖；同时以 `xz` 压缩缓存到本机 `~/.config/colab-strata/cache/glimmer-sm80/`，补丁锚点不匹配时 `auto` 自动回退原版。
    - G4（RTX PRO 6000 Blackwell 96 GB / 176.88 GB RAM）`v0.2.49`（`0.1.101`）`CHiPS-UD-Q4_K_XL` + `--kv q8_0 --draft-k 8`（256K ctx，免 `sm_80` 补丁）实测：显存占用 `20885 MiB / 97887 MiB`，默认思考等级 `xhigh (strength 512)`，`inplace_tiles=1`（`460 Q4K + 4 Q6K`，`+0.0 MiB`），`fp8_pf=1 nvfp4_pf=1 sm86_pf=0 nvfp4_fast=1 tile_mib=160`；引擎日志 `temp=1.0` 中文+代码 `159.8`（256 tok）/ `167.5 tok/s`（512 tok），`temp=0.0` `230.5`（192 tok）/ `369.4 tok/s`（4,407 prompt tok，TTFT `1.14s`），`tools` + `reasoning_effort=xhigh` 结构化返回正常（`360.1 tok/s`）。
    - 补丁版 `sm_80` 实测（`--temp 0` 100% greedy token 一致）：`UD-Q4_K_XL`（`suffix=0`, 192 tok）`70.04 → 90.83 (k=15) / 92.11 tok/s (k=8)`（+31.5%，`qt=12` 带宽 `620.5 → 876.5 GB/s`），`suffix=1` `154.93 → 216.45 tok/s (k=8)`（+39.7%），64K 上下文 decode `31.44 → 42.48 tok/s`（+35.1%，prefill `23.34s → 20.07s`）；`CHiPS-Q8_0` `43.14 → 47.09 tok/s`（+9.2%）；`CHiPS-UD-Q6_K_XL`（24.44 GiB，KL 0.00034）按源码推算补丁后相对原版 `Q8_0` 约 +30%～40%（`tiled86` 暂未融合 `Q6_K` 的 FFN/QKVG），原版下仅约 0%～+10%。
    - 多客户端混用须保持 `--slot-cache-mib`（默认 32768 MiB）避免长上下文 KV 互踢。
  - Strata 0.2.48 `glimmer_have()` 对已落盘本地文件仅检字节数不检 SHA-256，而 CHiPS V1/V2/V3 字节数一致；下载与复用必须执行流式 SHA-256 校验，以免误沿用旧权重。
  - `Muse-Glimmer-1.5-30B-CHiPS-Abliterated-V3-Basalt` 仅适用于 Basalt + Blackwell 显卡，不适用于 Strata 或 A100。
- 速率排查口径：远端引擎日志反映纯 GPU decode 速度；`pi-cc-extensions` 的 `avg tok/s` 为包含工具执行、网络与 prefill 的整段墙钟均值。
- Glimmer `--temp 0` 压测口径陷阱：`Q8_0` / `Q6_K` 在 `--temp 0`（greedy）下会触发 `bp_head.exact_argmax`（A100 上 `lm_head` ~13.75 ms），而正常服务 `temp=1.0`（`AllRaw`）直接走 matmul（~1 ms）；做 `Q8_0`/`Q6_K` 吞吐对比时须区分 greedy 校验与正常服务耗时。
- Colab MCP 与源码编译/组件接入边界：单次 `execute_code` 存在约 180s 后端超时（超时会触发 `DEADLINE_EXCEEDED` / `KeyboardInterrupt`）且有每分钟请求限流（高频轮询会报 HTTP 429 `Quota exceeded for quota metric 'Execute Code requests'`；`colab_strata.py` 已内置 429 退避重试并将下载/启动轮询放宽至 15s，遇 429 且 Tailscale 节点已上线时也可直接 HTTP 探测 `/health` 与 `/v1/models`），源码编译或长压测须用 `start_new_session=True` 后台进程加状态轮询，或按 60–120s 分批；稀疏克隆 Strata 含顶层文件（如 `engine/CMakeLists.txt`）时 `git sparse-checkout set` 须加 `--no-cone`；Glimmer `v0.2.49` 引擎日志（含 `[glimmer] inplace_tiled:` 与 `[glimmer] ready: ... tile_mib=`）位于 `~/.local/state/strata/launch/*.engine.log`（而非 `runtime/launch-*.server.log`）；本地组件 pin 位于 `<shape_root>/.updates/state.json`（非 `update-state.json`），`strata launch --set` 对引擎 CLI 参数用小写横杠（如 `draft-k=8`）、环境变量用全大写（如 `STRATA_GLIMMER_SLOT_CACHE_MIB=32768`）。
- 公有云合规：Colab 仅处理脱敏数据，不上传未脱敏保密源码或真实内网凭据。

### 5. GCP G4（RTX PRO 6000）约束与排障边界
- 存储：G4 系列不支持传统 Persistent Disk（`pd-standard` / `pd-balanced` / `pd-ssd` / `pd-extreme`），启动盘与权重盘必须用 `hyperdisk-balanced`（设 `autoDelete: false` 实现关机保盘）；停机 API 需显式传 `discardLocalSsd=true`。旧版 `compute.v1.regions.get` 不返回 Hyperdisk 与 RTX PRO 6000 配额，须在 Console Quotas 页核查。
- 机型与可用区：亚太已确认 `asia-east1-a`（台湾，`asia-east1-b` 无 G4）和 `asia-northeast1-b`（东京）提供 G4；`g4-standard-6/12/24` 为 1/8、1/4、1/2 切分卡，`g4-standard-48` 为整卡 96GB + 180GB RAM。创建实例时不可禁用默认 Service Account（驱动鉴权依赖）；Blackwell 强制 NVIDIA 575.51+ Open Kernel Module。
- 网络与共存隔离：挂 `gcp-strata-deny-public-ingress` 全拒公网入站；继续打 `tag:colab-strata` 复用零出站 ACL（已放行 `tcp:80`、`tcp:8080-8099`，无需改 ACL）。VM 侧独立 `sshd-gcp-strata` 仅监听 `tailscale0:8099`（仅公钥），Strata 监听 `8081`；Tailscale 主机名、Magpie 供应商与远端 `pi` 均独立命名为 `gcp-strata`，与 `colab-strata` 共存。
- GPU 配额 `0 到 0` 风控排查：实付账单为 0 美元（纯赠金抵扣、无真实付款记录）的正式付费账号，其 GPU 自助提额会被锁在 `0 到 0`（非 GPU 功能正常）。Basic 支持方案下无法建技术工单，免费结算支持助理首轮可能误推 `project_quota_increase`（仅提高项目数量上限，非 GPU 配额），应明确要求转人工 → 选「这是新的问题」→ 展开「更多」走 **Email** 离线提单。
