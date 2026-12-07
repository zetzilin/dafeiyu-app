# Dafeiyu (大肥鱼)

Website: [dafeiyu.zetzilin.com](https://dafeiyu.zetzilin.com) · [中文](README.md)

An AI companion who lives in your Telegram or QQ. She remembers what you talked about, messages you when she misses you, and in her free time browses the web for things she finds interesting and tells you about the best ones.

This repository is her Windows launcher: install it, add a few keys, and wake her up. All data stays on your own computer.

## What she does

- **Chats** on DeepSeek, with her own personality and way of talking, editable in the launcher.
- **Long-term memory**: turns chats into memories of your habits, your plans together and what happened; merges repeats and tucks away old trivia by herself.
- **Reaches out**: messages you as often as you set, follows up on plans; if your replies are flat she holds back for a while. Quiet hours for the night.
- **Browses the web** with Tavily, reads pages, remembers what is interesting and shares the best.
- **Stickers** that match her mood, when it fits.
- **Two ways to chat, pick one**: a Telegram bot, or her own QQ account.

## What you need

| Item | Required | For |
|---|---|---|
| Windows 10 / 11 | Yes | The launcher is Windows only |
| [DeepSeek API key](https://platform.deepseek.com/) | Yes | Her thinking and talking (pay as you go) |
| Telegram bot token | One of the two | Chatting on Telegram; get one from @BotFather |
| A QQ account for her | One of the two | Chatting on QQ; a separate account is best |
| [Tavily API key](https://tavily.com/) | Optional | Web access; 1,000 free searches a month |

## Install

Download the installer from the [website](https://dafeiyu.zetzilin.com) or the [Releases](../../releases) page.

For now, run from source:

1. Install [Python 3.11+](https://www.python.org/downloads/) (tick "Add Python to PATH").
2. Download this repository and run in its folder:
   ```
   pip install -r requirements.txt
   ```
3. Double-click `start_app.cmd` and follow the setup.

## How QQ works

QQ mode uses the **official QQ desktop app**: log in as her on this computer, and the launcher reads her messages and types replies in the background, the way a screen reader does. QQ is not modified, no protocol is reverse-engineered, and no token is needed.

Keep in mind:

- The computer, QQ and the chat window with you must stay open (minimized is fine, closed is not).
- While the computer is locked or asleep she cannot chat.
- Tencent does not encourage automating QQ; an account just for her is best.
- She cannot see the content of pictures yet, only that you sent one.

## Data and privacy

- Chats, memories, persona and settings are stored in `%APPDATA%\Dafeiyu\` and never sent to a server of ours (there is none).
- Keys are kept in Windows Credential Manager, readable only by your Windows account.
- To chat she sends what she needs to DeepSeek; to browse, to Tavily; on Telegram, through Telegram.
- The launcher backs her up once a day, and you can back up and restore by hand.

## Stickers

Stickers are **not included in this repository**. They are downloaded on first run from the original repository [diwer/ai-biaoqingbao](https://github.com/diwer/ai-biaoqingbao), for personal non-commercial use, under CC BY-NC-SA 4.0.

Credits: base whale-girl character: 上善无形; DeepSeek maid redesign: ZipZipPipe; stickers, captions and GIFs: ming.

## License

The code is under the [MIT License](LICENSE). Stickers keep their authors' license (above).
