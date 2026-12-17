"""WellKnown Cloud 服务包。

对应应用侧（WellKnown App）既有的 WeKnoraCloud 协议：
  * 签名：X-APPID / X-API-Key / X-Request-ID / X-Timestamp / X-Nonce / X-Signature
  * 模型：/api/v1/chat/completions、/api/v1/embeddings、/api/v1/rerank
  * 文档解析：POST /api/v1/doc/reader、GET /api/v1/doc/reader/<task_id>
  * 健康检查：GET /api/v1/health

数据面使用 RPDSQL 集群（MySQL 协议），并把现有 PostgreSQL 的表自动同步到
RPDSQL（见 syncing.py）。
"""

__version__ = "0.1.0"