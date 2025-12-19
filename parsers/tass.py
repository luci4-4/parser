"""
Парсер для TASS.ru (государственное информационное агентство).
Парсит архивные страницы с фильтрацией по дате.
"""

from typing import List, Optional
import logging
import re
from datetime import datetime, timedelta

from aiohttp import ClientSession
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .base import BaseSiteParser


logger = logging.getLogger(__name__)


class TassParser(BaseSiteParser):
    """Парсер TASS.ru через архивные страницы"""

    domain = "https://tass.ru"

    # Категории с архивами
    CATEGORIES = [
        ("news", "Новости"),
        ("politics", "Политика"),
        ("economics", "Экономика"),
        ("society", "Общество"),
        ("world", "Мир"),
    ]

    async def get_article_urls(
        self, session: ClientSession, max_pages: int = 30
    ) -> List[str]:
        """Собрать URL статей с TASS.ru из архивов"""
        urls: List[str] = []
        MAX_URLS = 4000
        URLS_PER_CATEGORY = 20

        logger.info(
            "TASS.ru: сбор ссылок из архивов (%d категорий, по %d статей каждая)",
            len(self.CATEGORIES),
            URLS_PER_CATEGORY,
        )

        category_gen = self._rotate_categories()
        processed_categories = set()

        for category_name, category_display in category_gen:
            if len(urls) >= MAX_URLS:
                logger.info("TASS.ru: достигнут лимит %d URL", MAX_URLS)
                break

            if category_name in processed_categories:
                break

            processed_categories.add(category_name)
            category_urls_count = 0

            logger.info("TASS.ru: парсим категорию '%s'", category_display)

            # Парсим разные даты для архива
            for day_offset in range(0, max_pages):
                if len(urls) >= MAX_URLS or category_urls_count >= URLS_PER_CATEGORY:
                    break

                # Дата для архива (от текущей даты в прошлое)
                date = datetime.now() - timedelta(days=day_offset)
                date_str = date.strftime("%d.%m.%Y")

                page_url = f"{self.domain}/{category_name}/?date={date_str}"
                logger.debug("TASS.ru: загружаем %s", page_url)

                html = await self._fetch_text(session, page_url)
                if not html:
                    logger.debug("TASS.ru: ошибка загрузки %s", page_url)
                    continue

                soup = BeautifulSoup(html, "lxml")

                # Ищем ссылки на статьи (используем различные селекторы)
                candidates = soup.select(
                    "a.tv-feed__item__title,"
                    "a.list-item__title-link,"
                    "a[href*='/news/'],"
                    "a[href*='/article/'],"
                    "h2 a,"
                    "h3 a"
                )

                page_new = 0
                processed = set()

                for a in candidates:
                    if len(urls) >= MAX_URLS or category_urls_count >= URLS_PER_CATEGORY:
                        break

                    href = (a.get("href") or "").strip()
                    if not href or href in processed:
                        continue
                    processed.add(href)

                    if href.startswith("#") or href.startswith("javascript:"):
                        continue

                    full = urljoin(self.domain, href)

                    # Пропускаем навигацию
                    if any(bad in full for bad in [
                        "?", "#", "/tag/", "/tags/", "/search",
                        "/author/", "/api/", "/admin/"
                    ]):
                        continue

                    if not full.startswith(self.domain):
                        continue

                    path = full.replace(self.domain, "").split("?")[0]
                    
                    if path.count("/") < 2:
                        continue

                    if full not in urls:
                        urls.append(full)
                        category_urls_count += 1
                        page_new += 1

                logger.debug(
                    "TASS.ru: категория '%s', дата %s — новых URL: %d",
                    category_display, date_str, page_new,
                )

                if page_new == 0:
                    # Если нет новых — прыгаем на 3 дня дальше
                    day_offset += 2

            logger.info(
                "TASS.ru: категория '%s' — собрано %d URL, всего: %d",
                category_display, category_urls_count, len(urls),
            )

        logger.info("TASS.ru: всего собрано %d URL", len(urls))
        return urls

    def _rotate_categories(self):
        """Генератор для ротации по категориям"""
        index = 0
        while True:
            yield self.CATEGORIES[index % len(self.CATEGORIES)]
            index += 1

    async def parse_article(
        self, session: ClientSession, url: str
    ) -> Optional[dict]:
        """Парсить статью с TASS.ru"""
        logger.debug("TASS.ru: парсим %s", url)
        html = await self._fetch_text(session, url)
        if not html:
            return None

        soup = BeautifulSoup(html, "lxml")

        title = self._extract_title(soup)
        if not title:
            logger.warning("TASS.ru: заголовок не найден: %s", url)
            return None

        published_at = self._extract_date(soup)
        description = self._extract_text(soup)
        
        if not description:
            logger.warning("TASS.ru: текст не найден: %s", url)
            return None

        logger.info(
            "TASS.ru: ✓ РАСПАРСЕНО [%s] | %d symb",
            title[:40], len(description)
        )

        return {
            "title": title,
            "description": description,
            "url": url,
            "published_at": published_at,
            "comments_count": None,
            "rating": None,
        }

    def _extract_title(self, soup: BeautifulSoup) -> Optional[str]:
        """Поиск заголовка"""
        selectors = ["h1", "[property='og:title']", "[name='title']"]
        
        for sel in selectors:
            el = soup.select_one(sel)
            if el:
                if el.name == "meta":
                    title = el.get("content", "").strip() # type: ignore
                else:
                    title = el.get_text(strip=True)
                
                if title and len(title) > 5:
                    return title
        
        return None

    def _extract_date(self, soup: BeautifulSoup) -> Optional[str]:
        """Поиск даты публикации"""
        # Проверяем meta теги
        for meta_name in ["datePublished", "article:published_time"]:
            meta = soup.select_one(f'[property="{meta_name}"], [name="{meta_name}"]')
            if meta and meta.get("content"):
                parsed = self._parse_iso_date(meta["content"])
                if parsed:
                    return parsed

        # JSON-LD
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                import json
                data = json.loads(script.string or "{}")
                if isinstance(data, dict) and "datePublished" in data:
                    parsed = self._parse_iso_date(data["datePublished"])
                    if parsed:
                        return parsed
            except:
                continue

        # Русские даты в тексте
        month_names = {
            'января': '01', 'февраля': '02', 'марта': '03', 'апреля': '04',
            'мая': '05', 'июня': '06', 'июля': '07', 'августа': '08',
            'сентября': '09', 'октября': '10', 'ноября': '11', 'декабря': '12'
        }
        
        text = soup.get_text()
        for month_name, month_num in month_names.items():
            pattern = rf'(\d{1,2})\s+{month_name}\s+(\d{4})'
            match = re.search(pattern, text)
            if match:
                day = match.group(1).zfill(2)
                year = match.group(2)
                return f"{year}-{month_num}-{day}T00:00:00"

        return None

    def _extract_text(self, soup: BeautifulSoup) -> Optional[str]:
        """Извлечь текст статьи"""
        paragraphs: List[str] = []

        body = (
            soup.select_one('article')
            or soup.select_one('div[itemprop="articleBody"]')
            or soup.select_one('div[class*="article"]')
        )

        if body:
            for p in body.select("p"):
                t = p.get_text(strip=True)
                if 40 < len(t) < 2000:
                    paragraphs.append(t)

        if len(paragraphs) < 3:
            for p in soup.find_all("p"):
                t = p.get_text(strip=True)
                if 40 < len(t) < 2000 and t not in paragraphs:
                    paragraphs.append(t)

        if not paragraphs:
            return None

        raw_text = "\n".join(paragraphs)
        description = self._clean_text(raw_text)
        
        if not description or len(description) < 300:
            return None

        return description
