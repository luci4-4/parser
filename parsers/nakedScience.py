"""
Парсер для Naked-Science.ru (научно-популярное издание).
С задержками для стабильности.
"""

from typing import List, Optional, Generator
import logging
import re
import json
import asyncio

from aiohttp import ClientSession
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .base import BaseSiteParser

logger = logging.getLogger(__name__)


class NakedScienceParser(BaseSiteParser):
    """Парсер Naked-Science.ru"""

    domain = "https://naked-science.ru"

    # Реальные разделы статей на сайте (с ротацией)
    SECTIONS = [
        ("/article/sci", "Наука"),
        ("/article/astronomy", "Астрономия"),
        ("/article/biology", "Биология"),
        ("/article/chemistry", "Химия"),
        ("/article/physics", "Физика"),
        ("/article/medicine", "Медицина"),
        ("/article/anthropology", "Антропология"),
        ("/article/psy", "Психология"),
    ]

    async def get_article_urls(
        self, session: ClientSession, max_pages: int = 100
    ) -> List[str]:
        """Собрать URL конкретных статей с Naked-Science с ротацией"""
        urls: List[str] = []
        MAX_URLS = 2000
        URLS_PER_SECTION = 250

        logger.info(
            "Naked-Science: сбор ссылок с ротацией (%d разделов, по %d статей каждый)",
            len(self.SECTIONS),
            URLS_PER_SECTION,
        )

        section_gen = self._rotate_sections()
        processed_sections = set()

        for section_url, section_name in section_gen:
            if len(urls) >= MAX_URLS:
                logger.info("Naked-Science: достигнут лимит %d URL", MAX_URLS)
                break

            if section_url in processed_sections:
                break

            processed_sections.add(section_url)
            section_count = 0

            logger.info("Naked-Science: парсим раздел '%s'", section_name)

            pages_without_new = 0  # Счетчик страниц без новых URL

            for page in range(1, max_pages + 1):
                if len(urls) >= MAX_URLS or section_count >= URLS_PER_SECTION:
                    break

                # Пагинация: /article/biology, /article/biology/page/2, /article/biology/page/3
                if page == 1:
                    page_url = f"{self.domain}{section_url}/"
                else:
                    page_url = f"{self.domain}{section_url}/page/{page}/"

                logger.debug("Naked-Science: загружаем %s", page_url)

                # Добавляем задержку между запросами (0.3 сек)
                await asyncio.sleep(0.3)

                html = await self._fetch_text(session, page_url)
                if not html:
                    logger.debug("Naked-Science: ошибка загрузки %s", page_url)
                    break

                soup = BeautifulSoup(html, "lxml")

                # Ищем все ссылки на статьи
                candidates = soup.select("a[href*='/article/']")

                page_new = 0
                found_articles = {}  # Дедупликация по URL

                for a in candidates:
                    if len(urls) >= MAX_URLS or section_count >= URLS_PER_SECTION:
                        break

                    href = (a.get("href") or "").strip()
                    if not href:
                        continue

                    if href.startswith("#") or href.startswith("javascript:"):
                        continue

                    # Нормализуем URL
                    if href.startswith("/"):
                        full = urljoin(self.domain, href)
                    else:
                        full = href

                    # Фильтруем: только статьи, НЕ рубрики и служебное
                    if any(
                        bad in full
                        for bad in [
                            "/tag/",
                            "/tags/",
                            "/search",
                            "/editor",
                            "/podkast",
                            "/page/",
                        ]
                    ):
                        continue

                    # Проверяем структуру: /article/РАЗДЕЛ/СЛАГ
                    path = full.replace(self.domain, "").split("?")[0]
                    parts = [p for p in path.split("/") if p]

                    # parts должны быть: ["article", "раздел", "слаг"]
                    if len(parts) < 3:
                        continue
                    if parts[0] != "article":
                        continue

                    # Не брать голые рубрики
                    if len(parts[2]) < 3:
                        continue

                    if full not in found_articles:
                        found_articles[full] = True

                # Добавляем найденные статьи
                for full_url in found_articles.keys():
                    if len(urls) >= MAX_URLS or section_count >= URLS_PER_SECTION:
                        break

                    if full_url not in urls:
                        urls.append(full_url)
                        section_count += 1
                        page_new += 1

                logger.debug(
                    "Naked-Science: раздел '%s', стр. %d — новых URL: %d (всего: %d)",
                    section_name,
                    page,
                    page_new,
                    len(urls),
                )

                # Если нет новых URL - увеличиваем счетчик
                if page_new == 0:
                    pages_without_new += 1
                    # Если 3 страницы подряд без новых URL - выходим из этого раздела
                    if pages_without_new >= 3:
                        logger.debug(
                            "Naked-Science: раздел '%s' - 3 страницы без новых URL, переходим к следующему",
                            section_name
                        )
                        break
                else:
                    pages_without_new = 0  # Сбрасываем счетчик если были новые URL

            logger.info(
                "Naked-Science: раздел '%s' — собрано %d URL, всего: %d",
                section_name,
                section_count,
                len(urls),
            )

        logger.info("Naked-Science: всего собрано %d URL", len(urls))
        return urls

    def _rotate_sections(self) -> Generator[tuple, None, None]:
        """Генератор для ротации по разделам"""
        index = 0
        while True:
            section_url, section_name = self.SECTIONS[index % len(self.SECTIONS)]
            yield section_url, section_name
            index += 1

    async def parse_article(self, session: ClientSession, url: str) -> Optional[dict]:
        """Парсить статью с Naked-Science.ru"""
        logger.debug("Naked-Science: парсим %s", url)

        # Добавляем задержку перед парсингом статьи (0.2 сек)
        await asyncio.sleep(0.2)

        html = await self._fetch_text(session, url)
        if not html:
            return None

        soup = BeautifulSoup(html, "lxml")

        # Заголовок
        title = self._extract_title(soup)
        if not title:
            logger.warning("Naked-Science: заголовок не найден: %s", url)
            return None

        # Дата
        published_at = self._extract_date(soup)

        # Комментарии и рейтинг
        comments_count = self._extract_comments_count(soup)
        rating = self._extract_emoji_rating(soup)

        # Текст
        description = self._extract_text(soup)
        if not description:
            logger.warning("Naked-Science: текст не найден: %s", url)
            return None

        logger.info(
            "Naked-Science: ✓ РАСПАРСЕНО [%s] | %d symb | %d cmm | %d rate",
            title[:40],
            len(description),
            comments_count or 0,
            rating or 0,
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
            "[property='og:title']",
            "[name='title']",
        ]

        for sel in selectors:
            el = soup.select_one(sel)
            if el:
                if el.name == "meta":
                    title = el.get("content", "").strip()  # type: ignore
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
        time_el = soup.select_one("time[datetime]")
        if time_el:
            date_str = time_el.get("datetime")
            if date_str:
                parsed = self._parse_iso_date(date_str)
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

    def _extract_comments_count(self, soup: BeautifulSoup) -> Optional[int]:
        """Поиск количества комментариев"""
        try:
            # Ищем в тексте "N комментариев"
            text = soup.get_text(" ", strip=True)
            match = re.search(r"(\d+)\s*комментари", text, re.IGNORECASE)
            if match:
                return int(match.group(1))

            # Ищем в ссылке на комментарии
            link = soup.select_one("a[href*='#comments'], a[href*='comments']")
            if link:
                match = re.search(r"(\d+)", link.get_text())
                if match:
                    return int(match.group(1))
        except (ValueError, AttributeError):
            pass

        return None

    def _extract_emoji_rating(self, soup: BeautifulSoup) -> Optional[int]:
        """Поиск рейтинга по реакциям/смайликам"""
        try:
            rating: Optional[int] = None

            candidates = soup.select(
                "[class*='emoji'], [class*='reaction'], [class*='rating'], [class*='like']"
            )

            for el in candidates:
                text = el.get_text(" ", strip=True)
                for match in re.finditer(r"(\d{1,5})", text):
                    try:
                        num = int(match.group(1))
                        if rating is None or num > rating:
                            rating = num
                    except ValueError:
                        pass

            return rating
        except Exception:
            pass

        return None

    def _extract_text(self, soup: BeautifulSoup) -> Optional[str]:
        """Извлечь текст статьи"""
        paragraphs: List[str] = []

        # Ищем основной контент - Naked-Science использует разные структуры
        # Попробуем несколько селекторов в порядке приоритета
        body = None

        # 1. Основной контент внутри article
        body = soup.select_one("article .article__body")
        if not body:
            body = soup.select_one("article .article-content")
        if not body:
            body = soup.select_one("article .text")
        if not body:
            body = soup.select_one(".article-text")
        if not body:
            body = soup.select_one(".article__text")
        if not body:
            body = soup.select_one("article")
        if not body:
            body = soup.select_one("[role='main']")
        if not body:
            body = soup.select_one("main")
        if not body:
            body = soup.select_one(".content")

        # Последняя попытка - весь документ
        if not body:
            body = soup.body if soup.body else soup

        # Извлекаем параграфы
        if body:
            # Ищем параграфы напрямую в body
            all_paragraphs = body.select("p")

            for p in all_paragraphs:
                t = p.get_text(strip=True)

                # Пропускаем очень короткие параграфы
                if len(t) < 15:
                    continue

                # Пропускаем служебный текст
                if any(skip in t[:100] for skip in [
                    "©", "Naked Science", "По материалам",
                    "Комментарии", "Подписаться", "Поделиться"
                ]):
                    continue

                paragraphs.append(t)

        if not paragraphs:
            # Если параграфов не найдено, пробуем div-ы с текстом
            logger.debug("Naked-Science: параграфы не найдены, пробуем div-ы")

            # Ищем все блоки текста
            text_blocks = body.find_all(
                ["div", "p"],
                class_=re.compile(r"text|content|body|article", re.I)
            ) if body else []

            for block in text_blocks[:50]:  # Берем первые 50 блоков
                t = block.get_text(strip=True)
                if len(t) > 50:  # Только значительные блоки
                    paragraphs.append(t)

        if not paragraphs:
            logger.warning("Naked-Science: параграфы не найдены")
            return None

        # Объединяем параграфы
        raw_text = "\n".join(paragraphs)
        description = self._clean_text(raw_text)

        if not description or len(description) < 200:  # Минимум 200 символов
            logger.warning(
                "Naked-Science: текст слишком короткий (%d symb)",
                len(description) if description else 0,
            )
            return None

        return description
