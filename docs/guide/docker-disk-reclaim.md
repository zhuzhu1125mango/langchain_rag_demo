# Docker 磁盘占用排查与回收（Windows + WSL2）

> 2026-11-11 实战记录（第一轮）。C 盘从 86GB 可用恢复到 150GB，vhdx 从 89.5GB 降到 27.1GB。
> 本文只记录**可复现的判断依据和命令**，避免下次再从零试错。
>
> **2026-12-13 第二轮治理（38.26 → 17.76 GB）见文末 §八**：新增更轻的
> `scripts/compact-docker-disk.ps1`（`diskpart compact vdisk`，不依赖 Hyper-V `vmms`），
> 并记录了「提权脚本调 `docker desktop start` 会污染 `~/.docker/daemon.json`」的坑。

## 一、结论先行

`docker_data.vhdx` 的大小不等于 Docker 的实际占用，也不等于任何单个工具报的数字。
真正要盯的是三个数：

| 数 | 怎么取 | 意义 |
|---|---|---|
| vhdx 文件大小 | `Get-Item $env:LOCALAPPDATA\Docker\wsl\disk\docker_data.vhdx` | 它在 C 盘上实占多少 |
| 数据盘已用 | 盘内 `df -Pk /mnt/docker-desktop-disk` | 里面真正装了多少 |
| 差值（slack） | 上两者相减 | **能压缩回收多少** |

只有 slack 是压缩收益的判据。其他数字（`docker system df`、`fstrim` 报的 trimmed 字节数）都不靠谱，理由见第三节。

## 二、诊断顺序

### 1. 先看 Docker 自己认账多少

```bash
docker system df          # 四项汇总
docker system df -v       # 逐镜像/容器/卷
```

注意：这个数字**偏低**，它不计两样东西——容器日志，和 `desktop-containerd` 里的 containerd 层存储。

### 2. 再看盘内真实占用（必须扫全树）

```powershell
# 新版 Docker Desktop 里 wsl -d docker-desktop 看不到数据盘，要用 nsenter
docker run --rm --privileged --pid=host --entrypoint sh redis:7.2-alpine `
  -c "nsenter -t 1 -m -- df -h /mnt/docker-desktop-disk"
```

```powershell
# 逐个目录量，确认大头在哪
docker run --rm --privileged --pid=host --entrypoint sh redis:7.2-alpine `
  -c "nsenter -t 1 -m -- du -sm /mnt/docker-desktop-disk/data/*"
```

**教训**：只扫 `data/docker/*` 会漏掉 `data/desktop-containerd`——本次那 48GB 就藏在那里，
只扫 docker 目录会得出"51GB 无文件可达"的错误结论。

### 3. 定位完再决定动作

| 占用形态 | 处置 |
|---|---|
| `overlay2` 里有大量悬空层 | `docker image prune`（不带 `-a`） |
| 容器日志 | 加 `logging.options.max-size` 限流，或 truncate |
| 构建缓存 | `docker builder prune` |
| 悬空卷 | `docker volume prune -af`（先 `docker volume ls -qf dangling=true` 核对） |
| slack 很大 | 压缩 vhdx（见第四节） |

## 三、四条关键判据（都是踩过的坑）

### 1. 镜像的 "SIZE" 是共享层摊算，删镜像往往回收极少

5 个 `2.09GB` 的后端镜像 tag 共享 2.075GB 基础层，每个独有只 19MB。
删掉 3 个悬空镜像，Docker 报的回收量是 **0B**。

### 2. WSL2 的 discard 不穿透到 vhdx，`fstrim` 报多少都没意义

实测：`fstrim -av` 报 `934.59GB trimmed`，随后的 `Optimize-VHD` 只回收 **0.09GB**。
因为 ext4 的空闲块从来没被分配进 vhdx，trim 它们对文件大小毫无影响。

→ **判断压缩收益只看 slack，不看 trimmed。**

### 3. 新版 Docker Desktop 里 `wsl -d docker-desktop` 进不到数据盘

现象：`df` 只有 128MB 的根盘（`/dev/sde`），`/mnt/docker-desktop-disk` 不存在，
导致 `fstrim` 只 trim 到 `/`。

