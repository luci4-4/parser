"""
Парсер для prim.rbc.ru (РБК Приморье - региональное издание).
Использует поиск на www.rbc.ru с региональными ключевыми словами.
"""

from typing import List, Optional, Generator
import logging
import re
import json
import asyncio
from datetime import datetime, timedelta

from aiohttp import ClientSession
from bs4 import BeautifulSoup
from urllib.parse import urljoin, quote

from .base import BaseSiteParser

logger = logging.getLogger(__name__)


class PrimRbcParser(BaseSiteParser):
    """Парсер prim.rbc.ru через поиск"""

    domain = "https://www.rbc.ru"

    # Поисковые запросы для разнообразия контента
    SEARCH_QUERIES = [
        "новости",
        "Россия",
        "экономика",
        "бизнес",
        "политика",
        "технологии",
        "финансы",
        "компании",
        "инвестиции",
        "рынок",
        "торговля",
        "производство",
    ]

    async def get_article_urls(
        self, session: ClientSession, max_pages: int = 100
    ) -> List[str]:
        """Собрать URL статей с www.rbc.ru через поиск"""
        urls: List[str] = []
        MAX_URLS = 2000

        logger.info(
            "prim.rbc.ru: сбор ссылок (%d поисковых запросов, до %d страниц каждый)",
            len(self.SEARCH_QUERIES),
            max_pages,
        )

        query_gen = self._rotate_queries()
        processed_queries = set()

        for query in query_gen:
            if len(urls) >= MAX_URLS:
                logger.info("prim.rbc.ru: достигнут лимит %d URL", MAX_URLS)
                break

            if query in processed_queries:
                break

            processed_queries.add(query)

            logger.info("prim.rbc.ru: ищем по запросу '%s'", query)

            query_urls_count = 0
            pages_without_new = 0  # Счетчик страниц без новых URL

            for page in range(1, max_pages + 1):
                if len(urls) >= MAX_URLS:
                    break

                # Формируем URL поиска на www.rbc.ru
                search_url = f"{self.domain}/search/?query={quote(query)}&page={page}"

                logger.debug("prim.rbc.ru: загружаем стр. %d по запросу '%s'", page, query)

                await asyncio.sleep(0.15)
                html = await self._fetch_text(session, search_url)
                if not html:
                    logger.debug("prim.rbc.ru: ошибка загрузки %s", search_url)
                    break

                soup = BeautifulSoup(html, "lxml")
                page_urls = self._extract_urls_from_page(soup)

                if not page_urls:
                    logger.debug("prim.rbc.ru: запрос '%s', стр. %d - URL не найдены", query, page)
                    break

                # Фильтруем только новые URL
                new_urls = [u for u in page_urls if u not in urls and len(urls) < MAX_URLS]
                urls.extend(new_urls)
                query_urls_count += len(new_urls)

                logger.debug(
                    "prim.rbc.ru: запрос '%s', стр. %d — новых URL: %d (всего: %d)",
                    query,
                    page,
                    len(new_urls),
                    len(urls),
                )

                # Если нет новых URL - увеличиваем счетчик
                if len(new_urls) == 0:
                    pages_without_new += 1
                    # Если 5 страниц подряд без новых URL - выходим из этого запроса
                    if pages_without_new >= 5:
                        logger.debug("prim.rbc.ru: запрос '%s' - 5 страниц без новых URL, переходим дальше", query)
                        break
                else:
                    pages_without_new = 0  # Сбрасываем счетчик если были новые URL

            logger.info(
                "prim.rbc.ru: запрос '%s' — собрано %d URL, всего: %d",
                query,
                query_urls_count,
                len(urls),
            )

        logger.info("prim.rbc.ru: всего собрано %d URL", len(urls))
        return urls[:MAX_URLS]

    def _extract_urls_from_page(self, soup: BeautifulSoup) -> List[str]:
        """Извлечь URL статей со страницы поиска"""
        urls = []
        processed = set()

        # Ищем все ссылки, которые содержат /news/ или /article/ или ID
        for a in soup.find_all("a", href=True):
            href = a.get("href", "").strip()

            if not href or href in processed:
                continue
            processed.add(href)

            # Пропускаем служебные ссылки
            if href.startswith("#") or href.startswith("javascript:") or "rssexport" in href:
                continue

            # Берем только ссылки на RBC
            if "rbc.ru" not in href:
                continue

            # Пропускаем служебные страницы
            if any(bad in href for bad in ["/search", "/tag/", "/author/", ".rss", ".xml", "/v2/", "?query="]):
                continue

            full = urljoin(self.domain, href)
            full_clean = full.split("?")[0].split("#")[0]

            # Проверяем, что это статья (содержит ID формат)
            # ID RBC имеет формат: 24 символа hex (a-f0-9)
            # Также может быть /news/ДАТА/ID
            if not re.search(r"([a-f0-9]{24}|/news/\d{2}/\d{2}/\d{4}/)", full_clean):
                continue

            if full_clean not in urls and len(full_clean) > 30:
                urls.append(full_clean)

        return urls

    def _rotate_queries(self) -> Generator[str, None, None]:
        """Генератор для ротации по запросам"""
        index = 0
        while True:
            query = self.SEARCH_QUERIES[index % len(self.SEARCH_QUERIES)]
            yield query
            index += 1

    async def parse_article(
        self, session: ClientSession, url: str
    ) -> Optional[dict]:
        """Парсить статью с rbc.ru"""
        logger.debug("prim.rbc.ru: парсим %s", url)

        await asyncio.sleep(0.1)

        html = await self._fetch_text(session, url)
        if not html:
            return None

        soup = BeautifulSoup(html, "lxml")

        title = self._extract_title(soup)
        if not title:
            logger.warning("prim.rbc.ru: заголовок не найден: %s", url)
            return None

        published_at = self._extract_date(soup, url)
        description = self._extract_text(soup)

        if not description:
            logger.warning("prim.rbc.ru: текст не найден: %s", url)
            return None

        logger.info(
            "prim.rbc.ru: ✓ РАСПАРСЕНО [%s] | %d symb",
            title[:40],
            len(description),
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
        selectors = [
            "h1",
            "[property='og:title']",
            "[name='title']",
            "h1[class*='title']",
            "[class*='headline']",
        ]

        for sel in selectors:
            el = soup.select_one(sel)
            if el:
                if el.name == "meta":
                    title = el.get("content", "").strip()
                else:
                    title = el.get_text(strip=True)

                if title and len(title) > 5:
                    return title

        return None

    def _extract_date(self, soup: BeautifulSoup, url: str) -> Optional[str]:
        """Поиск даты публикации"""
        # Сначала пробуем извлечь из URL (формат: /news/15/12/2025/)
        match = re.search(r'/news/(\d{2})/(\d{2})/(\d{4})/', url)
        if match:
            day, month, year = match.groups()
            return f"{year}-{month}-{day}T00:00:00"

        # Meta теги
        for meta_name in ["datePublished", "article:published_time"]:
            meta = soup.select_one(f'[property="{meta_name}"], [name="{meta_name}"]')
            if meta and meta.get("content"):
                parsed = self._parse_iso_date(meta["content"])
                if parsed:
                    return parsed

        # Time элементы
        time_el = soup.select_one("time[datetime]")
        if time_el:
            date_str = time_el.get("datetime")
            if date_str:
                parsed = self._parse_iso_date(date_str)
                if parsed:
                    return parsed

        # Русские даты
        month_names = {
            'января': '01',
            'февраля': '02',
            'марта': '03',
            'апреля': '04',
            'мая': '05',
            'июня': '06',
            'июля': '07',
            'августа': '08',
            'сентября': '09',
            'октября': '10',
            'ноября': '11',
            'декабря': '12',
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

        # Ищем основной контент
        body = None
        selectors = [
            'article',
            'div[itemprop="articleBody"]',
            'div[class*="article-body"]',
            'div[class*="article-content"]',
            'div[class*="article__body"]',
            'main',
            'div[class*="content"]',
        ]

        for sel in selectors:
            body = soup.select_one(sel)
            if body:
                break

        if not body:
            body = soup.body if soup.body else soup

        # Извлекаем параграфы
        if body:
            all_paragraphs = body.select("p")

            for p in all_paragraphs:
                t = p.get_text(strip=True)

                if len(t) < 30 or len(t) > 3000:
                    continue

                if any(skip in t[:100] for skip in ["©", "РБК", "По материалам", "Комментарии"]):
                    continue

                paragraphs.append(t)

        # Резервный поиск в div-ах
        if len(paragraphs) < 3 and body:
            logger.debug("prim.rbc.ru: мало параграфов, ищем в div-ах")
            text_divs = body.find_all("div", class_=re.compile(r"text|content", re.I))

            for div in text_divs[:20]:
                t = div.get_text(strip=True)
                if 50 < len(t) < 3000 and t not in paragraphs:
                    paragraphs.append(t)

        if not paragraphs:
            logger.warning("prim.rbc.ru: параграфы НЕ НАЙДЕНЫ")
            return None

        raw_text = "\n".join(paragraphs)
        description = self._clean_text(raw_text)

        if not description or len(description) < 200:
            logger.warning(
                "prim.rbc.ru: текст слишком короткий (%d symb)",
                len(description) if description else 0,
            )
            return None

        return description
