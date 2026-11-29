from datetime import datetime, timezone
import html
import json
import os
import threading
import time
import requests
from apify_client import ApifyClient
from openai import OpenAI

# --- НАСТРОЙКИ ---
APIFY_TOKEN = "apify_api_MPy8ZeUMSzJsgPY7HKGpeNkpfSY3U70ltEa7".strip()
ACTOR_ID = "futurizerush/meta-threads-scraper"

TG_BOT_TOKEN = "9152605044:AAGJUDtdJsZBkRTH1G2R7duB4A9Nt_BhJh4".strip()
TG_CHAT_ID = "5251881599"
OPENAI_API_KEY = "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".strip()

KEYWORDS = [
    "нужен сайт",
    "сделать сайт",
    "кто делает сайты",
    "лендинг",
]

# Стоп-слова в шапке профиля (bio): отсекают веб-студии и исполнителей без траты токенов OpenAI
COMPETITOR_BIO_WORDS = (
    "разработка сайтов",
    "создание сайтов",
    "веб-дизайн",
    "веб дизайн",
    "web design",
    "web developer",
    "сделаю сайт",
    "делаю сайты",
    "seo-",
    "продвижение сайтов",
)

MAX_POSTS_PER_RUN = 10   # свежие посты за 2 часа всегда в первой десятке
MAX_POST_AGE_HOURS = 2   # отсекаем посты старше 2 часов
CHECK_INTERVAL_MIN = 60  # автопроверка каждые 60 мин (можно поставить 120 для экономии баланса)
NIGHT_START_HOUR = 1     # с 01:00 до 07:00 автопарсинг спит
NIGHT_END_HOUR = 7

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SEEN_FILE = os.path.join(BASE_DIR, "seen_posts.json")

if TG_BOT_TOKEN.startswith("bot"):
    TG_BOT_TOKEN = TG_BOT_TOKEN[3:]

apify = ApifyClient(APIFY_TOKEN)
openai_client = OpenAI(api_key=OPENAI_API_KEY)

check_lock = threading.Lock()
last_check_info = "ещё не запускалась"

