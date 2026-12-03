# 使用已登录的 Codex / GPT 运行购物实验

实验与实时演示脚本增加 `--provider codex`。实际模型默认 `gpt-6-sol`，
可以用 `--model` 指定账户可用模型；`--reasoning-effort` 默认 low。
原 DeepSeek 后端保留，HTTP 服务的默认模型配置没有在本轮改动。

## 如何调用

先确认本机已安装 Codex CLI，并正常登录：

```bash
codex login status
# 未登录时在本机执行 codex login，按官方登录流程完成。
```

不需要从登录文件复制 access token，也不需要把聊天登录凭证当成 API key。
本项目只通过官方 `codex exec` 使用现有登录；账号仍受其模型权限和用量限制。
另一台机器、CI 或托管网站不能因为本机已登录就自动获得授权。

四条对话开发用例：

```bash
.venv/bin/python scripts/run_llm_experiments.py \
  --provider codex --model gpt-6-sol --reasoning-effort low \
  --dataset kroger --agents recommended --variants high --runs 1 --workers 2 \
  --scenario-path benchmark/recommendation_dialogue_kroger_development.json \
  --user-profiles benchmark/recommendation_dialogue_user_profiles.json \
  --basket-profiles benchmark/recommendation_dialogue_user_profiles.json \
  --output-root results/gpt_codex_dialogue_new_run
```

实时 Kroger 商品与本地车：

```bash
.venv/bin/python scripts/smoke_recommended_live.py \
  --provider codex --model gpt-6-sol --accept \
  --output outputs/gpt_codex_live_new_run.json
```

完整冻结主集（这个命令是运行方式，不表示本轮已跑完 GPT 60 条）：

```bash
.venv/bin/python scripts/run_llm_experiments.py \
  --provider codex --model gpt-6-sol --dataset kroger \
  --agents recommended --runs 1 --workers 2 \
  --output-root results/gpt_codex_main_new_run
```

原 DeepSeek 命令仍默认可用，也可显式传 `--provider deepseek`。
不同实验请使用新目录，不覆盖旧成绩。

## 程序如何运行

1. `create_llm` 创建 `CodexCLIClient`，现有状态机仍调用 `llm.chat(...)`。
2. 适配器把当前步骤的 system/user/assistant 消息序列编码为 JSON，交给独立 CLI 会话。
   这里不会把当前开发聊天、隐藏评分目标或参考购物车附加给模型。
3. 每次使用新的空临时目录、`--ephemeral`、只读模型沙箱、`--ignore-user-config`，
   禁用 shell、搜索、图片、项目说明读取等，不恢复其他会话。
   子进程不继承 Kroger、DeepSeek key 或项目 session secret。
4. GPT 返回 JSON；程序继续原有 UPC、证据、标签、数量、预算等校验，再决定状态流转。
   商家工具和购物车操作仍由既有程序执行。CLI 结果中若出现工具/文件操作事件，拒绝结果。
5. 记录 CLI `turn.completed` 的实际 token 用量，一次调用记作一次模型调用。
   登录/超时/CLI 失败与模型 JSON 错误分开统计；不会静默退回 DeepSeek。

本适配器支持 `recommended` 和 `interactive` 的 JSON 工作流。
旧 ReAct / Direct FC / ours 原生函数调用协议尚未适配到 CLI，参数不兼容时直接拒绝。
若要在托管服务使用 GPT API，需另接正式 API 客户端和相应服务端凭证。

### 显式 JSON 动作协议：与 baseline 一起运行

新增的 `--provider codex-json` 使用 `CodexJSONActionClient`。它将原工具定义、
完整对话和工具观察交给同一个隔离 CLI，要求输出
`{"content":"Thought: ...","tool_calls":[{"name":"...","arguments":{}}]}`。
程序将动作交还给原 agent 控制器执行；模型自身仍不能读文件或使用外部工具。
ReAct 的观察循环、Direct FC 的两轮盲执行和旧 ours 的验证流程没有改写。
当前协议是 `codex-json-actions-v3`，**不是原生 API function calling**，也不与旧的
DeepSeek 成绩混为同一实验。原 `--provider codex` 的限制保持不变。

