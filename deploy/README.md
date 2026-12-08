# 把大肥鱼放到服务器上（Telegram 无界面版）

适合放在 Oracle Cloud 的永久免费 Linux 机器、Google Cloud e2-micro，或者任何一台 Linux 小机器上。
她只能用 Telegram 聊天，因为 QQ 模式要 Windows 桌面。

## 1. 装好环境（Ubuntu）

```bash
sudo apt update && sudo apt install -y git python3
sudo timedatectl set-timezone Asia/Shanghai     # 改成你所在的时区，她按这个时间判断白天黑夜
git clone https://github.com/zetzilin/dafeiyu-app.git ~/dafeiyu-app
```

这个模式只用 Python 自带的库，不用装别的包。

## 2. 填密钥

```bash
cd ~/dafeiyu-app/deploy
cp dafeiyu.env.example ~/dafeiyu.env
chmod 600 ~/dafeiyu.env
nano ~/dafeiyu.env        # 填上 DeepSeek、Telegram，Tavily 可选
```

## 3. 第一次启动（新的一只，空白开始）

```bash
cd ~/dafeiyu-app
set -a; . ~/dafeiyu.env; set +a
DAFEIYU_HOME=~/dafeiyu-data python3 headless.py --lang zh --name 大肥鱼
```

日志里会出现一行 `/bind xxxx`，在 Telegram 里私聊她的机器人，把这行发过去，她就认你了。确认能聊天后按 Ctrl+C 停掉。

## 4. 想带走现在这只的记忆

在 Windows 上关掉启动器，把 `%APPDATA%\Dafeiyu` 里的这几项复制到服务器的 `~/dafeiyu-data`：
`chat.sqlite3`、`persona.md`、`settings.json`、`stickers`（文件夹）。
记忆、性格、设置和 Telegram 的绑定都会跟着走，不用重新 /bind。
同一个 Telegram 机器人不能两边同时开，复制完后记得别再启动 Windows 上的启动器。

## 5. 开机自启

```bash
sudo cp ~/dafeiyu-app/deploy/dafeiyu.service /etc/systemd/system/
sudo nano /etc/systemd/system/dafeiyu.service     # 改 User 和路径
sudo systemctl enable --now dafeiyu
journalctl -u dafeiyu -f                          # 看日志
```

## 日常

- 更新：`cd ~/dafeiyu-app && git pull && sudo systemctl restart dafeiyu`
- 她的数据在 `~/dafeiyu-data`，备份就复制这个文件夹。
- 在 Telegram 里发 /pause、/resume、/status 控制她。
