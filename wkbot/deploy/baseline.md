# SEFS / RPDSQL 底座基准记录（P0 门槛）

> 对应方案 §16.5。**这份文件是实测记录，不是计划**：每跑完一项就填一行，附原始命令输出位置。
> 任何一项不达标，先改设计（见文末对策），不要继续写业务代码。

## 0. 环境

| 项 | 值 |
| --- | --- |
| 日期 | |
| 主机 / 内核 | |
| SEFS 挂载点 | `/mnt/sefs`（待确认） |
| SEFS 版本 / 客户端 | |
| RPDSQL 版本 | |
| 网络（抓取节点 ↔ SEFS/RPDSQL） | |
| 测试目录 | `/mnt/sefs/wkbot/bench`（测完删除） |

## 1. 六项基准

命令（在挂 SEFS 的抓取节点上）：

```bash
wkbench --dir /mnt/sefs/wkbot/bench --size-mb 256 --fsync-iters 200 --files 50000
```

| # | 测试 | 通过线 | 实测 | 结论 |
| --- | --- | --- | --- | --- |
| 1 | 顺序写吞吐（256 MB + fdatasync） | ≥ 150 MB/s | | |
| 2 | fsync 延迟 p99（4 MB × 1000） | ≤ 50 ms | | |
| 3 | 单目录 5 万文件 readdir | ≤ 2 s | | |
| 4 | 跨客户端可见性（A 写/rename，B stat） | ≤ 1 s | | 需两台机器手工做 |
| 5 | 段截断恢复（尾部截 40 B） | 99/100 条可读，无 panic | | `wkbench` 已内置 |
| 6 | 租约并发（8 进程抢 10 万任务） | 零重复，≥ 200 次/s | | P1 用 `crawl_task` 跑 |

第 4 项的命令（两机各开一个 shell）：

```bash
# A 机
echo x > /mnt/sefs/wkbot/bench/vis.tmp && mv /mnt/sefs/wkbot/bench/vis.tmp /mnt/sefs/wkbot/bench/vis.ready
date +%s%3N
# B 机，轮询到出现为止，记录时间差
while [ ! -f /mnt/sefs/wkbot/bench/vis.ready ]; do :; done; date +%s%3N
```

## 2. 四项顺手探明

| 项 | 方法 | 结果 | 影响 |
| --- | --- | --- | --- |
| `fallocate` | `fallocate -l 1G /mnt/sefs/wkbot/bench/pre.bin` | | 不支持则段文件改为顺序写预占 |
| `mmap` | 小 Rust/C 程序 mmap 读写 64 MB 文件 | | 不支持则索引/读取全走 `pread` |
| `AUTO_INCREMENT` 全局唯一 | 两个客户端各插 1 万行，比对 id 交集 | | 不唯一则主键换 ULID，见 §11.4 |
| `PARTITION BY RANGE COLUMNS` | 建临时分区表插 3 行 | | 不支持则按 §11.4 的降级路径 |

## 3. 不达标时的设计替代

| 失败项 | 替代方案 |
| --- | --- |
| 顺序写 < 150 MB/s | 段大小 256 MB → 64 MB，减少单段写放大；抓取节点本地 NVMe 先落盘再异步搬 SEFS |
| fsync p99 > 50 ms | 提交点从「每段」降到「每 N 段」，manifest 允许 `sealed` 批量提交；崩溃时重扫最后一段 |
| readdir > 2 s | 段路径改 `warc/YYYY/MM/DD/HH/`，单目录 ≤ 5 千文件 |
| 跨客户端可见 > 1 s | manifest 提交延后一个心跳；`wksearch` 只读 `committed` 段 |
| 段截断恢复失败 | 回到「一页一文件 + CAS」，代价是 inode 数量，P0 只抓 10 万页可接受 |
| 租约并发不达标 | 退化为单进程多线程 + 主机级静态分片（`hash(host) % N`） |

## 4. 原始输出

把 `wkbench` 的 JSON、两台机器的 `stat` 时间差、RPDSQL 探测 SQL 与结果贴在这里（或存到同目录 `baseline-YYYYMMDD.log`）。
