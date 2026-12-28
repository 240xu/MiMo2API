# MiMo2API 全链路离线协议化说明

## 架构
- \`app/mimo_protocol.py\`：纯 Python 标准库离线协议层（不 import httpx/requests，不做网络/文件 I/O）。
  - SSE 增量解码 \`SSEDecoder\` / \`MimoSSEParser\`：支持任意 chunk 边界、CRLF、BOM、注释、多行 data、\`[DONE]\`；
    react/chat（event: dialogId/message/usage/finish/error/web_search/sensitive_query...）与
    旧 fastchat（无 event 行、type=text、list citations、promptTokens）统一语义事件。
  - 请求构建：chat（react/fastchat 路由选择）、headers/cookies/params、conversation save/delete、
    upload info/parse、TTS generate、ASR recognize、claw RPC 帧。
  - 响应解析：usage 归一化、错误分类（401 loginUrl、451/461 封禁、87001/20031 验证、1113 余额不足、
    duplicate 429）、think 标签/流式状态机、上传/会话/TTS/ASR/用户信息/sign-key/genLoginUrl 解析。
  - 离线模型目录解析 \`build_model_catalog\` 与上下文参数 \`model_context\`。
  - 账号/cookie/cURL 离线解析（bash / cmd caret / -b / -H Cookie / 黑白名单新老 cookie 名 / slh）。
  - \`compute_x_sign\`、Claw WS RPC 请求/帧/转写解析。
- \`app/mimo_client.py\`：所有上游请求委托协议层；新增 \`get_config/get_user_info/get_sign_key/\`
  \`get_login_url/logout/get_ws_ticket/save_conversation/gen_upload_info/parse_resource/tts_*/asr_*\`。
- \`app/utils.py\`：\`parse_curl\` 与三步上传（genUploadInfo→PUT→resource/parse）使用协议层构建/解析。
- \`app/routes.py\`：模型发现默认离线目录（\`app/offline_catalog.json\`）；账号导入支持离线解析与
  \`skip_probe/offline\` 跳过探活；TTS/ASR 改用 MimoClient 协议方法；\`_get_tts_account\` 优先有效账号；
  \`sensitive_query/sensitive_title\` 正文作为兜底文本输出。
- \`app/claw_client.py\`：Claw 帧/转写/助手内容解析使用协议层。
- \`main.py\`：启动仅加载离线模型目录，不依赖在线探针。

## 离线模式开关
- 默认：\`/v1/models\` 与启动均使用 \`app/offline_catalog.json\`（11 模型，与抓取时线上一致），无网络等待。
- \`POST /v1/models/refresh\`：显式尝试在线刷新 bot/fastchat config，失败自动回退离线目录。
- \`MIMO_MODELS_ONLINE=1\`：允许 \`GET /v1/models\` 后台触发在线刷新。
- \`MIMO_OFFLINE=1\`：强制离线（refresh 也只用离线目录）。
- 账号：\`/api/parse-curl\` 纯离线；\`/api/account/import-cookie\` / \`import-curl\` 支持 cookie 字符串、
  cURL 或字段 JSON，传入 \`skip_probe: true\`（或 \`offline: true\`）跳过在线探活直接保存。
- \`POST /v1/chat/completions\` 支持 data URL 图片/文件上传；TTS/ASR 走协议客户端；
  Anthropic \`/v1/messages\`、Responses \`/v1/responses\` 保持兼容。

## 离线 fixtures（tests/fixtures）
真实抓取并脱敏（签名字段/账号 PII 已替换）：
- \`react_chat_thinking.sse\` / \`react_chat_plain.sse\` / \`react_chat_bad_model.sse\` /
  \`react_chat_unauthorized.json\` / \`fastchat_chat.sse\` / \`bot_config.json\` / \`fastchat_config.json\`
- \`upload_info.json\` / \`resource_parse.json\` / \`conversation_save.json\` / \`conversation_delete.json\`
- \`tts_generate.json\` / \`tts_status_pending.json\` / \`tts_status_success.json\`
- \`asr_recognize.json\` / \`asr_status.json\` / \`asr_upload_info.json\`
- \`user_mi_get.json\` / \`sign_key.json\`（signKey 已脱敏）/ \`gen_login_url.json\`
合成/错误补充：\`fastchat_legacy.sse\`、\`fastchat_legacy_error.sse\`、\`react_chat_message_error.sse\`、
\`react_chat_dup.sse\`、\`react_chat_sensitive.sse\`。

## 离线测试
\`\`\`bash
cd /opt/MiMo2API
.venv/bin/python -m unittest discover -s tests -v
# 或
tests/run_offline.sh
\`\`\`
当前 32 项全部通过：SSE 任意 chunk 切分/CRLF/BOM/多行 data、react 思考/普通、fastchat 新流与 legacy、
错误分类、think 标签流、模型目录、请求构建、上传/会话/TTS/ASR 响应解析、账号 cookie/cURL、Claw 帧、
X-Sign、以及 httpx mock 的 MimoClient 聊天/流式/错误/扩展方法与上传全流程。

## 实时回归（2026-12-27）
- \`/v1/models\` 200（离线目录 11 模型）
- \`/v1/chat/completions\` 非流式/流式 200（pong + reasoning_content）
- \`/v1/messages\` 200（thinking + text）
- \`/v1/responses\` 200（reasoning + message）
- \`/v1/audio/speech\` 200（RIFF wav 115KB）
- \`/v1/audio/transcriptions\` 200（\`你好，这是离线协议化测试。\`）
- 多模态上传+聊天 200（96×96 红色图片回答“红色”）；1×1 图片触发 sensitive_query 兜底为正文
- 管理员 \`/api/parse-curl\` 200；\`import-cookie\`/\`import-curl\` + skip_probe/offline 返回 ok/probed=false
- ObsidianArc \`mimo-v2.6-flash\`：\`/v1/models\` 200、非流式 200 pong、流式 200 reasoning 分片（临时 key 已删、设置已恢复）

## 备份
\`/opt/MiMo2API/app/*.bak-offline-20261227\`、\`/opt/MiMo2API/main.py.bak-offline-20261227\`。

## 范围说明（v2.6.13 更新）
- MiMo2API 服务本身无浏览器/CDP 依赖；自动注册链自 v2.6.13 起也已纯协议化（无浏览器/CDP），
  见 [PURE_PROTOCOL_CHAIN.md](PURE_PROTOCOL_CHAIN.md) 与 \`chain/\`。
- 旧版快照 **v2.6.12**（本文件原始版本，自动注册链为浏览器 + GLM 方案）保留在 tag \`v2.6.12\`。
- Claw WS 通道已协议化并做离线帧单测，当前 \`enableClaw\` 未启用，未做实时 WS 联调。