原因：引擎跑在 distro 内部的系统容器里，数据盘只挂在**那一层的 mount namespace**。

解法：特权容器 + `nsenter` 进 VM init（pid 1）的 namespace：

```bash
docker run --rm --privileged --pid=host --entrypoint sh IMAGE -c "nsenter -t 1 -m -- <命令>"
```

`IMAGE` 只要本地有、带 busybox sh 和 nsenter 即可（`redis:7.2-alpine` 就够）。

### 4. `docker system df` 不计容器日志

日志在 `/mnt/docker-desktop-disk/data/docker/containers/<id>/*-json.log`，
默认无上限。本次最大一个 493MB。根治办法是在 compose 里限流：

```yaml
logging:
  driver: json-file
  options:
    max-size: "50m"
    max-file: "3"
```

## 四、回收流程

### 压缩 vhdx

```powershell
# 必须管理员（Optimize-VHD / diskpart 需要）
pwsh -File .\scripts\docker-compact.ps1 -Restart -StartStack
```

脚本六步：环境检查 → 确保 Docker 运行且数据盘挂载 → fstrim → 优雅停 Docker →
`Optimize-VHD -Mode Full`（无 Hyper-V 时回退 `diskpart compact vdisk`）→ 可选重启 + 拉起生产栈。

- 余量不足 1GB 会自动跳过（不白停一次生产栈），`-Force` 可强制
- 日志在 `backups/compact/docker-compact_YYYYMMDD.log`
- 用 `-VhdxPath` 指定非默认磁盘位置

### 停机的正确姿势

优先 `docker desktop stop`（会通知容器、刷盘、正常卸载 ext4）；
只有等 45 秒句柄仍未释放，才用 `wsl --shutdown`。
**硬停正在写盘的 ext4 是孤儿 inode 的典型成因**，会造出 df 算已用、du 看不见的僵尸块。

### containerd 遗留快照

`data/desktop-containerd/daemon/io.containerd.snapshotter.v1.overlayfs`
在关闭 containerd 镜像存储后可能原地遗留几十 GB。处置脚本 `scripts/containerd-cleanup.ps1`
（改名 `.stale` → 重启验证 → 确认后删除，失败自动回滚）。

> 2026-11-11 那次最终**没有执行**：Docker Desktop 自己重建了数据盘，48GB 随之消失。
> 脚本保留作预防，不要盲目跑。

## 五、不要做的事

| 操作 | 后果 |
|---|---|
| `wsl --manage <distro> --set-sparse true --allow-unsafe` | 微软因数据损坏风险默认禁用稀疏 VHD，生产数据盘上不要赌 |
| `rm -rf` containerd 数据目录 | 破坏 bolt 元数据，镜像层可能整片失效，只能重来 |
| `docker image prune -a` | 会删掉非运行所需的 tag，包括手工打的 `pre-*` 回滚点 |
| `docker system prune --volumes` | 直接删数据卷，postgres / milvus 数据无法恢复 |
| 在容器内 `-v /var/lib/docker:/v` 去 du | Docker Desktop 只共享允许路径，挂上去是空的 |

## 六、本次数据存档

| 时点 | vhdx | C 盘可用 | 备注 |
|---|---|---|---|
| 起始 | 89.54 GB | 86.0 GB | 悬空卷 11.13GB、构建缓存 9.2GB |
| 清理后 | 89.54 GB | 86.0 GB | 清卷 11.13GB + 缓存 4.73GB（vhd 未缩） |
| 首次压缩 | 74.41 GB | 103.7 GB | 回收 17.8GB |
| 二次压缩 | 74.41 GB | 103.7 GB | 零收益（trim 只打到 90MB 根盘） |
| 数据盘重建后 | 74.65 GB | 102.8 GB | 盘内实占降到 22.2GB，containerd 48GB 自愈 |
| **最终压缩** | **27.13 GB** | **150.3 GB** | 回收 47.58GB |

Docker 内部占用（`docker system df` 合计）：16.5GB → **9.7GB**
（镜像 4.93 + 卷 2.66 + 构建缓存 2.03 + 容器 0.12）

## 七、相关文件

