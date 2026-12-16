"""
Бот «Голос Сиона».
Читает RSS-ленты израильских телеканалов и изданий, для каждой новой новости
просит ИИ написать короткую заметку своими словами на RU / EN / HE
и добавляет её в news.json, который читает сайт.

ИИ на выбор:
  GEMINI_API_KEY=...     — бесплатный Gemini от Google (aistudio.google.com)
  ANTHROPIC_API_KEY=...  — Claude (платно, console.anthropic.com)
Запуск:  python bot/bot.py
"""
import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import feedparser

sys.path.insert(0, str(Path(__file__).resolve().parent))
import telegram_bot  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NEWS_FILE = ROOT / "news.json"
FEEDS_FILE = Path(__file__).resolve().parent / "feeds.json"

GEMINI_MODEL = os.environ.get("GS_GEMINI_MODEL") or "gemini-flash-latest"
CLAUDE_MODEL = os.environ.get("GS_CLAUDE_MODEL") or "claude-sonnet-5-5"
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


def ask_gemini(prompt):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 4000},
    }
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json",
        "x-goog-api-key": os.environ["GEMINI_API_KEY"],
    })
    with urllib.request.urlopen(req, timeout=90) as r:
        data = json.load(r)
    return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])


def ask_claude(prompt):
    from anthropic import Anthropic
    msg = Anthropic().messages.create(
        model=CLAUDE_MODEL, max_tokens=1500, system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(b.text for b in msg.content if b.type == "text")


def write_note(item):
    prompt = (f"Источник: {item['source']}\n"
              f"Заголовок: {item['raw_title']}\n"
              f"Описание: {item['raw_summary'] or '(нет)'}")
    text = ask_gemini(prompt) if os.environ.get("GEMINI_API_KEY") else ask_claude(prompt)
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    data = json.loads(text)
    for lang in ("ru", "en", "he"):
        if not data.get(lang, {}).get("title") or not data[lang].get("body"):
            raise ValueError(f"нет текста на языке {lang}")
    return data


def main():
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")):
        sys.exit("Нужен GEMINI_API_KEY (бесплатно) или ANTHROPIC_API_KEY")
    feeds = load_json(FEEDS_FILE, [])
    news = load_json(NEWS_FILE, [])
    known = {n["id"] for n in news}

    added = 0
    fresh_notes = []
    for n, item in enumerate(collect(feeds, known)[:MAX_PER_RUN]):
        if n:
            time.sleep(15)  # бесплатный Gemini даёт всего несколько запросов в минуту
        try:
            note = write_note(item)
        except Exception as ex:  # noqa: BLE001
            print(f"[fail] {item['url']}: {ex}", file=sys.stderr)
            continue
        entry = {
            "id": item["id"], "source": item["source"], "url": item["url"],
            "published": item["published"], **note,
        }
        news.append(entry)
        fresh_notes.append(entry)
        added += 1
        print(f"[ok] {item['source']}: {note['ru']['title']}")

    news.sort(key=lambda n: n["published"], reverse=True)
    NEWS_FILE.write_text(json.dumps(news[:KEEP], ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Добавлено: {added}")

    telegram_bot.post_news(fresh_notes)
    if fresh_notes:
        time.sleep(5)  # дать Телеграму переслать посты в группу обсуждений
    telegram_bot.post_rules()


if __name__ == "__main__":
    main()
