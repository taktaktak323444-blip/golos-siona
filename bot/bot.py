"""
Бот «Голос Сиона».
Читает RSS-ленты израильских телеканалов и изданий, для каждой новой новости
просит Claude написать короткую заметку своими словами на RU / EN / HE
и добавляет её в news.json, который читает сайт.

Запуск:  ANTHROPIC_API_KEY=... python bot/bot.py
"""
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import feedparser
from anthropic import Anthropic

ROOT = Path(__file__).resolve().parent.parent
NEWS_FILE = ROOT / "news.json"
FEEDS_FILE = Path(__file__).resolve().parent / "feeds.json"

MODEL = os.environ.get("GS_MODEL", "claude-sonnet-5-5")
MAX_PER_RUN = int(os.environ.get("GS_MAX_PER_RUN", "5"))   # сколько новых заметок за один запуск
KEEP = int(os.environ.get("GS_KEEP", "200"))               # сколько заметок хранить на сайте

SYSTEM = """Ты — автор произраильского новостного сайта «Голос Сиона» (Voice of Zion / קול ציון).
Стиль: эмоциональная публицистика. Живо, с позицией в поддержку Израиля, короткими сильными фразами.

Жёсткие правила:
1. Используй ТОЛЬКО факты из присланного заголовка и описания. Не выдумывай цифры, имена, цитаты, места и подробности.
2. Пиши своими словами. Не копируй предложения из источника.
3. Эмоции и позиция — да; ненависть — нет. Никаких оскорблений народов, религий и этнических групп, никаких призывов к насилию.
4. Если фактов мало — заметка просто короче. Не додумывай.
5. Заголовок до 90 символов. Текст: 2–3 коротких абзаца, всего 60–120 слов на каждом языке. Абзацы разделяй \\n.

Верни ТОЛЬКО JSON без пояснений:
{"ru":{"title":"...","body":"..."},"en":{"title":"...","body":"..."},"he":{"title":"...","body":"..."}}"""


def clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def entry_time(e) -> datetime:
    t = e.get("published_parsed") or e.get("updated_parsed")
    if t:
        return datetime.fromtimestamp(time.mktime(t), tz=timezone.utc)
    return datetime.now(timezone.utc)


def collect(feeds, known_ids):
    fresh = []
    for f in feeds:
        try:
            parsed = feedparser.parse(f["url"])
        except Exception as ex:  # noqa: BLE001
            print(f"[skip] {f['name']}: {ex}", file=sys.stderr)
            continue
        if not parsed.entries:
            print(f"[empty] {f['name']} — проверь адрес ленты", file=sys.stderr)
        for e in parsed.entries[:10]:
            link = e.get("link")
            uid = e.get("id") or link
            if not link or not uid or uid in known_ids:
                continue
            fresh.append({
                "id": uid,
                "source": f["name"],
                "url": link,
                "published": entry_time(e).isoformat(),
                "raw_title": clean(e.get("title", "")),
                "raw_summary": clean(e.get("summary", ""))[:1500],
            })
    fresh.sort(key=lambda x: x["published"], reverse=True)
    return fresh


def write_note(client, item):
    prompt = (f"Источник: {item['source']}\n"
              f"Заголовок: {item['raw_title']}\n"
              f"Описание: {item['raw_summary'] or '(нет)'}")
    msg = client.messages.create(
        model=MODEL,
        max_tokens=1500,
        system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    data = json.loads(text)
    for lang in ("ru", "en", "he"):
        if not data.get(lang, {}).get("title") or not data[lang].get("body"):
            raise ValueError(f"нет текста на языке {lang}")
    return data


def main():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit("Нужен ANTHROPIC_API_KEY")
    client = Anthropic()
    feeds = load_json(FEEDS_FILE, [])
    news = load_json(NEWS_FILE, [])
    known = {n["id"] for n in news}

    added = 0
    for item in collect(feeds, known)[:MAX_PER_RUN]:
        try:
            note = write_note(client, item)
        except Exception as ex:  # noqa: BLE001
            print(f"[fail] {item['url']}: {ex}", file=sys.stderr)
            continue
        news.append({
            "id": item["id"], "source": item["source"], "url": item["url"],
            "published": item["published"], **note,
        })
        added += 1
        print(f"[ok] {item['source']}: {note['ru']['title']}")

    news.sort(key=lambda n: n["published"], reverse=True)
    NEWS_FILE.write_text(json.dumps(news[:KEEP], ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Добавлено: {added}")


if __name__ == "__main__":
    main()