- `scripts/compact-docker-disk.ps1` — **推荐**（2026-12-13 起）：停 Docker → 等句柄释放 →
  `diskpart` 只读挂载 + `compact vdisk` → 以普通用户身份拉起 Docker Desktop
- `scripts/docker-compact.ps1` — 第一轮的全流程脚本（fstrim → 停 Docker → `Optimize-VHD`，
  失败回退 `diskpart`），功能更多；2026-12-13 已修掉其提权调用 `docker desktop start` 的隐患
- `scripts/containerd-cleanup.ps1` — containerd 遗留快照回收（可逆，带备份闸口）
- `backups/compact/*.log` — 两个脚本的执行日志

## 八、2026-12-13 第二轮（38.26 → 17.76 GB）

### 数据

| 时点 | vhdx | C 盘可用 | 备注 |
|---|---|---|---|
| 治理前 | 38.26 GB | 54.9 GB | 内部约 33 GB：构建缓存 16.13 / 镜像 15.26 / 卷 1.577 / 容器 0.149 |
| 清理后 | 38.26 GB | 54.9 GB | 内部降到约 15 GB（缓存 6.11 + 镜像 7.17 + 卷 0.55 + 容器 0.149）；**vhdx 未缩，C 盘不动** |
| 压缩后 | **17.76 GB** | 76.4 GB | `compact-docker-disk.ps1` 回收 20.52 GB；2026-12-24 复核 C 盘可用 91.3 GB |

- 真实业务数据仅约 **140 MB**（postgres 74 + milvus 63 + minio 3）——内部占用的 0.4%，
  其余几乎全是构建产物（7 条 ×1.9 GB 的 `.venv` 层快照 + 1.29 GB uv wheel 缓存）。
- 清理：删 9 个已退出容器、30 个悬空镜像（逐个点名）、`builder prune -f --keep-storage 3GB`、
  删 prometheus/grafana 两个闲置卷。监控栈镜像（1.43 GB）按用户选择保留。
- 压缩后只读校验：postgres 卷 70.9 MB、milvus 卷 72.0 MB，内容齐全。

### 脚本怎么选

| 脚本 | 适用 | 要点 |
|---|---|---|
| `scripts/compact-docker-disk.ps1` | 只想缩 vhdx、不动别的 | 不依赖 `vmms`；停止/压缩/重启三步；管理员 PowerShell 7 运行 |
| `scripts/docker-compact.ps1` | 需要 fstrim / 更多检查 / 自动拉起栈 | 先 `Optimize-VHD`，失败回退 `diskpart`；`-Restart -StartStack` 可选 |

两者都要求管理员。**本机 `Optimize-VHD` 实测会抛 `VirtualizationException`**——
原因是 Hyper-V 的 `vmms` 服务为 Stopped/Manual，且 `Start-Service vmms` 也需要管理员；
这不是权限提示，别按「权限不足」去查。

### ⚠️ 提权与用户配置必须分开（2026-12-13 实际踩到）

这些脚本以管理员运行，**里面绝对不要调用 `docker desktop start`**：Docker Desktop 会继承
管理员身份去写 `~/.docker/daemon.json`，Owner 变成 `BUILTIN\Administrators`；此后普通权限
启动时覆盖该文件报 `Access is denied`，Docker 直接崩在初始化设置阶段：

```
backend crashed: saving settings to file: rename <HOME>\.docker\daemon.json.tmp-...
                 <HOME>\.docker\daemon.json: Access is denied.
```

正确做法：用 `explorer.exe "C:\Program Files\Docker\Docker\Docker Desktop.exe"` 以登录用户
（中完整性级别）身份拉起。三个脚本已统一改为这种方式（该路径在管理员会话下**尚未复测**；
失败时脚本会提示手动从开始菜单启动）。若已踩到：确认 `daemon.json` 的 Owner，必要时在普通
用户下重置所有权后重启 Docker Desktop。

### 停栈后的统计假象

按需启停（`restart: "no"` + `stop-prod.sh`）后容器为 0，`docker system df` 会把**所有卷显示为
100% 可回收**。卷本身完好（14 个 / 546 MB），**禁止**执行 `docker system prune -a --volumes`。
