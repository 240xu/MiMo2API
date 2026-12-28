# chain/ — 纯协议自动注册链

本目录是完整无浏览器注册/补号链的实现与部署脚本，协议说明见仓库根目录 [PURE_PROTOCOL_CHAIN.md](../PURE_PROTOCOL_CHAIN.md)。

## 快速使用

```bash
export MIMO_PASSWORD='<password>'
export MIMO_MAIL_API_KEY='<mail worker api key>'
export MIMO_MAIL_API_BASE='https://mail-api.sepic.space/api'
export MIMO_PROXY=''          # 可选
export MIMO_API_KEY='sk-mimo' # MiMo2API API key

# 单步
python3 reg_proto.py --email u<hex>@sepic.space --json-out /tmp/result.json --otp-budget 180 --no-follow
python3 login_proto.py --email <same> --out /tmp/harvest.json --otp-budget 180

# 整链（需按环境变量配置目录/接口）
bash chain_run.sh
```

## 注意

- 不要提交密码、邮箱 Worker key、代理地址或真实账号信息；全部用环境变量注入。
- Geetest v2 solver 依赖当前 fullpage 9.2.0 / slide 7.9.3 协议；上游改版时需更新。
- 邮箱 OTP 投递/可见可能有 30–60s 延迟，链内字节预算已留足；OTP 取码需严格按新邮件 id 过滤。
