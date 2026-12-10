# A2A 协议与运营全景

## 结论前置

- A2A（Agent-to-Agent）解决的是「智能体之间」的发现与任务委派；MCP 解决的是「智能体与工具/数据之间」的调用。两者互补，不互斥，也不互相替代。
- 核心对象只有五个：Agent Card、Task、Message、Artifact、Context。抓住这五个就能读懂大部分交互。
- 本平台公开端点：`POST /a2a/v1`，JSON-RPC 2.0，支持 `SendMessage` / `GetTask` / `ListTasks` / `CancelTask`，请求必须带 `A2A-Version: 1.0`，**不支持** streaming 与 push webhook。
- 运营只看五个数：调用量、成功率、P95 延迟、任务取消率、异常码分布。

## 一、A2A 要解决的问题

| 问题 | 传统做法 | A2A 的解法 |
| --- | --- | --- |
| 跨厂商互调 | 每家一套私有 API | 统一的 JSON-RPC 方法名与数据结构 |
| 能力发现 | 人工读文档对接 | 机器可读的能力卡（Agent Card） |
| 任务委派 | 同步 HTTP 调用，超时就断 | 有状态的任务对象，可查询、可取消 |
| 长任务 | 客户端无限等待 | 异步状态机 + 轮询 |
| 产物交换 | 自定义字段约定 | 统一的 Artifact 结构 |

一句话：A2A 让「一个智能体把活交给另一个智能体」这件事有标准做法，而不是每次都重新对接。

## 二、核心概念

| 概念 | 作用 | 关键内容 |
| --- | --- | --- |
| Agent Card | 能力声明 | 名称、描述、版本、服务地址、skills、输入输出模态、认证方式 |
| Task | 一次委派的工作单元 | `id`、`status`（状态机）、输入与产出 |
| Message | 任务内的消息 | `role`（user/agent）+ `parts`（文本、文件、结构化数据） |
| Artifact | 任务产物 | 文件、结构化结果、链接，归属于某个 Task |
| Context | 会话上下文 | 串联多轮任务，是 `contextId` 的载体 |

关系：一个 Context 下可以有多个 Task；一个 Task 内有多条 Message；任务完成后产出若干 Artifact。

## 三、典型流程

1. **发现**：上游获取能力卡，读取该智能体支持哪些技能。A2A 生态中能力卡常见路径为 `/.well-known/agent-card.json`（具体路径以对端实现为准，需核实）。
2. **发起**：调用 `SendMessage`，提交 message 与可选的 `contextId`。
3. **状态流转**：任务从 `submitted` 进入 `working`，最终进入终态。
4. **查询**：用 `GetTask(taskId)` 轮询状态与中间结果。
5. **取产物**：任务进入 `completed` 后，从结果中读取 artifacts。
6. **取消**：需要中止时调用 `CancelTask(taskId)`。

本平台不支持 streaming，因此第 4 步的轮询策略必须由客户端自行设计（建议从 1 秒起，逐步退避到 5 秒）。

## 四、与 MCP 的分工

| 维度 | MCP | A2A |
| --- | --- | --- |
| 面向对象 | 智能体 ↔ 工具 / 数据源 | 智能体 ↔ 智能体 |
| 交互模式 | 客户端—服务器，请求响应 | 对等协作，任务委派 |
| 典型动作 | 调用函数、读取资源、使用提示模板 | 提交任务、查询状态、取回产物 |
| 协议形态 | JSON-RPC | JSON-RPC over HTTP |
| 状态 | 通常无长任务状态 | 有显式任务状态机 |

组合方式：一个 A2A 智能体在被调用后，内部通过 MCP 去调用数据库、内部系统或第三方 API。也就是说，MCP 是「手」，A2A 是「同事之间的电话」。

## 五、本平台 A2A 服务

端点与请求头：

```
POST /a2a/v1
Content-Type: application/json
A2A-Version: 1.0
Authorization: Bearer <token>
```

支持的方法：

| 方法 | 作用 | 关键参数 |
| --- | --- | --- |
| SendMessage | 提交消息并创建/推进任务 | message、contextId（可选） |
| GetTask | 查询单个任务状态与产物 | taskId |
| ListTasks | 列出任务 | contextId（必须） |
| CancelTask | 取消任务 | taskId |

请求示例：

```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "method": "SendMessage",
  "params": {
    "message": {
      "role": "user",
      "parts": [{"type": "text", "text": "帮我判断这个工况该选哪种传感器"}]
    },
    "contextId": "ctx-abc"
  }
}
```

成功响应（结构示意）：

```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "result": {
    "task": {"id": "task-123", "status": "submitted"}
  }
}
```

错误响应：

```json
{
  "jsonrpc": "2.0",
  "id": "req-001",
  "error": {"code": -32602, "message": "invalid params"}
}
```

能力边界（必须在上游对接时明确告知）：

- 不支持 SSE/streaming，不能期待增量输出。
- 不支持 push notification webhook，不会主动回调上游。
- 因此长任务只能轮询，客户端要有超时与放弃策略。

## 六、运营视角的关键指标

| 指标 | 定义 | 采集维度 | 异常信号 |
| --- | --- | --- | --- |
| 调用量 | 单位时间请求数 | method、来源、版本 | 某来源突增/突降 |
| 成功率 | 业务成功 / 总请求 | method、来源 | 连续下滑 |
| P95 延迟 | 95 分位响应时间 | method | 超过目标 1.5 倍 |
| 任务取消率 | 取消任务 / 创建任务 | 来源 | 升高说明体验或超时有问题 |
| 异常码分布 | 各错误码占比 | 版本、来源 | 401/429 占比异常升高 |

建议：所有指标都按「method × 来源 × 版本」三个维度拆分，否则平均值会掩盖局部故障。

## 七、常见误解

1. **「A2A 可以替代 MCP」**——不能，层次不同，一个是智能体协作，一个是工具调用。
2. **「有 Agent Card 就能被自动发现」**——不能，还需要注册到目录、发布公告，或由上游手工配置。
3. **「不支持 streaming 就是能力弱」**——只是取舍，轮询同样能完成长任务，只是体验有差异。
4. **「A2A 一定走公网」**——也可以部署在内网或专线，协议本身不限定网络形态。
5. **「任务提交后可以不查」**——A2A 是异步语义，不查询就不知道结果，必须实现轮询。
