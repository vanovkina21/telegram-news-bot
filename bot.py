from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import time as dtime
from html import escape
from pathlib import Path
from typing import Iterable
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import feedparser
from dotenv import load_dotenv
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
)


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SUBSCRIBERS_FILE = DATA_DIR / "subscribers.json"
DEFAULT_QUERIES = {
    "Marketing": "marketing OR advertising OR branding",
    "Business": "business OR startups OR economy",
}


@dataclass(frozen=True)
class Config:
    token: str
    timezone: str
    send_hour: int
    send_minute: int
    max_items: int
    language: str
    country: str


def load_config() -> Config:
    load_dotenv()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")

    timezone = os.getenv("NEWS_TIMEZONE", "Europe/Moscow").strip()
    send_hour = int(os.getenv("NEWS_SEND_HOUR", "9"))
    send_minute = int(os.getenv("NEWS_SEND_MINUTE", "0"))
    max_items = int(os.getenv("NEWS_MAX_ITEMS", "6"))
    language = os.getenv("NEWS_LANGUAGE", "en").strip()
    country = os.getenv("NEWS_COUNTRY", "US").strip()

    return Config(
        token=token,
        timezone=timezone,
        send_hour=send_hour,
        send_minute=send_minute,
        max_items=max_items,
        language=language,
        country=country,
    )


class SubscriberStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("[]", encoding="utf-8")

    def _load(self) -> set[int]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, FileNotFoundError):
            return set()
        return {int(chat_id) for chat_id in data}

    def _save(self, subscribers: Iterable[int]) -> None:
        serialized = sorted(set(int(chat_id) for chat_id in subscribers))
        self.path.write_text(
            json.dumps(serialized, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def add(self, chat_id: int) -> bool:
        subscribers = self._load()
        before = len(subscribers)
        subscribers.add(chat_id)
        self._save(subscribers)
        return len(subscribers) != before

    def remove(self, chat_id: int) -> bool:
        subscribers = self._load()
        if chat_id not in subscribers:
            return False
        subscribers.remove(chat_id)
        self._save(subscribers)
        return True

    def all(self) -> list[int]:
        return sorted(self._load())


def build_google_news_url(query: str, language: str, country: str) -> str:
    normalized_language = language.lower()
    normalized_country = country.upper()
    ceid = f"{normalized_country}:{normalized_language}"
    query_with_window = f"({query}) when:1d"
    return (
        "https://news.google.com/rss/search"
        f"?q={quote_plus(query_with_window)}"
        f"&hl={normalized_language}"
        f"&gl={normalized_country}"
        f"&ceid={quote_plus(ceid)}"
    )


def fetch_news(config: Config) -> dict[str, list[dict[str, str]]]:
    results: dict[str, list[dict[str, str]]] = {}

    for category, query in DEFAULT_QUERIES.items():
        url = build_google_news_url(query, config.language, config.country)
        feed = feedparser.parse(url)
        items: list[dict[str, str]] = []
        seen_links: set[str] = set()

        for entry in feed.entries:
            link = getattr(entry, "link", "").strip()
            title = getattr(entry, "title", "").strip()
            source = getattr(getattr(entry, "source", None), "title", "").strip()

            if not title or not link or link in seen_links:
                continue

            seen_links.add(link)
            items.append({"title": title, "link": link, "source": source})

            if len(items) >= config.max_items:
                break

        results[category] = items

    return results


def format_digest(news_by_category: dict[str, list[dict[str, str]]], timezone: str) -> str:
    lines = [
        "<b>Morning marketing & business digest</b>",
        f"Timezone: <code>{escape(timezone)}</code>",
        "",
    ]

    for category, items in news_by_category.items():
        lines.append(f"<b>{escape(category)}</b>")
        if not items:
            lines.append("No fresh articles found for the last 24 hours.")
            lines.append("")
            continue

        for item in items:
            title = escape(item["title"])
            link = escape(item["link"])
            source = escape(item["source"]) if item["source"] else "Source unavailable"
            lines.append(f"• <a href=\"{link}\">{title}</a> <i>({source})</i>")
        lines.append("")

    return "\n".join(lines).strip()


async def send_digest(chat_id: int, application: Application, config: Config) -> None:
    news = fetch_news(config)
    text = format_digest(news, config.timezone)
    await application.bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    store: SubscriberStore = context.application.bot_data["store"]
    config: Config = context.application.bot_data["config"]
    added = store.add(chat_id)

    if added:
        message = (
            "You are subscribed.\n"
            f"I will send marketing and business news every day at "
            f"{config.send_hour:02d}:{config.send_minute:02d} "
            f"({config.timezone}).\n\n"
            "Use /digest to get the news right now."
        )
    else:
        message = "You are already subscribed. Use /digest if you want the latest digest now."

    await update.message.reply_text(message)


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    store: SubscriberStore = context.application.bot_data["store"]
    removed = store.remove(chat_id)

    if removed:
        await update.message.reply_text("Subscription removed. You will no longer receive the daily digest.")
        return

    await update.message.reply_text("You were not subscribed yet.")


async def digest_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = context.application.bot_data["config"]
    await update.message.reply_text("Collecting the latest marketing and business news...")
    await send_digest(update.effective_chat.id, context.application, config)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "/start - subscribe to the daily digest\n"
        "/stop - unsubscribe\n"
        "/digest - get the digest now\n"
        "/help - show help"
    )


async def daily_digest_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = context.application.bot_data["config"]
    store: SubscriberStore = context.application.bot_data["store"]

    for chat_id in store.all():
        try:
            await send_digest(chat_id, context.application, config)
        except Exception:
            logging.exception("Failed to send digest to chat_id=%s", chat_id)


async def on_startup(application: Application) -> None:
    config: Config = application.bot_data["config"]
    timezone = ZoneInfo(config.timezone)

    for job in application.job_queue.get_jobs_by_name("daily_digest"):
        job.schedule_removal()

    application.job_queue.run_daily(
        daily_digest_job,
        time=dtime(hour=config.send_hour, minute=config.send_minute, tzinfo=timezone),
        name="daily_digest",
    )

    logging.info(
        "Scheduled daily digest at %02d:%02d (%s)",
        config.send_hour,
        config.send_minute,
        config.timezone,
    )


def main() -> None:
    logging.basicConfig(
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        level=logging.INFO,
    )

    config = load_config()
    store = SubscriberStore(SUBSCRIBERS_FILE)

    application = ApplicationBuilder().token(config.token).post_init(on_startup).build()
    application.bot_data["config"] = config
    application.bot_data["store"] = store

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("stop", stop_command))
    application.add_handler(CommandHandler("digest", digest_command))
    application.add_handler(CommandHandler("help", help_command))

    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
