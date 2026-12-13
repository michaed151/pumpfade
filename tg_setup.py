"""Telegram 設定：只要貼上 bot 金鑰，chat id 會在你按「開始」後自動抓到。

金鑰存在這支手機的 ~/.pumpfade_env（只有自己讀得到），不會上傳到任何地方。
用法：python tg_setup.py           # 已設定就問要不要沿用
      python tg_setup.py --reset   # 重新設定
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ENV = os.path.expanduser("~/.pumpfade_env")
TOKEN_RE = re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}")


def api(tok, method, http_timeout=35, **params):
    url = f"https://api.telegram.org/bot{tok}/{method}"
    data = urllib.parse.urlencode(params).encode() if params else None
    with urllib.request.urlopen(url, data=data, timeout=http_timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def load():
    tok = chat = ""
    if os.path.exists(ENV):
        for line in open(ENV, encoding="utf-8"):
            m = re.match(r"export (TG_TOKEN|TG_CHAT)='(.*)'", line.strip())
            if m and m.group(1) == "TG_TOKEN":
                tok = m.group(2)
            elif m:
                chat = m.group(2)
    return tok, chat


def save(tok, chat):
    with open(ENV, "w", encoding="utf-8") as f:
        f.write(f"export TG_TOKEN='{tok}'\nexport TG_CHAT='{chat}'\n")
    os.chmod(ENV, 0o600)


def ask(prompt):
    try:
        return input(prompt)
    except EOFError:
        return ""


def main():
    tok, chat = load()
    if tok and chat and "--reset" not in sys.argv:
        if ask("  已經設定過 Telegram。直接按 Enter 沿用，輸入 r 再按 Enter 重新設定: ").strip().lower() != "r":
            print("  沿用原本的 Telegram 設定")
            return
    print()
    print("  需要一支自己的 Telegram 機器人（免費，約 1 分鐘）：")
    print("  1. Telegram 搜尋 @BotFather，傳 /newbot")
    print("  2. 依指示取名，名稱最後要是 bot，例如 my_pump_alert_bot")
    print("  3. 複製它給你的金鑰（像 123456789:AAH... 的一長串）")
    print("  貼上方式：在這個黑色畫面上長按，選 Paste。")
    print()
    for _ in range(3):
        raw = ask("  貼上 bot 金鑰後按 Enter（不想要推播就直接按 Enter）: ")
        if not raw.strip():
            save("", "")
            print("  已略過推播。之後想開啟，輸入 pumpfade telegram")
            return
        m = TOKEN_RE.search(raw)  # 自動去掉貼上時多出的 [200~ 之類亂碼
        if not m:
            print("  看起來不像金鑰，請再貼一次。")
            continue
        tok = m.group(0)
        try:
            me = api(tok, "getMe", http_timeout=15)["result"]
            break
        except (urllib.error.URLError, OSError, KeyError, ValueError):
            print("  這組金鑰無法使用（可能複製不完整，或網路有問題），請再試一次。")
    else:
        save("", "")
        print("  先略過推播，之後輸入 pumpfade telegram 再設定。")
        return

    name = me.get("username", "")
    # 清掉舊訊息，只等新的「開始」
    offset = 0
    try:
        ups = api(tok, "getUpdates", http_timeout=15).get("result", [])
        if ups:
            offset = ups[-1]["update_id"] + 1
    except (urllib.error.URLError, OSError, ValueError):
        pass
    print()
    print(f"  金鑰正確。現在打開 Telegram，搜尋 @{name}")
    print(f"  （或用瀏覽器開 https://t.me/{name} ），按下「開始」或傳任意一句話。")
    print("  等待中（最多 3 分鐘）...")
    end = time.time() + 180
    chat = ""
    while time.time() < end and not chat:
        try:
            ups = api(tok, "getUpdates", http_timeout=35, offset=offset, timeout=25).get("result", [])
        except (urllib.error.URLError, OSError, ValueError):
            time.sleep(3)
            continue
        for u in ups:
            offset = u["update_id"] + 1
            msg = u.get("message") or u.get("edited_message") or {}
            if msg.get("chat", {}).get("type") == "private":
                chat = str(msg["chat"]["id"])
        if not chat:
            time.sleep(2)
    if not chat:
        save(tok, "")
        print("  3 分鐘內沒收到訊息。之後輸入 pumpfade telegram 再試一次。")
        return
    save(tok, chat)
    try:
        api(tok, "sendMessage", http_timeout=15, chat_id=chat,
            text="拉盤放空提示：Telegram 設定完成，之後的訊號和每日總表會傳到這裡。")
    except (urllib.error.URLError, OSError, ValueError):
        pass
    print("  完成！Telegram 應該收到一則「設定完成」的訊息。")


if __name__ == "__main__":
    main()
