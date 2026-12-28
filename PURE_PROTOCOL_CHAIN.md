# MiMo 纯协议自动注册链（v2.6.13）

本版本起，MiMo 自动补号/注册链已**完全纯协议化**：不依赖 Chrome/CDP，不做浏览器 UI 自动化，全部通过 HTTP 协议完成。

> 版本快照说明：**v2.6.12** 为旧版快照（MiMo2API 全链路离线协议化，自动注册链仍为浏览器 + GLM 方案），原始文档保留在 tag `v2.6.12` 的 [OFFLINE_PROTOCOL.md](https://github.com/240xu/MiMo2API/blob/v2.6.12/OFFLINE_PROTOCOL.md)。**v2.6.13** 为纯协议自动注册链上线版本。

## 组成（`chain/`）

| 模块 | 职责 |
| --- | --- |
| `chain/miverify_v2.py` | MiVerify v2 `/captcha/v2/data` 事件生成：RSA-2048 PKCS1v15 + AES-128-CBC/PKCS7 构造 `s/d/a`，获取 `t=1` 挑战参数 |
| `chain/geetest_v2.py` | Geetest fullpage/slide3 纯协议求解：`gettype.php` → `get.php`(w) → `ajax.php` → `is_next=true&type=slide3` → 图片解扰/缺口定位 → 拟人轨迹与 w → slide validate → Xiaomi `/captcha/v2/gt/dk/verify` 换 flag |
| `chain/reg_proto.py` | 纯协议邮箱注册：EUI/AES 字段加密 → `sendEmailRegTicket` → 邮箱 OTP → `verifyEmailRegTicket` |
| `chain/login_proto.py` | 纯协议登录与 studio SSO：`genLoginUrl` → `serviceLoginAuth2` → `identity/authStart` 邮箱 OTP → `identity/result/check` → `mimo.mi.com/sts` → studio cookies → `user/mi/get` |
| `chain/mail_sepic.py` | Cloudflare Worker 邮箱 OTP 读取（`_full` 严格按 message id 匹配；`wait_otp` 优先使用 list 中 code） |
| `chain/chain_run.sh` | 自动补号链编排：邮箱 → 注册 → SSO harvest → box 快照 → idmap → MiMo2API 导入 → completion 验证 |

## 协议要点

1. **注册事件**：`/captcha/v2/data` 的 `s`/`d` 采用 MiVerify 前端同一套 RSA/AES 加密（公钥内置在 JS 中）；宿主机直连 CN IP 返回 `t=1`（Geetest slide），海外出口会返回 `t=4`（Google reCAPTCHA）。
2. **Geetest v2**：还原 fullpage 9.2.0 / slide 7.9.3 / gct 协议。图片按 Ut 位置置换解扰后，用 bg/fullbg 差分 + slice alpha 形状匹配定位缺口；轨迹使用 `W` 同构编码 + `$_BBEl` 混淆（取模必须使用原始轨迹长度），并携带拟人抖动、完整 `ep.tm` 导航对象、`imgload/passtime/h9s9/rp`。无需浏览器或外部视觉模型。
3. **邮箱注册**：`sendEmailRegTicket` 需要注册页同源 `vToken/vAction` cookie；OTP 从自己的 Cloudflare Email Worker 邮箱读取；`verifyEmailRegTicket` 接收密文 email/password、ticket、region、sid、qs 等字段。
4. **登录/SSO**：密码登录通过 `serviceLoginAuth2` 后返回 `securityStatus=16`，需走 `identity/authStart` 的邮箱 OTP（`flag=8`）；验证后跟随跳转到 studio 并获取 `mimo-mi-st_serviceToken/ph/slh`、`userId`。
5. **OTP 取码**：邮箱 Worker 的 KV/list 与 latest 存在传播延迟，`mail_sepic._full` 必须严格校验 message id，避免把上一封邮件（如注册 OTP）当成新 OTP；链内按时间与已有 id 去重。

## 配置（环境变量）

仓库不包含任何账号密码、邮箱 API 密钥或内部代理地址：

```bash
export MIMO_PASSWORD='<账号密码>'                 # 注册与登录账号密码
export MIMO_MAIL_API_BASE='https://mail-api.sepic.space/api'
export MIMO_MAIL_API_KEY='<邮箱 Worker API key>'
export MIMO_MAIL_PROXY=''                       # 可选；邮箱读取代理
export MIMO_PROXY=''                            # 可选；SSO 登录代理；注册/Geetest 建议直连 CN
export MIMO_CHAIN_DIR=/opt/mimo-chain
export MIMO_REG_DIR=/opt/mimo-chain/reg
export MIMO_PROTO_DIR=/opt/mimo-chain/proto
export MIMO_API_BASE=http://127.0.0.1:18082
export MIMO_API_KEY=sk-mimo                    # 本机 MiMo2API API Key
```

依赖：Python 3.10+、`requests`、`cryptography`、`numpy`、`Pillow`。

## 部署

`chain/` 下脚本可直接复制到生产目录（如 `/opt/mimo-chain/proto/`），`chain_run.sh` 放到 `/opt/mimo-chain/chain_run.sh` 并赋可执行权限；配好环境变量后运行，或接入 systemd `chain.service` / `chain.timer`。

## 已验证结果

- 纯协议事件 + Geetest v2 slider 返回 Xiaomi `code=0, data.result=true, data.token`。
- 纯协议注册（send → OTP → verify）成功并创建账号。
- 纯协议 `identity/authStart` 邮箱 OTP → studio SSO → `user/mi/get` 200。
- 完整链实跑 `CHAIN-OK`：MiMo2API import `probed=true, is_valid=true`，补全接口返回 `pong`；`browser-chain` 全程未启动。
