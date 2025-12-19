"""
Парсер для Indicator.ru (научно-популярное издание).
ФИНАЛЬНАЯ версия с МЯГКОЙ валидацией.
"""

from typing import List, Optional
import logging
import re
import json
import asyncio

from aiohttp import ClientSession
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .base import BaseSiteParser

logger = logging.getLogger(__name__)


class IndicatorParser(BaseSiteParser):
    """Парсер Indicator.ru с поддержкой полных архивов через рубрики"""

    domain = "https://indicator.ru"

    # Рубрики с полными архивами
    RUBRICS = [
        "/label/debate-club",
        "/label/policy",
        "/humanitarian-science",
        "/biology",
        "/chemistry-and-materials",
    ]

    async def get_article_urls(
        self, session: ClientSession, max_pages: int = 100
    ) -> List[str]:
        """Собрать URL статей с Indicator.ru из рубрик"""
        urls: List[str] = []
        MAX_URLS = 2000

        logger.info("Indicator.ru: сбор ссылок из рубрик")

        for rubric in self.RUBRICS:
            if len(urls) >= MAX_URLS:
                logger.info("Indicator.ru: достигнут лимит %d URL", MAX_URLS)
                break

            logger.info("Indicator.ru: парсим рубрику %s", rubric)

            pages_without_new = 0

            for page in range(1, max_pages + 1):
                if len(urls) >= MAX_URLS:
                    break

                page_url = f"{self.domain}{rubric}?page={page}"
                logger.debug("Indicator.ru: загружаем %s", page_url)

                await asyncio.sleep(0.2)
                html = await self._fetch_text(session, page_url)
                if not html:
                    logger.debug("Indicator.ru: ошибка загрузки %s", page_url)
                    break

                soup = BeautifulSoup(html, "lxml")
                candidates = soup.select("a[href]")
                page_new = 0
                processed = set()

                for a in candidates:
                    if len(urls) >= MAX_URLS:
                        break

                    href = (a.get("href") or "").strip()
                    if not href or href in processed:
                        continue
                    processed.add(href)

                    if href.startswith("#") or href.startswith("javascript:"):
                        continue

                    full = urljoin(self.domain, href)

                    # Пропускаем служебные ссылки
                    if any(bad in full for bad in [
                        "/tag/", "/tags/", "/search", "/author/",
                        "/api/", "/admin/", "/login", "?page="
                    ]):
                        continue

                    if full == self.domain or full == self.domain + "/":
                        continue

                    # Статья должна быть в подпапке
                    path = full.replace(self.domain, "").rstrip("/")
                    if not path or path.count("/") < 1:
                        continue

                    if full not in urls:
                        urls.append(full)
                        page_new += 1

                logger.debug(
                    "Indicator.ru: рубрика %s, стр. %d — новых URL: %d, всего: %d",
                    rubric, page, page_new, len(urls),
                )

                # Если на странице нет новых ссылок
                if page_new == 0:
                    pages_without_new += 1
                    if pages_without_new >= 3:
                        logger.debug("Indicator.ru: рубрика %s — 3 пустые страницы", rubric)
                        break
                else:
                    pages_without_new = 0

        logger.info("Indicator.ru: всего собрано %d URL", len(urls))
        return urls

    async def parse_article(
        self, session: ClientSession, url: str
    ) -> Optional[dict]:
        """Парсить статью с Indicator.ru"""
        logger.debug("Indicator.ru: парсим %s", url)

        await asyncio.sleep(0.15)
        html = await self._fetch_text(session, url)
        if not html:
            return None

        soup = BeautifulSoup(html, "lxml")

        title = self._extract_title_improved(soup, url)
        if not title:
            logger.warning("Indicator.ru: заголовок не найден: %s", url)
            return None

        published_at = self._extract_date_improved(soup, url)
        comments_count = self._extract_comments_count(soup)
        rating = self._extract_emoji_rating(soup)

        description = self._extract_text(soup, url)
        if not description:
            logger.warning("Indicator.ru: текст не найден: %s", url)
            return None

        logger.info(
            "Indicator.ru: ✓ РАСПАРСЕНО [%s] | %d symb | %s cmm | %s rate",
            title[:40], len(description), comments_count or 0, rating or 0
        )

        return {
            "title": title,
            "description": description,
            "url": url,
            "published_at": published_at,
            "comments_count": comments_count,
            "rating": rating,
        }

    def _extract_title_improved(self, soup: BeautifulSoup, url: str) -> Optional[str]:
        """Поиск заголовка"""
        selectors = [
            "h1",
            "h1[class*='title']",
            "h1[class*='headline']",
            "header h1",
            "[class*='article-title']",
            "[class*='post-title']",
            'meta[property="og:title"]',
        ]

        for sel in selectors:
            el = soup.select_one(sel)
            if el:
                if el.name == "meta":
                    title = el.get("content", "").strip()
                else:
                    title = el.get_text(strip=True)

                if title and 5 < len(title) < 500:
                    return title

        return None

    def _extract_date_improved(self, soup: BeautifulSoup, url: str) -> Optional[str]:
        """Поиск даты публикации"""
        # СТРАТЕГИЯ 1: <time>
        for time_el in soup.select("time[datetime], time"):
            date_str = time_el.get("datetime") or time_el.get_text(strip=True)
            if date_str:
                parsed = self._parse_iso_date(date_str)
                if parsed:
                    return parsed

        # СТРАТЕГИЯ 2: Meta теги
        for meta_name in ["og:published_time", "article:published_time", "datePublished"]:
            meta = soup.select_one(f'meta[property="{meta_name}"], meta[name="{meta_name}"]')
            if meta and meta.get("content"):
                parsed = self._parse_iso_date(meta["content"])
                if parsed:
                    return parsed

        # СТРАТЕГИЯ 3: JSON-LD
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "{}")
                if isinstance(data, dict):
                    for date_field in ["datePublished", "date", "published"]:
                        if date_field in data:
                            parsed = self._parse_iso_date(data[date_field])
                            if parsed:
                                return parsed
            except (json.JSONDecodeError, TypeError):
                continue

        # СТРАТЕГИЯ 4: URL
        date_match = re.search(r'-(\d{2})-(\d{2})-(\d{4})', url)
        if date_match:
            day, month, year = date_match.groups()
            return f"{year}-{month}-{day}T00:00:00"

        # СТРАТЕГИЯ 5: Русские даты в тексте
        month_names = {
            'января': '01', 'февраля': '02', 'марта': '03', 'апреля': '04',
            'мая': '05', 'июня': '06', 'июля': '07', 'августа': '08',
            'сентября': '09', 'октября': '10', 'ноября': '11', 'декабря': '12'
        }

        text = soup.get_text()
        for month_name, month_num in month_names.items():
            pattern = rf'(\d{{1,2}})\s+{month_name}\s+(\d{{4}})'
            match = re.search(pattern, text)
            if match:
                day = match.group(1).zfill(2)
                year = match.group(2)
                return f"{year}-{month_num}-{day}T00:00:00"

        return None

    def _extract_comments_count(self, soup: BeautifulSoup) -> Optional[int]:
        """Поиск комментариев"""
        full_text = soup.get_text()
        patterns = [
            r'(\d{1,4})\s*комментари(?:й|ев|я)',
            r'(\d{1,4})\s*коммент',
        ]
        for pattern in patterns:
            match = re.search(pattern, full_text, re.IGNORECASE)
            if match:
                try:
                    return int(match.group(1).replace(" ", ""))
                except ValueError:
                    pass
        return None

    def _extract_emoji_rating(self, soup: BeautifulSoup) -> Optional[int]:
        """Поиск рейтинга/лайков"""
        candidates = soup.select(
            "[class*='emoji'], [class*='reaction'], [class*='like'], [class*='rating']"
        )
        max_rating = 0
        for el in candidates:
            text = el.get_text()
            numbers = re.findall(r'\d{1,5}', text)
            for num_str in numbers:
                try:
                    max_rating = max(max_rating, int(num_str))
                except ValueError:
                    pass
        return max_rating if max_rating > 0 else None

    def _extract_text(self, soup: BeautifulSoup, url: Optional[str] = None) -> Optional[str]:
        """Извлечь текст статьи с МЯГКОЙ валидацией"""
        # СТРАТЕГИЯ 1: поиск контейнера
        body = (
            soup.select_one('div[class*="article-content"]')
            or soup.select_one('div[class*="post-content"]')
            or soup.select_one('div[class*="entry-content"]')
            or soup.select_one('div[class*="article"]')
            or soup.select_one('div[class*="content"]')
            or soup.select_one('article')
            or soup.select_one('main')
        )

        paragraphs: List[str] = []

        # Если нашли контейнер
        if body:
            for p in body.select("p"):
                t = p.get_text(strip=True)
                if 20 < len(t) < 3000 and t not in paragraphs:
                    paragraphs.append(t)

        # СТРАТЕГИЯ 2: все <p> на странице
        if len(paragraphs) < 5:
            logger.debug("Indicator.ru: мало текста, ищем все <p> (%d найдено)", len(paragraphs))
            for p in soup.find_all("p"):
                t = p.get_text(strip=True)
                if 15 < len(t) < 3000 and t not in paragraphs:
                    paragraphs.append(t)

        # СТРАТЕГИЯ 3: div'ы и span'ы
        if len(paragraphs) < 3:
            logger.debug("Indicator.ru: ищем в div/span")
            for div in soup.find_all(["div", "span"], class_=True):
                t = div.get_text(strip=True)
                if 50 < len(t) < 3000 and "http" not in t and t not in paragraphs:
                    paragraphs.append(t)
                    if len(paragraphs) >= 10:
                        break

        # СТРАТЕГИЯ 4: весь текст
        if len(paragraphs) < 2:
            logger.debug("Indicator.ru: берем весь контент")
            full_text = soup.get_text(separator="\n", strip=True)
            if len(full_text) > 300:
                paragraphs = [full_text]

        if not paragraphs:
            logger.warning("Indicator.ru: параграфы не найдены (%s)", url)
            return None

        raw_text = "\n".join(paragraphs)
        description = self._clean_text(raw_text)

        # МЯГКАЯ: 150 символов вместо 300
        if not description or len(description) < 150:
            logger.warning("Indicator.ru: текст < 150 symb (%d) (%s)",
                          len(description) if description else 0, url)
            return None

        logger.debug("Indicator.ru: +%d symb", len(description))
        return description
