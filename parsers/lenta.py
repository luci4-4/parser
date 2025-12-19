"""
Парсер для Lenta.ru (российское информационное издание).
Парсит ВСЕ статьи со страницы рубрики (без пагинации).
"""

from typing import List, Optional, Generator
import logging
import re
from collections import Counter

from aiohttp import ClientSession
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .base import BaseSiteParser


logger = logging.getLogger(__name__)


class LentaParser(BaseSiteParser):
    """Парсер Lenta.ru"""

    domain = "https://lenta.ru"

    # Правильные рубрики с ротацией
    CATEGORIES = [
        ("/rubrics/russia/", "Россия"),
        ("/rubrics/world/", "Мир"),
        ("/rubrics/economics/", "Экономика"),
        ("/rubrics/forces/", "Силовики"),
        ("/rubrics/science/", "Наука"),
        ("/rubrics/culture/", "Культура"),
        ("/rubrics/sport/", "Спорт"),
        ("/rubrics/media/", "Медиа"),
        ("/rubrics/travel/", "Путешествия"),
        ("/rubrics/life/", "Жизнь"),
    ]

    async def get_article_urls(
        self, session: ClientSession, max_pages: int = 30
    ) -> List[str]:
        """Собрать ВСЕ URL статей со страниц рубрик (БЕЗ пагинации)"""
        urls: List[str] = []
        MAX_URLS = 4000
        URLS_PER_CATEGORY = 50  # Более высокий лимит т.к. нет пагинации

        logger.info(
            "Lenta.ru: сбор ВСЕХ ссылок с рубрик (%d рубрик, по %d статей каждая)",
            len(self.CATEGORIES),
            URLS_PER_CATEGORY,
        )

        category_gen = self._rotate_categories()
        processed_categories = set()

        for category_url, category_name in category_gen:
            if len(urls) >= MAX_URLS:
                logger.info("Lenta.ru: достигнут лимит %d URL", MAX_URLS)
                break

            if category_url in processed_categories:
                break

            processed_categories.add(category_url)
            category_urls_count = 0

            logger.info("Lenta.ru: парсим рубрику '%s'", category_name)

            # БЕЗ пагинации - берем все ссылки со страницы
            page_url = f"{self.domain}{category_url}"
            logger.debug("Lenta.ru: загружаем %s", page_url)

            html = await self._fetch_text(session, page_url)
            if not html:
                logger.warning("Lenta.ru: ошибка загрузки %s", page_url)
                continue

            soup = BeautifulSoup(html, "lxml")

            # Ищем ВСЕ ссылки на новости со страницы
            candidates = soup.select("a[href^='/news/']")
            logger.debug("Lenta.ru: найдено %d ссылок на странице", len(candidates))

            processed = set()

            for a in candidates:
                if len(urls) >= MAX_URLS or category_urls_count >= URLS_PER_CATEGORY:
                    break

                href = (a.get("href") or "").strip()
                if not href or href in processed:
                    continue
                processed.add(href)

                if href.startswith("#") or href.startswith("javascript:") or "/amp/" in href:
                    continue

                full = urljoin(self.domain, href)

                # Фильтруем только новости
                if not full.startswith(self.domain + "/news/"):
                    continue

                if full not in urls:
                    urls.append(full)
                    category_urls_count += 1

            logger.info(
                "Lenta.ru: рубрика '%s' — собрано %d URL, всего: %d",
                category_name, category_urls_count, len(urls),
            )

        logger.info("Lenta.ru: всего собрано %d URL", len(urls))
        return urls

    def _rotate_categories(self) -> Generator[tuple, None, None]:
        """Генератор для ротации по рубрикам"""
        index = 0
        while True:
            category_url, category_name = self.CATEGORIES[index % len(self.CATEGORIES)]
            yield category_url, category_name
            index += 1

    async def parse_article(
        self, session: ClientSession, url: str
    ) -> Optional[dict]:
        """Полный парсинг статьи"""
        logger.debug("Lenta.ru: парсим %s", url)
        html = await self._fetch_text(session, url)
        if not html:
            logger.warning("Lenta.ru: HTML не загружен: %s", url)
            return None

        soup = BeautifulSoup(html, "lxml")

        title = self._extract_title_improved(soup, url)
        if not title:
            logger.warning("Lenta.ru: заголовок не найден: %s", url)
            return None

        published_at = self._extract_date_improved(soup, url)
        comments_count = self._extract_comments_improved(soup, url)
        rating = self._extract_rating_improved(soup, url)

        description = self._extract_text(soup, url)
        if not description:
            logger.warning("Lenta.ru: текст не найден: %s", url)
            return None

        logger.info(
            "Lenta.ru: ✓ РАСПАРСЕНО [%s] | %d symb | %d cmm | %d rate",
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
            "[class*='title']",
            "[class*='headline']",
            'meta[property="og:title"]',
        ]

        for sel in selectors:
            el = soup.select_one(sel)
            if el:
                title = (
                    el.get_text(strip=True) if el.name != "meta" else el.get("content", "")
                )
                if title and len(title) > 5:
                    return title

        return None

    def _extract_date_improved(self, soup: BeautifulSoup, url: str) -> Optional[str]:
        """Поиск даты публикации"""
        # Time теги
        for time_el in soup.select("time[datetime], time"):
            date_str = time_el.get("datetime") or time_el.get_text(strip=True)
            if date_str:
                parsed = self._parse_iso_date(date_str)
                if parsed:
                    return parsed

        # Meta теги
        for meta_name in ["og:published_time", "article:published_time", "datePublished"]:
            meta = soup.select_one(f'meta[property="{meta_name}"], meta[name="{meta_name}"]')
            if meta and meta.get("content"):
                parsed = self._parse_iso_date(meta["content"])
                if parsed:
                    return parsed

        # Из URL (формат: /news/YYYY/MM/DD/)
        date_match = re.search(r"/news/(\d{4})/(\d{2})/(\d{2})/", url)
        if date_match:
            return f"{date_match.group(1)}-{date_match.group(2)}-{date_match.group(3)}T00:00:00"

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

    def _extract_comments_improved(self, soup: BeautifulSoup, url: str) -> Optional[int]:
        """Поиск комментариев"""
        full_text = soup.get_text()
        patterns = [
            r"(\d{1,5})\s*комментари(?:й|ев|я)",
            r"(\d{1,5})\s*коммент",
            r"comments[:\s]*(\d{1,5})",
        ]

        for pattern in patterns:
            match = re.search(pattern, full_text, re.IGNORECASE)
            if match:
                try:
                    return int(match.group(1).replace(" ", ""))
                except ValueError:
                    pass

        # Ищем в элементах с данными
        for el in soup.select("[data-comments], [class*='comment'], [class*='comments']"):
            text = el.get_text()
            match = re.search(r"(\d{1,5})", text)
            if match:
                try:
                    return int(match.group(1))
                except ValueError:
                    pass

        return None

    def _extract_rating_improved(self, soup: BeautifulSoup, url: str) -> Optional[int]:
        """Поиск рейтинга/просмотров/лайков"""
        max_rating = 0

        # Ищем в элементах реакций и рейтинга
        candidates = soup.select(
            "[class*='emoji'], [class*='reaction'], [class*='like'], "
            "[class*='rating'], [class*='votes']"
        )

        for el in candidates:
            text = el.get_text()
            numbers = re.findall(r"(\d{1,6})", text)
            for num_str in numbers:
                try:
                    max_rating = max(max_rating, int(num_str))
                except ValueError:
                    pass

        if max_rating > 0:
            return max_rating

        # Ищем просмотры
        views_text = soup.get_text()
        views_match = re.search(
            r"(?:просмотр|просмотра|просмотров|views?)[:\s]*(\d{1,6})",
            views_text,
            re.IGNORECASE,
        )
        if views_match:
            try:
                return int(views_match.group(1).replace(" ", ""))
            except ValueError:
                pass

        return None

    def _extract_text(self, soup: BeautifulSoup, url: Optional[str] = None) -> Optional[str]:
        """Умный парсинг текста без дублей"""
        logger.debug("Lenta.ru: парсинг текста (%s)", url)

        # Приоритетные контейнеры
        priority_containers = [
            '[class*="article"]',
            '[class*="content"]',
            '[class*="text"]',
            '[class*="body"]',
            'article',
            'main',
        ]

        all_texts = []
        for selector in priority_containers:
            for elem in soup.select(selector):
                texts = self._extract_text_from_elem(elem)
                all_texts.extend(texts)

        # Дополняем если мало
        if len(all_texts) < 5:
            for p in soup.find_all("p"):
                text = p.get_text(strip=True)
                if 40 < len(text) < 2000:
                    all_texts.append(text)

        # Дедупликация
        unique_texts = self._deduplicate_texts(all_texts)

        # Оценка качества
        scored_texts = [
            (text, self._score_text_quality(text))
            for text in unique_texts
            if 50 < len(text) < 2000
        ]
        scored_texts.sort(key=lambda x: x[1], reverse=True)

        best_texts = [text for text, score in scored_texts[:15]]

        if not best_texts:
            logger.warning("Lenta.ru: текст НЕ НАЙДЕН (%s)", url)
            return None

        raw_text = "\n\n".join(best_texts)
        description = self._clean_text(raw_text)

        if not description or len(description) < 300:
            logger.warning("Lenta.ru: текст слишком короткий (%d symb) (%s)", 
                          len(description) if description else 0, url)
            return None

        logger.info(
            "Lenta.ru: ✓ ТЕКСТ: %d symb из %d фрагментов",
            len(description), len(best_texts),
        )
        return description

    def _deduplicate_texts(self, texts: List[str]) -> List[str]:
        """Дедупликация текстов"""
        unique = []
        seen_hashes = Counter()

        for text in texts:
            text_norm = re.sub(r"\s+", " ", text.strip())
            text_hash = hash(text_norm[:100])

            if seen_hashes[text_hash] < 2:
                unique.append(text)
                seen_hashes[text_hash] += 1

        return unique

    def _extract_text_from_elem(self, elem: BeautifulSoup) -> List[str]:
        """Извлечение текста из элемента"""
        texts = []
        for child in elem.find_all(text=True, recursive=False):
            text = child.strip()
            if len(text) > 20:
                texts.append(text)
        return texts

    def _score_text_quality(self, text: str) -> float:
        """Оценка качества текста"""
        score = 0.0

        # Длина
        length = len(text)
        if 100 <= length <= 800:
            score += 0.3
        elif length > 60:
            score += 0.2

        # Плотность слов
        words = len(text.split())
        chars = len(text)
        density = words / chars if chars > 0 else 0
        if density > 0.15:
            score += 0.25
        elif density > 0.12:
            score += 0.15

        # Новостные слова
        news_words = ["что", "как", "который", "сказал", "стал", "во", "на", "по"]
        news_count = sum(1 for word in news_words if word in text.lower())
        score += news_count * 0.08

        # Фильтруем мусор
        trash = ["подписка", "реклама", "%", "$"]
        if any(t in text.lower() for t in trash):
            score -= 0.3

        return max(0.0, min(1.0, score))
