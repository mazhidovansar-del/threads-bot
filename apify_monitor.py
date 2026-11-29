from datetime import datetime, timezone
import html
import json
import os
import requests
from apify_client import ApifyClient
from openai import OpenAI

# --- НАСТРОЙКИ ИЗ GITHUB SECRETS ---
APIFY_TOKEN = os.environ["apify_api_MPy8ZeUMSzJsgPY7HKGpeNkpfSY3U70ltEa7"].strip()
TG_BOT_TOKEN = os.environ["9152605044:AAGJUDtdJsZBkRTH1G2R7duB4A9Nt_BhJh4"].strip().removeprefix("bot")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "5251881599").strip()
OPENAI_API_KEY = os.environ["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"].strip()

ACTOR_ID = "futurizerush/meta-threads-scraper"

KEYWORDS = [
    "нужен сайт",
    "сделать сайт",
    "сделайте сайт",
    "кто делает сайты",
    "ищу разработчика",
    "лендинг",
    "сайт жасау",
]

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

MAX_POSTS_PER_RUN = 5   # свежие посты всегда в топе выдачи
MAX_POST_AGE_HOURS = 3  # запас 3 часа на случай задержки очереди GitHub Actions

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SEEN_FILE = os.path.join(BASE_DIR, "seen_posts.json")

apify = ApifyClient(APIFY_TOKEN)
openai_client = OpenAI(api_key=OPENAI_API_KEY)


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


def is_competitor_bio(bio: str) -> bool:
    bio_lower = bio.lower()
    return any(word in bio_lower for word in COMPETITOR_BIO_WORDS)


def analyze_and_draft_lead(
    post_text: str,
    author_info: str = "",
    is_reply: bool = False,
    parent_text: str = "",
):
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
1. Автор ИЩЕТ человека или исполнителя для создания или обновления сайта, лендинга или интернет-магазина — даже если пост написан в разговорном, неформальном стиле от личного аккаунта (НЕ рекламирует свои услуги, НЕ является очевидным мемом/троллингом, НЕ ищет сайты знакомств/скачивания и НЕ продаёт курсы).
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
                    "content": "Ты строгий фильтр коммерческих заявок на разработку сайтов. Соблюдай формат: NO либо YES | текст отклика.",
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

    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    resp = requests.post(
        url,
        json={
            "chat_id": TG_CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=15,
    )
    if resp.status_code != 200:
        print(f"[Ошибка Telegram {resp.status_code}]: {resp.text}")


def run_check() -> None:
    seen = load_seen()
    new_leads = 0
    items_count = 0

    try:
        print(f"Запускаю поиск в Apify по фразам: {KEYWORDS}")
        run = apify.actor(ACTOR_ID).call(
            run_input={
                "mode": "search",
                "keywords": KEYWORDS,
                "max_posts": MAX_POSTS_PER_RUN,
                "search_filter": "recent",
            }
        )
        dataset_id = getattr(run, "default_dataset_id", None) or (
            run.get("defaultDatasetId") if isinstance(run, dict) else None
            )
        if not dataset_id:
            print("Apify не вернул datasetId.")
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

            seen.add(post_url)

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

        print(f"Готово. Постов получено: {items_count}, новых заявок: {new_leads}")
    finally:
        save_seen(seen)


if __name__ == "__main__":
    run_check()
