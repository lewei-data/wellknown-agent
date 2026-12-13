# wkjobs：宿主机数据任务执行器

把 `wkbot` 抓取、三层指数流水线和指数发布接到 Web 的「自动化 → 系统任务」页面。
后端只做带 Bearer token 的反向代理；真正执行命令的是宿主机上的本进程，因为它需要
`/mnt/sefs` 挂载和 RPDSQL 网络。

```
浏览器 → backend /api/v1/system-jobs → wkjobs:9152 → wkbot / wkindex
```

## 前置条件

- `/mnt/sefs` 已挂载，且运行 wkjobs 的用户可读写 `WKBOT_DATA_ROOT`（默认 `/mnt/sefs/wkbot`）；
- RPDSQL `wkbot` 库已建表（`wkbot/deploy/bootstrap.sh ddl`）；
- `wkbot` 已用默认 `mysql` feature 构建：`cd wkbot && cargo build --release`；
- Python 3.10+（用到 `zoneinfo` 与 `X | None` 类型）。

## 安装

```bash
# 1) 安装 wkbot 到 /usr/local/bin（含 wkbench）
cd wkbot
cargo build --release
sudo bash deploy/bootstrap.sh install
sudo bash deploy/bootstrap.sh ddl
sudo bash deploy/bootstrap.sh check
cd ..

# 2) 执行器配置
sudo install -d -m 0750 /etc/wkjobs
sudo cp ops/wkjobs/wkjobs.env.example /etc/wkjobs/wkjobs.env
sudo chmod 600 /etc/wkjobs/wkjobs.env
sudoedit /etc/wkjobs/wkjobs.env      # 填 WKJOBS_TOKEN、WKBOT_DSN

# 3) systemd
sudo cp ops/wkjobs/wkjobs.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wkjobs
curl -s http://127.0.0.1:9152/health
```

`wkjobs.service` 默认以 `boray` 用户运行。若 `/mnt/sefs/wkbot` 由 `bootstrap.sh` 以
`wkbot` 用户创建，需要让执行器用户进同一组：

```bash
sudo usermod -aG wkbot boray
sudo chgrp -R wkbot /mnt/sefs/wkbot
sudo chmod -R g+ws /mnt/sefs/wkbot
```

## 接后端

后端 `NewSystemJobHandler()` 启动时读取两个环境变量，改完要重启后端：

| 变量 | 示例 | 说明 |
|---|---|---|
| `WKJOBS_BASE_URL` | `http://192.168.31.207:9152` | 后端能访问到的执行器地址；后端在容器里时不要写 `127.0.0.1` |
| `WKJOBS_TOKEN` | 与 `wkjobs.env` 相同 | Bearer token，不一致会报“执行器鉴权失败” |

未配置 `WKJOBS_BASE_URL` 时，页面会显示“系统任务执行器未配置”，其余功能不受影响。

## 页面上的两个 wkbot 任务

| 任务 | kind | 作用 |
|---|---|---|
| 抓取预检 | `wkbot_check` | 跑 `wkbot --check`：SEFS 写 4 MB 探针 + RPDSQL ping |
| 站点抓取入库 | `wkbot_crawl` | 把种子清单写成文件，跑 `wkbot --seeds ...`，原文进 SEFS，元数据进 RPDSQL |

首次使用顺序：

1. 打开「自动化 → 系统任务」，先编辑“抓取预检”，确认 `数据根目录` 与 `RPDSQL 连接串`；
2. 点“立即运行”，运行记录摘要应出现 `backend=rpdsql connected=true`（日志里是 JSON）；
3. 编辑“站点抓取入库”，按行填种子 URL，设置并发/段大小，保存并运行；
4. 摘要应出现 `fetched=N failed=0 segments=N pages=N`。

`dsn` 留空时使用执行器环境里的 `WKBOT_DSN`。两者都没有时任务会直接失败，避免
落到内存后端却显示成功。任务配置里的 `dsn` 会明文存进 `wkjobs.db`，只应给管理员权限。

## 常见错误

| 现象 | 原因 |
|---|---|
| `wkbot 二进制不存在` | 没装 `wkbot`，或 `WKJOBS_WKBOT_BIN` 路径不对 |
| `未配置 RPDSQL 连接串` | 任务 `dsn` 与 `WKBOT_DSN` 都为空 |
| `Access denied for user ... to table` | 账号只有 `USAGE`；让 DBA 授予 `wkbot.*` 的 `SELECT/INSERT/UPDATE/DELETE`，否则 `--check` 会在读 `wkb_meta` 时失败 |
| `系统任务执行器不可达` | 后端 `WKJOBS_BASE_URL` 不对，或 9152 未放行 |
| `执行器鉴权失败` | 两边 `WKJOBS_TOKEN` 不一致 |
| `SEFS not mounted` | `/mnt/sefs` 没挂载，或服务启动早于挂载（unit 已加 `RequiresMountsFor=/mnt/sefs`） |

运行日志在 `$WKJOBS_VAR/logs/<job-id>/<run-id>.log`，命令行里的 `--dsn` 会被替换成
`***`；任务详情页只看最后 300 行。
