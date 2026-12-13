# WellKnownBot (WKB)

抓取、归档并审计「agent 可读的 Web」。独立于 `gateway` 的进程与目录，不参与线上请求链路。

- 方案与取舍：[`../docs/crawl-and-geo-plan.md`](../docs/crawl-and-geo-plan.md)（v0.3）
- 名字来源：`/.well-known/` —— Agent Card、`llms.txt`、`security.txt` 都住在这里；我们要找的正是「被机器读懂的网站」

## 不是什么

- 不是通用搜索引擎的替代品，P0 只证明「能长期、可恢复、可去重地攒下第一手网页」
- 不放进 `gateway`：抓取是分钟级、可中断、会重试的长任务，和在线检索的延迟预算冲突
- 不用 MinIO / ClickHouse / Postgres：底座已经确定是 **SEFS（POSIX 挂载）+ RPDSQL（MySQL 协议、支持事务）**

## 目录

```
wkbot/
├── Cargo.toml               # workspace + bin: wkbot / wkbench
├── src/main.rs              # 采集入口：--url 单页 / --seeds 批量
├── src/bin/wkbench.rs       # SEFS 六项基准（顺序写、fsync、readdir、段恢复）
├── crates/wkb-core/         # URL 规范化、正文抽取、robots、simhash、权威分、时间
├── crates/wkb-store/        # WARC 段、sidecar 索引、manifest 状态机、RPDSQL
├── crates/wkb-crawl/        # HTTP 抓取（ureq），后续换 reqwest+h2
├── sql/0001_init.sql        # RPDSQL DDL
└── deploy/                  # systemd 单元示例
```

`wkgeo` / `wksearch` / `wkctl` 是 P2/P3 的 bin，目录先留空位，不提前实现。

## 构建

```bash
# Rust 1.85+（在 Ubuntu 24.04 / WSL 上验证于 1.100）
cargo test --workspace
cargo build --release
```

本机（Windows）没有 Rust 工具链时，用 WSL：

```powershell
wsl -e bash -lc 'source $HOME/.cargo/env; cd /mnt/e/src2026/wellknown-agent-win-p53/wkbot && CARGO_TARGET_DIR=$HOME/wkbot-target cargo test --workspace'
```

`CARGO_TARGET_DIR` 指到 ext4 上，避免 `/mnt/e` 的 9p 拖慢增量编译。

## 快速开始

```bash
# 1) 单页烟测，落一个 WARC 段
wkbot --url https://example.com/ --data-root /mnt/sefs/wkbot

# 2) 批量（种子文件一行一个 URL，支持 # 注释）
wkbot --seeds seeds.txt --data-root /mnt/sefs/wkbot --concurrency 8 --limit 1000

# 3) 写入 RPDSQL（不传 --dsn / WKBOT_DSN 时用内存实现，只用于烟测）
export WKBOT_DSN='mysql://wkbot:***@192.168.31.207:13316/wkbot'
wkbot --seeds seeds.txt

# 4) 部署前自检：SEFS 可写 + RPDSQL 可读 wkb_meta（不抓任何页面）
wkbot --check
```

产物：

```
/mnt/sefs/wkbot/warc/2026/12/11/seg-01M9....warc.zst   # WARC 1.1，每条记录独立 zstd frame
/mnt/sefs/wkbot/warc/2026/12/11/seg-01M9....warc.idx   # 20B/记录：offset|len|crc32|seq
```

提交协议（崩溃后按 `segment_manifest.state` 对账，不猜）：

```
open --写段--> sealed（fsync + chmod 0444，提交点 A）
     --批量插 page_version--> committed（提交点 B）
     --超过保留期--> gc
```

`page_version` 上的 `uk_seg_seq (seg_id, seq)` 让重放插入变成幂等；body 去重走 `content_sha`，
命中已有 sha 时只写元数据行（`ref_sha` 指向已有内容），不再存第二份字节。

## 部署到 206/208（systemd）

```bash
cargo build --release                     # 任一 Linux 机器，或 WSL
sudo bash deploy/bootstrap.sh install     # 建用户/目录、装 wkbot+wkbench、装 env 样例与 unit
sudoedit /etc/wkbot/wkbot.env             # 填 WKBOT_DSN（默认端点 192.168.31.207:13316）
sudo bash deploy/bootstrap.sh ddl         # 幂等建表（11 张）
sudo bash deploy/bootstrap.sh check       # SEFS 可写 + RPDSQL 往返，输出 JSON
sudo bash deploy/bootstrap.sh bench       # 仅首次：六项底座基准
sudo systemctl enable --now wkbot@1
```

