# 修改记录

## 2026-12-21 — 合并 Feiyu-Supper 并适配 deepseek-pet

### 基线

- 上游：`maxmox996/Feiyu-Supper` `main` @ `8fed617`（Initial import of Feiyu Super）
- 本仓库：`qiu-xue-ji/deepseek` `main` @ `1f9fcdc`（deepseek-pet 技能包）
- 上游与本仓库为**无关历史**，通过 `git fetch upstream main` 后新建
  `feat/feiyu-pet-integration` 分支适配，再以 `--allow-unrelated-histories`
  合并回 `main`。冲突文件 `.gitignore` 取并集（保留本仓库隐私规则，并补充上游
  的 `.taste-skill/` 等条目）。

### 适配内容

1. **新增 `feiyu/pet/` 包**（从 `scripts/` 适配，使用相对导入）
   - `pet.py`：好感度、心情（天气基准/时间衰减/负面情绪处理）、聊天记录、日记、
     训练语料（含本地命中回复）。
   - `brain.py`：人格、长期/短期记忆、关系、情绪、成长与冲突消解、上下文构建。
   - `memory_vec.py`：同义词扩展 + TF-IDF 余弦的轻量语义检索、提取式摘要。
   - `filelock_util.py`：原子写 JSON + 跨进程文件锁。
   - `weather.py`：Open-Meteo 天气查询（默认城市/坐标仍读仓库根 `config.json`）。
   - `password.py`：PBKDF2-SHA256 加盐密码（CLI 使用）。
   - `config_util.py`：统一 `config.json` 读取。
   - `tone.py`：从 `deepseek_client.py` 拆出的心情分档与提示词常量，供
     `pet.py` 和 `service.py` 使用。
   - `deepseek_client.py`：保留为原技能 CLI 的同步模型调用（QQ 对话路径不用它）。
   - `service.py`：新增异步集成层 `prepare_turn()` / `finalize_turn()`，负责：
     按 SQLite 数据库所在目录重定位宠物状态文件（测试隔离、生产落在 `data/`）；
     把角色上下文 + 心情语气 + 安慰指令拼成 system prompt；调用上游
     `ChatModel`；回复后更新短期记忆、关系、情绪与训练计数；训练语料命中时
     直接本地回复（0 模型调用）。

2. **修改上游文件**
   - `feiyu/model.py`：`ChatModel.reply()` 新增可选参数
     `system_prompt`，不传时仍使用控制台配置的 `settings.system_prompt`，
     保持向后兼容。
   - `feiyu/onebot.py`：聊天处理流程接入 `feiyu.pet.service`：
     构建宠物上下文后调用模型；模型失败时仍发送原降级回复并记录宠物状态；
     回复发送成功后写入短期记忆/关系/训练计数；`/ping`、`/reset`、
     群聊触发规则、历史记录与去重逻辑保持不变。
   - `feiyu/main.py`：应用启动时调用 `configure_data_dir(runtime.database.parent)`，
     使 `pet_state.json`、`brain_state.json`、`password.json` 与
     `feiyu.sqlite3` 位于同一数据目录（默认 `data/`，测试时为临时目录）。
   - `README.md`：新增「宠物内核」使用说明。
   - `tests/test_pet_integration.py`：新增 3 个集成测试：
     聊天注入宠物上下文并持久化状态、不同会话短期记忆隔离、训练语料本地回复
     跳过模型调用。

3. **短期记忆会话隔离**
   - `feiyu/pet/brain.py` 的 `add_short_term()` 与 `build_context()` 增加可选
     `session_key` 参数：QQ 私聊按好友、群聊按群隔离短期记忆，避免串上下文；
     原 CLI 不传该参数时保持原有全局缓冲行为。

### 行为与兼容性

- 原有 `test_mvp.py` 的 4 个测试全部通过（认证/试聊、WebSocket 鉴权与重连、
  群聊触发与上下文持久化、发送失败/模型超时）。
- 新增 `test_pet_integration.py` 的 3 个测试全部通过；合计 `Ran 7 tests ... OK`。
- 原有环境变量与配置方式不变：`FEIYU_ADMIN_TOKEN`、`FEIYU_ONEBOT_TOKEN`、
  `FEIYU_MODEL_API_KEY`、控制台里的模型地址/模型名/历史轮数/群号白名单照旧。
- 隐私：宠物状态文件与 `data/` 目录继续被 `.gitignore` 忽略；本次提交未包含
  任何 API Key、Token 或运行时用户数据。
- 注意：QQ 对话路径不会主动联网查天气，只复用 `pet_state.json` 中当天已记录的
  天气类别，避免阻塞消息处理；独立天气 CLI 仍可联网查询。

### 验证命令

```sh
.venv/Scripts/python -m unittest discover -s tests -v
```
