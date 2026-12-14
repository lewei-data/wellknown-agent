# 部署与容器运维

项目目录：`/opt/sefs/MetaHub`。应用由 Docker Compose 编排，前端、后端、PostgreSQL、Redis、DocReader 均在同一 compose 项目中。

## 关键约束

1. **Compose 项目名固定为 `weknora`**（写在 `.env` 的 `COMPOSE_PROJECT_NAME`）。compose 里的具名卷未声明前缀，项目名决定实际卷名；不固定会新建空数据库。
2. 本机 `docker` 是 **snap 包**，只能看到 `home` 接口下的路径：
   - 在 `/opt/sefs` 目录执行 `docker compose` 会报 `no configuration file provided: not found`，因此必须用 compose 插件二进制的绝对路径加 `-f`。
   - snap 版 dockerd 不能把 `/opt/sefs` 作为 bind mount 源，挂载文件放在 `/home/boray/metahub-binds/`。
3. 必须同时传两个 `-f`：`docker-compose.yml` + `docker-compose.override.yml`。override 把镜像指向可达镜像源并改写挂载路径；只传第一个会直连 Docker Hub 失败。
4. 卷表合并用普通 `volumes:`，**不要用 `!override`**——那会替换掉基础文件里的具名卷，导致 `docreader-auth-init` 找不到 `/run/docreader-auth/token`。

## 启动与停止

在宿主机终端执行（非沙箱环境）：

```bash
# 停旧服务（不加 -v，保留数据卷）
cd /home/boray/WeKnora && sudo docker compose down

# 启动 WellKnown
sudo /snap/docker/current/usr/libexec/docker/cli-plugins/docker-compose \
  -f /opt/sefs/MetaHub/docker-compose.yml \
  -f /opt/sefs/MetaHub/docker-compose.override.yml \
  up -d

# 状态检查
sudo docker ps --format '{{.Names}}\t{{.Status}}' | grep -E 'MetaHub|WeKnora'
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.31.206:18080/
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18081/
```

预期：只剩 `WellKnown-*` 容器；`WellKnown-app`、`WellKnown-docreader` 为 healthy；18080 返回 `200`，18081 返回 `401`。`weknora-docreader-auth-init-1` 显示 `Exited` 是一次性初始化容器正常退出。

## 挂载文件同步

以下文件在容器中从 `/home/boray/metahub-binds/` 读取。修改项目内源文件后，**必须同步复制**才会进容器：

| 项目内源文件 | 容器挂载源 |
| --- | --- |
| `config/config.yaml` | `/home/boray/metahub-binds/config.yaml` |
| `docker/searxng/settings.yml` | `/home/boray/metahub-binds/settings.yml` |
| `misc/dex-config.yaml` | `/home/boray/metahub-binds/dex-config.yaml` |
| `docreader/init_token.py` | `/home/boray/metahub-binds/init_token.py` |

```bash
cp -a /opt/sefs/MetaHub/config/config.yaml /home/boray/metahub-binds/config.yaml
cp -a /opt/sefs/MetaHub/docker/searxng/settings.yml /home/boray/metahub-binds/settings.yml
cp -a /opt/sefs/MetaHub/misc/dex-config.yaml /home/boray/metahub-binds/dex-config.yaml
cp -a /opt/sefs/MetaHub/docreader/init_token.py /home/boray/metahub-binds/init_token.py
```

## 前端静态文件与内部文档

前端容器把 `/usr/share/nginx/html` 作为静态根；应用与本站文档在同一容器中：

- `/` — 应用（SPA）
- `/docs/` — 内部文档站（VitePress 构建产物）

若只更新了静态产物、未重建镜像，按下面步骤热更新。**snap 版 `docker` 读不到 `/opt/sefs`**，必须先拷到 home 目录再 `docker cp`；同时要更新 nginx 模板，让旧镜像也支持 VitePress 的无扩展名文档路径：

```bash
cd /opt/sefs/MetaHub/frontend && npm run build

rm -rf /home/boray/metahub-dist
cp -a /opt/sefs/MetaHub/frontend/dist /home/boray/metahub-dist
cp -a /opt/sefs/MetaHub/frontend/nginx.conf /home/boray/metahub-nginx.conf
sudo docker cp /home/boray/metahub-dist/. WellKnown-frontend:/usr/share/nginx/html/
sudo docker cp /home/boray/metahub-nginx.conf \
  WellKnown-frontend:/etc/nginx/templates/default.conf.template

# 重启容器：entrypoint 用容器原有环境变量重建 config.js 与 nginx 配置，
# 不会把 MAX_FILE_SIZE_MB=100 / DEFAULT_LOCALE=zh-CN 冲成默认值
sudo docker restart WellKnown-frontend
rm -rf /home/boray/metahub-dist /home/boray/metahub-nginx.conf

curl -s -o /dev/null -w '%{http_code}\n' \
  http://192.168.31.206:18080/docs/08-internal/01-overview
```

最后一条返回 `200` 即文档站可用。不要直接从 `/opt/sefs/...` 执行 `docker cp`（报 `lstat /opt/sefs: no such file or directory`），也不要手动用默认环境变量 `envsubst`——那会把运行时的 `MAX_FILE_SIZE_MB=100`、`DEFAULT_LOCALE=zh-CN` 覆盖掉。

长期生效则重建前端镜像：

```bash
sudo /snap/docker/current/usr/libexec/docker/cli-plugins/docker-compose \
  -f /opt/sefs/MetaHub/docker-compose.yml \
  -f /opt/sefs/MetaHub/docker-compose.override.yml \
  up -d --build frontend
```

当前网络下拉基础镜像可能失败，先用上面的热复制方式恢复。

## 回退

```bash
sudo /snap/docker/current/usr/libexec/docker/cli-plugins/docker-compose \
  -f /opt/sefs/MetaHub/docker-compose.yml \
  -f /opt/sefs/MetaHub/docker-compose.override.yml \
  down
cd /home/boray/WeKnora && sudo docker compose up -d
```

原始源码备份仍在 `/home/boray/WellKnown`，未做覆盖修改。