MAIN_KEYBOARD = {
    "keyboard": [
        [{"text": "🔍 Проверить сейчас"}, {"text": "📊 Статус"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}


def load_seen() -> set:
    if os.path.exists(SEEN_FILE):
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen(seen: set) -> None:
    trimmed = list(seen)[-2000:]
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, ensure_ascii=False, indent=2)


def get_post_age_hours(created_at_str: str) -> float:
    if not created_at_str:
        return 0.0
    try:
        normalized = created_at_str.replace("Z", "+00:00")
        post_dt = datetime.fromisoformat(normalized)
        if post_dt.tzinfo is None:
            post_dt = post_dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - post_dt).total_seconds() / 3600
    except ValueError:
        return 0.0


def is_night_time() -> bool:
    hour = datetime.now().hour
    return NIGHT_START_HOUR <= hour < NIGHT_END_HOUR


def is_competitor_bio(bio: str) -> bool:
    bio_lower = bio.lower()
    return any(word in bio_lower for word in COMPETITOR_BIO_WORDS)


def analyze_and_draft_lead(
    post_text: str,
    author_info: str = "",
    is_reply: bool = False,
    parent_text: str = "",
):
    """Возвращает (True, 'черновик отклика') для целевого лида или (False, '')."""
    context_block = ""
    if is_reply and parent_text:
        context_block = f"Это комментарий под постом:\n---\n{parent_text[:400]}\n---\n"
    elif is_reply:
        context_block = "Это комментарий под чужим постом.\n"

    prompt = f"""
Проанализируй публикацию из Threads.
{context_block}Текст публикации:
---
{post_text}
---
Данные автора: {author_info}

Проверь ОБА условия:
1. Автор ИЩЕТ исполнителя/разработчика для создания или обновления сайта, лендинга или интернет-магазина (НЕ рекламирует свои услуги, НЕ ищет сайты знакомств/скачивания и НЕ продаёт курсы).
2. Пост связан с Казахстаном (города КЗ, тенге, .kz, казахский язык) ИЛИ регион не указан (но точно нет привязки к РФ/РБ/Украине вроде рублей, Москвы, Санкт-Петербурга, гривен).

Если хотя бы одно условие НЕ выполнено — ответь строго одним словом: NO
Если ОБА условия выполнены — ответь строго в формате:
YES | <короткий живой комментарий-отклик на 1-2 предложения без канцелярита и навязчивых продаж, адаптированный под задачу автора>
"""
    try:
        response = openai_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {
                    "role": "system",
                    "content": "Ты фильтр коммерческих заявок на разработку сайтов. Строго соблюдай формат ответа: NO либо YES | текст отклика.",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
            max_tokens=140,
        )
        raw = (response.choices[0].message.content or "").strip()
        if raw.upper().startswith("YES"):
            parts = raw.split("|", 1)
            draft = parts[1].strip() if len(parts) > 1 else ""
            return True, draft
        return False, ""
    except Exception as e:
        print(f"[Ошибка OpenAI]: {e}")
        return False, ""


def send_telegram(message: str, with_keyboard: bool = False) -> bool:
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TG_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if with_keyboard:
        payload["reply_markup"] = MAIN_KEYBOARD

    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code != 200:
            print(f"[Ошибка Telegram {resp.status_code}]: {resp.text}")
            return False
        return True
    except Exception as e:
        print(f"[Ошибка соединения с Telegram]: {e}")
        return False


def send_lead_to_telegram(
    post_url: str,
    author: str,
    display_name: str,
    text: str,
    age_hours: float,
    reply_draft: str = "",
) -> None:
    safe_text = html.escape(text[:800])
    author_label = f"{display_name} (@{author})" if display_name else f"@{author}"
    safe_author = html.escape(author_label) if author else "Неизвестен"
    safe_url = html.escape(post_url)
    age_minutes = max(1, int(age_hours * 60))

    draft_block = (
        f"\n\n💬 <b>Черновик отклика (нажми, чтобы скопировать):</b>\n"
        f"<code>{html.escape(reply_draft)}</code>"
        if reply_draft
        else ""
    )

    message = (
        f"🔥 <b>Свежая заявка из Threads</b> ({age_minutes} мин. назад)\n"
        f"👤 Автор: <code>{safe_author}</code>\n\n"
        f"{safe_text}"
        f"{draft_block}\n\n"
        f"🔗 Ссылка на пост:\n{safe_url}"
    )
    send_telegram(message)


def run_check(manual: bool = False) -> None:
    global last_check_info
    seen = load_seen()
    new_leads = 0
    items_count = 0

    try:
        print(f"Запускаю поиск в Apify по фразам: {KEYWORDS}")
        run_input = {
            "mode": "search",
            "keywords": KEYWORDS,
            "max_posts": MAX_POSTS_PER_RUN,
            "search_filter": "recent",
        }
        run = apify.actor(ACTOR_ID).call(run_input=run_input)
        dataset_id = run.get("defaultDatasetId")
        if not dataset_id:
            if manual:
                send_telegram("⚠️ Apify не вернул datasetId.")
            return

        for item in apify.dataset(dataset_id).iterate_items():
            items_count += 1

            post_url = item.get("post_url") or item.get("url") or ""
            post_text = item.get("text_content") or item.get("text") or ""
            username = item.get("username") or ""
            display_name = item.get("display_name") or ""
            bio = item.get("bio") or ""
            created_at = item.get("created_at") or ""
            is_reply = bool(item.get("is_reply", False))
            parent_text = item.get("replied_to_text") or ""

            if not post_url or not post_text or post_url in seen:
                continue

            # Мгновенно сохраняем ссылку, чтобы не проверять повторно при следующих запусках
            seen.add(post_url)
            save_seen(seen)

            age_hours = get_post_age_hours(created_at)
            if age_hours > MAX_POST_AGE_HOURS:
                print(f"  [~] Старше {MAX_POST_AGE_HOURS} ч ({age_hours:.1f} ч.): {post_url}")
                continue

            if is_competitor_bio(bio):
                print(f"  [~] Профиль исполнителя (bio): {post_url}")
                continue

            author_meta = f"@{username} ({display_name}) | {bio}".strip(" |")
            is_lead, draft = analyze_and_draft_lead(
                post_text, author_meta, is_reply=is_reply, parent_text=parent_text
            )

            if is_lead:
                print(f"  [+] Заявка найдена ({age_hours:.1f} ч.): {post_url}")
                send_lead_to_telegram(
                    post_url, username, display_name, post_text, age_hours, draft
                )
                new_leads += 1
            else:
                print(f"  [-] Отсеяно ИИ ({age_hours:.1f} ч.): {post_url}")

        now_str = datetime.now().strftime("%H:%M:%S")
        last_check_info = f"{now_str} (постов: {items_count}, заявок: {new_leads})"
        print(f"Цикл завершён. {last_check_info}\n")

        if manual:
            send_telegram(
                f"✅ <b>Проверка завершена.</b>\n"
                f"Просмотрено постов: {items_count}\n"
                f"Найдено новых заявок: {new_leads}"
            )
    except Exception as e:
        print(f"[Ошибка цикла проверки]: {e}")
        if manual:
            send_telegram(f"⚠️ Ошибка при проверке: <code>{html.escape(str(e)[:200])}</code>")
    finally:
        save_seen(seen)
        check_lock.release()


def trigger_check(manual: bool = False) -> None:
    if not check_lock.acquire(blocking=False):
        if manual:
            send_telegram("⏳ <b>Поиск уже идёт.</b> Дождись завершения текущего прохода (~30–40 сек).")
        return

    if manual:
        send_telegram("🔎 <b>Запускаю поиск свежих заявок в Threads...</b>")

    worker = threading.Thread(target=run_check, args=(manual,), daemon=True)
    worker.start()


def handle_command(text: str, next_auto_ts: float) -> None:
    cmd = text.strip()
    if cmd in ("/start", "/help"):
        send_telegram(
            "👋 <b>Бот мониторинга Threads готов.</b>\n"
            "Нажми <b>🔍 Проверить сейчас</b> или отправь /check для мгновенного поиска.",
            with_keyboard=True,
        )
    elif cmd in ("/check", "🔍 Проверить сейчас"):
        trigger_check(manual=True)
    elif cmd in ("/status", "📊 Статус"):
        state = "🔄 идёт проверка" if check_lock.locked() else "🟢 ожидание"
        mins_left = max(0, int((next_auto_ts - time.time()) / 60))
        seen_count = len(load_seen())
        night_note = " (ночной режим 01:00–07:00)" if is_night_time() else ""
        send_telegram(
            f"📊 <b>Статус бота</b>\n"
            f"Состояние: {state}{night_note}\n"
            f"Последняя проверка: {last_check_info}\n"
            f"Следующая автопроверка: через {mins_left} мин.\n"
            f"Постов в базе отсева: {seen_count}",
            with_keyboard=True,
        )


def main() -> None:
    send_telegram(
        "✅ <b>Мониторинг Threads запущен.</b>\n"
        "Используй кнопку <b>🔍 Проверить сейчас</b> внизу экрана для ручного запуска.",
        with_keyboard=True,
    )

    last_update_id = None
    last_auto_check = time.time()

    if not is_night_time():
        trigger_check(manual=False)
    else:
        print("Ночная пауза (01:00–07:00), стартовая автопроверка пропущена.")

    while True:
        next_auto_ts = last_auto_check + CHECK_INTERVAL_MIN * 60
        if time.time() >= next_auto_ts:
            last_auto_check = time.time()
            if not is_night_time():
                trigger_check(manual=False)
            else:
                print("Ночная пауза (01:00–07:00), автопроверка пропущена.")

        try:
            params = {"timeout": 15}
            if last_update_id is not None:
                params["offset"] = last_update_id

            resp = requests.get(
                f"https://api.telegram.org/bot{TG_BOT_TOKEN}/getUpdates",
                params=params,
                timeout=20,
            )
            data = resp.json()
            if data.get("ok"):
                for update in data.get("result", []):
                    last_update_id = update["update_id"] + 1
                    msg = update.get("message") or {}
                    chat_id = str(msg.get("chat", {}).get("id", ""))
                    text = msg.get("text", "")
                    if chat_id == TG_CHAT_ID and text:
                        handle_command(text, next_auto_ts)
        except Exception as e:
            print(f"[Ошибка опроса Telegram]: {e}")
            time.sleep(5)


if __name__ == "__main__":
    main()
