# 邮件工具

| 工具 | 用途 | 脚本 |
| --- | --- | --- |
| [发送邮件](send_mail.md) | 通过 SMTP 发送纯文本或 HTML 邮件，支持内嵌图片和附件。 | [Python](send_mail.py) · [Go](send_mail.go) |
| [拉取邮件](fetch_mail.md) | 通过 IMAP 以只读方式拉取收件箱最近 3 天的新邮件，保存为 `.eml` 文件。登录一次后由后台进程保持连接，再次拉取时不用重新登录。与发送邮件共用 `config.json`。 | [Python](fetch_mail.py) · [Go](fetch_mail.go) |
| [下载 Gmail 邮件](fetch_gmail.md) | 仅支持 Gmail，帐号在脚本中设置。通过 IMAP 以只读方式下载收件箱近 24 小时的邮件，保存为 `.eml` 文件。 | [Python](fetch_gmail.py) |

## 配置文件

发送邮件和拉取邮件共用 `Mail/config.json`。将模板 [config.example.json](config.example.json) 复制为 `config.json`，再改成自己的帐号和服务器。Git 会忽略 `config.json`，不会提交密码。

字段名的前缀表示用途，没有前缀的由发送和拉取共用。每个脚本只读取自己需要的字段，其余会忽略。

| 字段 | 用途 |
| --- | --- |
| `username`、`password` | 邮箱帐号，发送和拉取共用。`username` 填完整的邮箱地址，`password` 填应用专用密码或授权码，不是网页登录密码。 |
| `smtp_*` | 发信服务器 |
| `imap_*` | 收信服务器 |
| `send_*` | 发送邮件的设置，见[发送邮件](send_mail.md#设置) |
| `fetch_*` | 拉取邮件的设置，见[拉取邮件](fetch_mail.md#设置) |

发信和收信用的是两台不同的服务器，需要分别填写。

| 邮箱 | `smtp_host` | `imap_host` | 获取密码 |
| --- | --- | --- | --- |
| Gmail | `smtp.gmail.com` | `imap.gmail.com` | 开启两步验证后，创建应用专用密码。部分组织帐号受管理员策略限制。[Google 帮助](https://support.google.com/accounts/answer/185833?hl=zh-Hans) |
| QQ 邮箱 | `smtp.qq.com` | `imap.qq.com` | 在网页版设置中开启 SMTP 和 IMAP 服务，并生成授权码。[QQ 邮箱帮助](https://service.mail.qq.com/) |

其他邮箱填写服务商提供的地址。`smtp_security` 和 `imap_security` 可以填 `ssl` 或 `starttls`，默认为 `ssl`。`ssl` 表示连接时立即使用 TLS，`starttls` 表示建立连接后先升级到 TLS，再登录。端口一般不用填，默认值如下。

| 加密方式 | `smtp_port` | `imap_port` |
| --- | --- | --- |
| `ssl` | `465` | `993` |
| `starttls` | `587` | `143` |
