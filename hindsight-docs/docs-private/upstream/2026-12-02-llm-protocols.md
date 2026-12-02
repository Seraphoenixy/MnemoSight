# 2026-12-02 生成协议收敛

本轮继续以 `a4299d0d7db09393484aa72cdb1bf0b4a8d5daa7` 为上游评估边界。Git 传输仍不可用，改由 GitHub API 核对 `hindsightai/hindsight` 的 `main`，该提交仍是当前最新提交。

评估边界上的两个最新提交为：

| 上游 SHA | 决定 | 理由 |
| --- | --- | --- |
| `a4299d0d7db09393484aa72cdb1bf0b4a8d5daa7` | 跳过 | 只更新已裁剪的 Superagent 集成 `uv.lock`。 |
| `2ddebdec1325010e7bb7ab01ba781007bfa82c09` | 跳过 | 只更新已裁剪的 Strands 集成 `uv.lock`。 |

## 最终协议

- `openai`：OpenAI Chat Completions，`/v1/chat/completions`
- `openai-responses`：OpenAI Responses，`/v1/responses`
- `anthropic`：Anthropic Messages，`/v1/messages`

内部测试与禁用模式只保留 `mock`、`none`，不对控制台暴露。托管 llama.cpp 不是第四种协议：使用 `provider=openai`、`base_url=llamacpp://managed`，内部仍通过 Chat Completions 的 `/v1/chat/completions` 调用。

## 移除范围

- ChatGPT、Codex、Cursor、Antigravity、Copilot、Nous 与 xAI OAuth 登录。
- Gemini、Vertex AI、Bedrock、Fireworks、LiteLLM Router 等生成 provider。
- Groq、Ollama、LM Studio、DeepSeek、OpenRouter、MiniMax、Meta、opencode-go 等别名。
- `package.module:ClassName` 自定义 LLM provider 加载。
- Gemini/Vertex 生成的 safety settings，包括银行配置 API、控制台、TypeScript SDK、OpenAPI 与文档入口。

## 保留范围

- Embeddings、reranker、decision model 的 Gemini、Vertex AI、LiteLLM 等独立能力。
- Hindsight Cloud 登录，因为它服务于 decision model、embeddings 和 reranker，不参与生成协议选择。
- OpenAI-compatible 网关、本地服务器和 `base_url` 兼容配置；它们通过上述三种协议之一接入。

## 验证

- 协议、配置、批处理、追踪、多 LLM、OpenAI-compatible 与 API 回归共 832 项执行；首次运行有 4 项失败，其中 1 项是误跑真实模型验收用例，其余 3 项已修正并单独复跑通过。
- 全量 Python 收集通过，共 `12,728` 项。
- Control Plane `524` 项通过、`10` 项跳过；TypeScript 类型检查和相关 ESLint 通过。
- TypeScript SDK `137` 项通过、`27` 项跳过。
- `compileall`、Ruff、ty 与两类 Git 补丁检查通过。
