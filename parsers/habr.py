"""
Парсер для Habr.com (платформа для IT и технологий).
"""

from typing import List, Optional, Generator
import logging
import re
import json

from aiohttp import ClientSession
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .base import BaseSiteParser


logger = logging.getLogger(__name__)


class HabrParser(BaseSiteParser):
    """Парсер Habr.com"""

    domain = "https://habr.com"

    # Flows (потоки) на Habr - реальные категории
    CATEGORIES = [
        ("/ru/flows/develop/articles/", "Разработка"),
        ("/ru/flows/management/articles/", "Менеджмент"),
        ("/ru/flows/design/articles/", "Дизайн"),
        ("/ru/flows/admin/articles/", "Администрирование"),
        ("/ru/flows/infosec/articles/", "Информационная безопасность"),
        ("/ru/flows/marketing/articles/", "Маркетинг"),
        ("/ru/flows/gamedev/articles/", "Разработка игр"),
        ("/ru/flows/marketing-analytics/articles/", "Аналитика маркетинга"),
        ("/ru/flows/economics/articles/", "Экономика"),
        ("/ru/flows/corporate-culture/articles/", "Корпоративная культура"),
    ]

    async def get_article_urls(
        self, session: ClientSession, max_pages: int = 30
    ) -> List[str]:
        """Собрать URL статей с Habr.com с ротацией по flows"""
        urls: List[str] = []
        MAX_URLS = 4000
        URLS_PER_CATEGORY = 2000

        logger.info(
            "Habr.com: сбор ссылок с ротацией (%d flows, по %d статей каждый)",
            len(self.CATEGORIES),
            URLS_PER_CATEGORY,
        )

        category_gen = self._rotate_categories()
        processed_categories = set()

        for category_url, category_name in category_gen:
            if len(urls) >= MAX_URLS:
                logger.info("Habr.com: достигнут лимит %d URL", MAX_URLS)
                break

            if category_url in processed_categories:
                break

            processed_categories.add(category_url)
            category_urls_count = 0

            logger.info("Habr.com: парсим flow '%s'", category_name)

            for page in range(1, max_pages + 1):
                if len(urls) >= MAX_URLS or category_urls_count >= URLS_PER_CATEGORY:
                    break

                page_url = f"{self.domain}{category_url}page{page}/"
                logger.debug("Habr.com: загружаем %s", page_url)

                html = await self._fetch_text(session, page_url)
                if not html:
                    logger.debug("Habr.com: ошибка загрузки %s", page_url)
                    break

                soup = BeautifulSoup(html, "lxml")

                # Ищем ссылки на статьи
                candidates = soup.select("a[href*='/articles/']")

                page_new = 0
                found_articles = {}  # Дедупликация по ID статьи

                for a in candidates:
                    if len(urls) >= MAX_URLS or category_urls_count >= URLS_PER_CATEGORY:
                        break

                    href = (a.get("href") or "").strip()
                    if not href:
                        continue

                    if href.startswith("#") or href.startswith("javascript:"):
                        continue

                    # Нормализуем URL
                    if not href.startswith("http"):
                        href = urljoin(self.domain, href)

                    # ВАЖНО: берем ТОЛЬКО основные статьи (/ru/articles/НОМЕР/)
                    match = re.search(r'/ru/articles/(\d+)/?(?:\?|#|$)', href)
                    if not match:
                        continue

                    article_id = match.group(1)
                    
                    # Дедупликация по ID
                    if article_id not in found_articles:
                        # Формируем стандартный URL
                        standard_url = f"{self.domain}/ru/articles/{article_id}/"
                        found_articles[article_id] = standard_url

                # Добавляем найденные статьи
                for article_id, full_url in found_articles.items():
                    if len(urls) >= MAX_URLS or category_urls_count >= URLS_PER_CATEGORY:
                        break

                    if full_url not in urls:
                        urls.append(full_url)
                        category_urls_count += 1
                        page_new += 1

                logger.debug(
                    "Habr.com: flow '%s', стр. %d — новых URL: %d",
                    category_name, page, page_new,
                )

                if page_new == 0:
                    break

            logger.info(
                "Habr.com: flow '%s' — собрано %d URL, всего: %d",
                category_name, category_urls_count, len(urls),
            )

        logger.info("Habr.com: всего собрано %d URL", len(urls))
        return urls

    def _rotate_categories(self) -> Generator[tuple, None, None]:
        """Генератор для ротации по flows"""
        index = 0
        while True:
            category_url, category_name = self.CATEGORIES[index % len(self.CATEGORIES)]
            yield category_url, category_name
            index += 1

    async def parse_article(
        self, session: ClientSession, url: str
    ) -> Optional[dict]:
        """Парсить статью с Habr.com"""
        logger.debug("Habr.com: парсим %s", url)
        html = await self._fetch_text(session, url)
        if not html:
            return None

        soup = BeautifulSoup(html, "lxml")

        title = self._extract_title(soup)
        if not title:
            logger.warning("Habr.com: заголовок не найден: %s", url)
            return None

        published_at = self._extract_date(soup)
        description = self._extract_text(soup)

        if not description:
            logger.warning("Habr.com: текст не найден: %s", url)
            return None

        # Парсим лайки и комментарии
        rating = self._extract_rating(soup)
        comments_count = self._extract_comments_count(soup)

        logger.info(
            "Habr.com: ✓ РАСПАРСЕНО [%s] | %d symb | %d cmm | %d rate",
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

    def _extract_title(self, soup: BeautifulSoup) -> Optional[str]:
        """Поиск заголовка"""
        selectors = [
            "h1",
            "h1.tm-title",
            "[property='og:title']",
            "[name='title']",
        ]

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
        # Meta теги
        for meta_name in ["datePublished", "article:published_time"]:
            meta = soup.select_one(f'[property="{meta_name}"], [name="{meta_name}"]')
            if meta and meta.get("content"):
                parsed = self._parse_iso_date(meta["content"])
                if parsed:
                    return parsed

        # Time элементы
        time_el = soup.select_one("time")
        if time_el:
            datetime_str = time_el.get("datetime") or time_el.get_text(strip=True)
            if datetime_str:
                parsed = self._parse_iso_date(datetime_str)
                if parsed:
                    return parsed

        # JSON-LD
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string or "{}")
                if isinstance(data, dict) and "datePublished" in data:
                    parsed = self._parse_iso_date(data["datePublished"])
                    if parsed:
                        return parsed
            except (json.JSONDecodeError, TypeError):
                continue

        # Русские даты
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

        # Ищем основной контент
        body = (
            soup.select_one('article')
            or soup.select_one('div.tm-article-presenter')
            or soup.select_one('div[class*="article"]')
            or soup.select_one('div[class*="content"]')
        )

        if body:
            for p in body.select("p"):
                t = p.get_text(strip=True)
                if 40 < len(t) < 2000:
                    paragraphs.append(t)

        # Если мало текста, берем все параграфы
        if len(paragraphs) < 3:
            for p in soup.find_all("p"):
                t = p.get_text(strip=True)
                if 40 < len(t) < 2000 and t not in paragraphs:
                    paragraphs.append(t)

        if not paragraphs:
            logger.warning("Habr.com: параграфы НЕ НАЙДЕНЫ")
            return None

        raw_text = "\n".join(paragraphs)
        description = self._clean_text(raw_text)

        if not description or len(description) < 300:
            logger.warning("Habr.com: текст слишком короткий (%d symb)", 
                          len(description) if description else 0)
            return None

        return description

    def _extract_rating(self, soup: BeautifulSoup) -> Optional[int]:
        """Извлечь количество лайков/голосов"""
        try:
            # Селектор для лайков
            rating_el = soup.select_one(
                "span.tm-votes-lever__score-counter, "
                "[data-test-id='votes-score-counter']"
            )
            
            if rating_el:
                text = rating_el.get_text(strip=True)
                # Извлекаем число (может быть +4 или -2 или 4)
                match = re.search(r'([+-]?\d+)', text)
                if match:
                    rating = int(match.group(1))
                    logger.debug("Habr.com: найден рейтинг: %d", rating)
                    return abs(rating)  # Берем абсолютное значение
        except Exception as e:
            logger.debug("Habr.com: ошибка при парсинге рейтинга: %s", e)
        
        return None

    def _extract_comments_count(self, soup: BeautifulSoup) -> Optional[int]:
        """Извлечь количество комментариев"""
        try:
            # Селекторы для комментариев
            selectors = [
                "span[data-test-id='counter-comments'] .value",
                "[data-test-id='counter-comments'] .value",
                "a[data-test-id='counter-comments'] .value",
            ]
            
            for sel in selectors:
                comments_el = soup.select_one(sel)
                if comments_el:
                    text = comments_el.get_text(strip=True)
                    # Извлекаем число
                    match = re.search(r'(\d+)', text)
                    if match:
                        comments = int(match.group(1))
                        logger.debug("Habr.com: найдено комментариев: %d", comments)
                        return comments
            
            # Альтернативный поиск: ищем span с числом внутри ссылки на комментарии
            comments_link = soup.select_one("a[href*='/comments/']")
            if comments_link:
                # Ищем все span'ы внутри
                spans = comments_link.select("span")
                for span in spans:
                    text = span.get_text(strip=True)
                    match = re.search(r'(\d+)', text)
                    if match:
                        comments = int(match.group(1))
                        if comments > 0:  # Берем первое найденное число
                            logger.debug("Habr.com: найдено комментариев (alt): %d", comments)
                            return comments
        
        except Exception as e:
            logger.debug("Habr.com: ошибка при парсинге комментариев: %s", e)
        
        return None
