# 部署依赖

网关本身跑在 206（`agent-gateway.service`，9150）。206 没有公网出口，搜索与快照抓取依赖 208。

## 1. SearXNG（208:8888）

208 上已有容器 `searxng`，宿主映射 `192.168.31.208:8888`。要求：

- 配置里 `search.formats` 包含 `json`；
- 至少一个可用引擎（当前 Bing 正常）。

验证：

```bash
curl -s 'http://192.168.31.208:8888/search?q=test&format=json' | head -c 200
```

## 2. tinyproxy（208:3128）

用于网关抓取搜索结果页（206 无出网）。安装与配置：

```bash
sudo apt-get update && sudo apt-get install -y tinyproxy
sudo sed -i -e 's/^Port .*/Port 3128/' \
  -e 's/^Listen .*/Listen 192.168.31.208/' \
  -e 's/^Allow 127.0.0.1/Allow 192.168.31.206/' \
  /etc/tinyproxy/tinyproxy.conf
sudo systemctl enable --now tinyproxy
```

验证（在 206 执行）：

```bash
curl -x http://192.168.31.208:3128 -o /dev/null -w '%{http_code}\n' https://example.com/
```

## 3. 网关配置

```json
{
  "search": {
    "enabled": true,
    "searxng_base_url": "http://192.168.31.208:8888",
    "snapshot_proxy": "http://192.168.31.208:3128"
  }
}
```

`snapshot_proxy` 只作用于搜索结果页抓取，不影响 LLM 代理与 SearXNG 请求。

## 4. 验收

```bash
SCOPE=$(cat /home/boray/agent-gateway/scope.token)
curl -s "http://127.0.0.1:9150/s/s_$SCOPE/search?q=boraydata&format=json"
```

严格模式下 `diagnostics.filtered` 为站外结果数，`results` 只保留白名单域名。
