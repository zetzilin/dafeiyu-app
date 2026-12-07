# 大肥鱼 Dafeiyu

官网：[dafeiyu.zetzilin.com](https://dafeiyu.zetzilin.com) · [English](README.en.md)

一个住在你 Telegram 或 QQ 里的 AI 伙伴。她会记住你们聊过的事，想你了会主动找你，有空还会按自己的兴趣上网逛逛，把看到的有意思的东西讲给你听。

这个仓库是她的 Windows 启动器：装好、填几个密钥，就能把她叫醒。所有数据都存在你自己的电脑上。

## 她能做什么

- **聊天**：基于 DeepSeek，有自己的性格和说话方式，性格可以在启动器里改。
- **长期记忆**：把聊天整理成记忆，记得你的习惯、你们的约定、发生过的事；会自己合并重复的、收起过时的。
- **主动找你**：按你设的频率想你、追问约好的事；你回得很淡她会少打扰一阵。夜里可以设免打扰。
- **自己上网逛**：用 Tavily 搜索，读网页、记下有意思的东西，挑最好的分享给你。
- **表情包**：聊到合适时按心情发一张。
- **两种聊天方式，二选一**：Telegram 机器人，或者她自己的 QQ 号。

## 需要准备

| 东西 | 必须吗 | 用来做什么 |
|---|---|---|
| Windows 10 / 11 | 必须 | 启动器只支持 Windows |
| [DeepSeek API Key](https://platform.deepseek.com/) | 必须 | 她用来思考和说话（按量付费） |
| Telegram 机器人 Token | 二选一 | 用 Telegram 聊天时需要，向 @BotFather 申请 |
| 一个给她用的 QQ 号 | 二选一 | 用 QQ 聊天时需要，建议单独注册一个 |
| [Tavily API Key](https://tavily.com/) | 可选 | 让她能上网，免费版每月 1,000 次 |

## 安装

到 [官网](https://dafeiyu.zetzilin.com) 或 [Releases](../../releases) 页面下载安装包。

现在可以先从源码运行：

1. 安装 [Python 3.11+](https://www.python.org/downloads/)（安装时勾选 "Add Python to PATH"）。
2. 下载这个仓库，在文件夹里运行：
   ```
   pip install -r requirements.txt
   ```
3. 双击 `start_app.cmd`，按向导一步步来。

## 用 QQ 聊天是怎么回事

QQ 模式用的是腾讯**官方的电脑版 QQ**：在这台电脑上登录她的号，启动器像读屏软件一样替她读消息、在后台打字发送。不改 QQ、不破解协议、不需要申请任何令牌。

需要注意：

- 电脑和 QQ 要一直开着，和你的聊天窗口要开着（可以最小化，别关掉）。
- 电脑锁屏或睡眠时她收发不了消息。
- 自动操作 QQ 不是腾讯鼓励的用法，建议给她单独注册一个号。
- 她暂时看不到图片内容，只知道你发了一张图。

## 放到服务器上

没有 Windows 电脑一直开着？可以在 Linux 小服务器上跑无界面版（只支持 Telegram），步骤见 [deploy/README.md](deploy/README.md)。

## 数据和隐私

- 聊天记录、记忆、性格和设置都存在 `%APPDATA%\Dafeiyu\`，不会上传到任何我们的服务器（我们也没有服务器）。
- 密钥存在 Windows 凭据管理器里，只有你的 Windows 账号能读。
- 她聊天时会把需要的内容发给 DeepSeek；上网时发给 Tavily；用 Telegram 时经过 Telegram。
- 启动器每天自动备份一次，也可以手动备份、恢复。

## 表情包

表情包**不包含在这个仓库里**，第一次运行时从原作者的仓库 [diwer/ai-biaoqingbao](https://github.com/diwer/ai-biaoqingbao) 下载，仅供个人非商业使用，许可证为 CC BY-NC-SA 4.0。

署名：基础鲸鱼娘角色：上善无形；DeepSeek 女仆二次设计：ZipZipPipe；表情改绘、配字与 GIF：ming。

## 许可证

代码采用 [MIT 许可证](LICENSE)。表情包使用其原作者的许可证（见上）。
