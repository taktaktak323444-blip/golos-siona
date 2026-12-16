"""
Телеграм для «Голоса Сиона».

1) Новостной бот (TELEGRAM_NEWS_TOKEN) публикует новые заметки в канал TELEGRAM_CHANNEL.
2) Бот правил (TELEGRAM_RULES_TOKEN) пишет комментарий с правилами (bot/rules.txt)
   под каждым постом канала. Для этого у канала должны быть включены комментарии
   (привязана группа обсуждений), а бот правил должен быть админом этой группы.
"""
import html
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parent / "rules.txt"


def api(token, method, **params):
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(
        {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in params.items()}
    ).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as r:
        res = json.load(r)
    if not res.get("ok"):
        raise RuntimeError(res)
    return res["result"]


def post_news(notes):
    token = os.environ.get("TELEGRAM_NEWS_TOKEN")
    channel = os.environ.get("TELEGRAM_CHANNEL")
    if not token or not channel or not notes:
        return
    for n in reversed(notes):  # от старых к новым, чтобы в канале был правильный порядок
        ru = n["ru"]
        text = (f"<b>{html.escape(ru['title'])}</b>\n\n"
                f"{html.escape(ru['body'])}\n\n"
                f"🔗 <a href=\"{html.escape(n['url'], quote=True)}\">Источник: {html.escape(n['source'])}</a>\n\n"
                f"#ГолосСиона")
        try:
            api(token, "sendMessage", chat_id=channel, text=text,
                parse_mode="HTML", disable_web_page_preview="true")
            print(f"[tg] {ru['title']}")
        except Exception as ex:  # noqa: BLE001
            print(f"[tg fail] {ex}", file=sys.stderr)


def post_rules():
    token = os.environ.get("TELEGRAM_RULES_TOKEN")
    if not token:
        return
    try:
        lines = RULES_FILE.read_text(encoding="utf-8").splitlines()
        rules = "\n".join(l for l in lines if not l.startswith("#")).strip()
    except FileNotFoundError:
        return
    if not rules:
        return
    try:
        updates = api(token, "getUpdates", timeout=0, allowed_updates=["message"])
    except Exception as ex:  # noqa: BLE001
        print(f"[rules fail] {ex}", file=sys.stderr)
        return
    for u in updates:
        m = u.get("message") or {}
        # пост канала, автоматически пересланный в группу обсуждений = ветка комментариев
        if m.get("is_automatic_forward"):
            try:
                api(token, "sendMessage", chat_id=m["chat"]["id"], text=rules,
                    reply_to_message_id=m["message_id"], disable_web_page_preview="true")
                print(f"[rules] под постом {m['message_id']}")
            except Exception as ex:  # noqa: BLE001
                print(f"[rules fail] {ex}", file=sys.stderr)
    if updates:  # отметить обработанные, чтобы не писать правила дважды
        api(token, "getUpdates", offset=updates[-1]["update_id"] + 1, timeout=0)