- `bootstrap.sh` 的 `ddl` 优先用本机 `mysql` 客户端，没有就用 `docker run mysql:8.0`（host 网络），密码只从 env 文件读。
- `--check` 非 0 退出即未就绪；它会在数据根写一个 4 MB 探针文件再删掉，不碰段目录里的正式文件；同时读一次 `wkb_meta`，能发现“连得上但没有表权限”的账号。
- `bench` 会写 `/mnt/sefs/wkbot/bench`，结果按 `deploy/baseline.md` 记录后即可删除。
- 抓取进程读 `WKBOT_DATA_ROOT` / `WKBOT_DSN` / `WKBOT_CONCURRENCY`，密码不出现在 `ps` 或 systemd 命令行里。

## P0 验收

先跑底座基准，把数字记进 `docs/crawl-and-geo-plan.md` §16.5 的表：

```bash
wkbench --dir /mnt/sefs/wkbot/bench --size-mb 256 --fsync-iters 200 --files 50000
```

| 项 | 目标 |
|---|---|
| 顺序写 | ≥ 150 MB/s |
| fsync p99（4MB） | ≤ 50 ms |
| 5 万文件 readdir | ≤ 2 s |
| 段截断恢复 | 修复后 99/100 条可读，无 panic |
| 跨客户端可见 | `seal` 后另一台机器 ≤ 1s 读到 |
| 8 进程抢任务 | 10 万条零重复，≥ 200 次/s（P1，配合 `crawl_task`） |

功能验收（10 万页，单机）：

1. 抓 10 万 URL，`segment_manifest` 全部 `committed`，`page_version` 行数与 WARC 记录数一致
2. 中途 `kill -9` 两次，重启后无重复页、无半截记录（`wkb-store` 的 repair 路径）
3. 同一 URL 抓两次且内容未变：只增一条 metadata 行（`ref_sha` 命中），字节不翻倍
4. 被 robots 禁止的 URL 计入 `robots_skipped`，不发请求

## 与仓库其它部分的关系

| 关注点 | 现在在哪 | 说明 |
|---|---|---|
| 在线检索 API | `gateway/src/search.rs`、`/v1/tools/*` | 不动；P2 后 WKB 只做离线索引，gateway 读索引 |
| 页面解析 | `gateway/src/page.rs` | P0 在 `wkb-core/extract.rs` 复刻了最小版；P1 抽成共享 crate，避免两套解析漂移 |
| 权威分 | `gateway/src/rank.rs` | `wkb-core/rank.rs` 同口径（4/3/2/1/0/-1），先复制后收敛 |
| 热快照 | `gateway/src/snapshot.rs` | 不替代：那是「刚看过的页」，WKB 是「历史版本」 |

## 已知边界（P0 故意不做）

- HTTP/2、连接池、每主机限速：`ureq` 单请求，并发靠多线程；P1 换 `reqwest`
- 富文本抽取质量：正则流水线够跑通链路，P1 用 `lol_html` 或共享 `page.rs`
- 索引与检索：P2 才做 Tantivy，P0 只保证「存得下、读得回」
- 分布式租约：P1 接 `crawl_host` / `crawl_task`，P0 单进程

## 已确认 / 待探测

已确认：SEFS 挂载点就是 `/mnt/sefs`；RPDSQL 库 `wkbot`、账号 `wkbot`，端点 `192.168.31.207:13316`（MySQL 协议、支持事务）。代码默认值与 systemd 的 `RequiresMountsFor=/mnt/sefs` 都按此固定；密码只写在 `/etc/wkbot/wkbot.env`（0600），不进仓库。

RPDSQL 5.0.2 已实测（2026-12-11）：11 张表 DDL、单页与 3 URL 批量 `manifest` 提交均跑通。三个必须记住的方言差异：

1. **不强制主键/唯一约束**——重复插入会产生多行，幂等靠「按 `seg_id` 先删后插」，不要写 `ON DUPLICATE KEY`。
2. **不支持 prepared statement**——驱动必须走文本协议；`WHERE` 只接受单个 `col OP value`，复合条件在应用层过滤。
3. **不返回 `@@max_allowed_packet`**——连接时显式设 64 MB，否则报 "Could not setup connection"。

仍需实测：`AUTO_INCREMENT` 是否全局唯一、`fallocate` / `mmap` / 单目录文件数上限、`wkbench` 六项在真实 SEFS 上的数字。