```bash
.venv/bin/python scripts/run_llm_experiments.py \
  --provider codex-json --model gpt-5.6-luna --reasoning-effort low \
  --dataset kroger --agents direct_fc react ours recommended \
  --runs 1 --workers 4 --output-root results/luna_comparison_new_run
```

旧协议组 `ours / react / direct_fc` 使用相同工具、规则、用户回答与上限。
`recommended` 额外获得选后数量回答和整篮确认，必须标成独立交互协议：
其原始成功率不能直接证明最新设计优于 ReAct。此命令是在当前开发集复跑，
不构成 held-out 验证；一次运行也不能证明跨运行稳定性。
使用这一 provider 时，各方案的无效模型输出计入 agent failure，
CLI 认证/连接/超时等 provider 故障仍单独报告。输出保存源码哈希、数据集哈希、
模型请求名、reasoning effort 和轨迹。CLI 不报告可核对的 API 单价，费用保持 null。

当前通道关闭 CLI 的 apps、plugins、浏览器、外部执行、skills、子代理等能力，
每次用临时的 `model_instructions_file` 固定为纯推理后端指令，不加载编码代理基础提示。
这仅作用于该临时 CLI 调用，不修改用户全局配置。外部工具/文件动作输出直接判为
`inference_isolation_violation` agent failure，绝不能作为连接故障剔除后抬高成功率。
早期通道校准记录保留为 aborted，不与正式运行合并。
按官方事件定义，`item.type=error` 是非致命诊断，不等于顶层 `error` 或 `turn.failed`。
仅在 CLI 成功完成、输出合法且没有外部动作时接受模型结果；非致命诊断仅记录数量和
消息哈希，不记录可能涉及账户的原始诊断文字。致命事件、无效输出、越界动作仍分别处理。
当前 CLI 还可能先发出顶层 `Reconnecting...` 通知，再成功返回完整结果。
只在退出码为 0、恰有一个 `turn.completed`、输出合法且没有其他致命事件或外部动作时，
将这一特定通知作为成功重连处理，并在轨迹记录次数；其余顶层错误仍拒绝。

连接故障补跑使用 `scripts/retry_model_infrastructure.py`，原始记录保留在各方案的
`initial_attempt/`，所有尝试保留在 `attempts.jsonl`。仅 `infra_failure=true` 可补跑，
保留首个有效计分结果；已计分失败不再采样。2026-12-03 这轮的原始推理源码及数据
保留于 `results/luna_comparison_20261203/main_final/source_snapshot/`。

配置依据：[官方 Configuration Reference](https://learn.chatgpt.com/docs/config-file/config-reference)。
事件依据：[OpenAI Codex exec event schema](https://github.com/openai/codex/blob/main/codex-rs/exec/src/exec_events.rs)。

## 如何解释结果

这调用的是所指定的 GPT 模型，而不是让拥有开发历史的当前聊天代答。
CLI 自带系统指令和额外 token 开销，项目消息是在 CLI 提示中封装的；
温度和 DeepSeek 的 4096 输出 token 上限没有在 CLI 中等价设置。
因此使用单独的 `codex-json-inference-v1` 标记，不宣称是受控的 API 模型横向比较。

`temperature`、`max_tokens`、`api_cost_usd` 在 CLI 模型元数据中为 null；
脚本不使用 DeepSeek 单价估算 GPT 费用，也不把订阅用量解释为免费或无限。
先前的 DeepSeek 60/60 不会改名成 GPT 成绩。开发用例也不能当作完整主集准确率。

官方依据：
[非交互运行与 JSONL](https://developers.openai.com/codex/noninteractive/)、
[认证方式](https://developers.openai.com/codex/auth/)、
[配置参考](https://developers.openai.com/codex/config-reference/)。
