"""
Парсер для NGS.ru (региональное издание Новосибирска).
"""

from typing import List, Optional
import logging
import re

from aiohttp import ClientSession
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .base import BaseSiteParser


logger = logging.getLogger(__name__)


class Ngs24Parser(BaseSiteParser):
    """Парсер NGS.ru"""

    domain = "https://ngs.ru"

    SECTIONS = [
        "/text/",
        "/text/gorod/",
        "/text/criminal/",
        "/text/transport/",
        "/text/realty/",
        "/text/health/",
        "/text/business/",
        "/text/world/",
        "/text/style/",
        "/text/incident/",
    ]

    async def get_article_urls(
        self, session: ClientSession, max_pages: int = 30
    ) -> List[str]:
        """
        Собрать URL статей с NGS.ru.
        """
        urls: List[str] = []
        MAX_URLS = 4000  # общий лимит для этого парсера

        for section in self.SECTIONS:
            if len(urls) >= MAX_URLS:
                logger.info(
                    "NGS.ru: достигнут глобальный лимит %d URL, остальные разделы пропускаем",
                    MAX_URLS,
                )
                break

            logger.info("NGS.ru: раздел %s", section)
            section_count = 0

            for page in range(1, max_pages + 1):
                if len(urls) >= MAX_URLS:
                    logger.info(
                        "NGS.ru: достигнут лимит %d URL, выходим из раздела %s",
                        MAX_URLS,
                        section,
                    )
                    break

                if page == 1:
                    page_url = f"{self.domain}{section}"
                else:
                    if section.endswith("/"):
                        page_url = f"{self.domain}{section}page-{page}/"
                    else:
                        page_url = f"{self.domain}{section}/page-{page}/"

                logger.info("NGS.ru: загружаем страницу %s", page_url)
                html = await self._fetch_text(session, page_url)
                if not html:
                    logger.info("NGS.ru: страница %s не загрузилась", page_url)
                    continue

                soup = BeautifulSoup(html, "lxml")

                candidates = soup.select("a[href*='/text/']")
                found_any = False

                for a in candidates:
                    if len(urls) >= MAX_URLS:
                        break

                    href = (a.get("href") or "").strip()
                    if not href or href.startswith("#") or href.startswith("javascript"):
                        continue

                    if href.startswith("/"):
                        full = urljoin(self.domain, href)
                    elif href.startswith("https://ngs.ru"):
                        full = href
                    else:
                        continue

                    if "/text/" not in full:
                        continue
                    if full.endswith("/comments/"):
                        continue

                    if full not in urls:
                        urls.append(full)
                        section_count += 1
                        found_any = True

                logger.info(
                    "NGS.ru: страница %s — новых URL в разделе: %d, всего URL: %d",
                    page_url,
                    section_count,
                    len(urls),
                )

                if not found_any:
                    logger.info(
                        "NGS.ru: в разделе %s страница %d без новых ссылок, выходим",
                        section,
                        page,
                    )
                    break

            logger.info("NGS.ru: в разделе %s собрано %d URL", section, section_count)

        logger.info("NGS.ru: всего собрано %d URL", len(urls))
        return urls

    async def parse_article(
        self, session: ClientSession, url: str
    ) -> Optional[dict]:
        """Парсить статью с NGS.ru"""
        logger.debug("NGS.ru: парсим %s", url)
        html = await self._fetch_text(session, url)
        if not html:
            logger.debug("NGS.ru: не удалось загрузить HTML для %s", url)
            return None

        soup = BeautifulSoup(html, "lxml")

        # ===== ЗАГОЛОВОК =====
        title_el = (
            soup.select_one("h1")
            or soup.select_one("[class*='title']")
            or soup.select_one("header h1")
        )
        if not title_el:
            logger.debug("NGS.ru: не найден заголовок для %s", url)
            return None
        title = title_el.get_text(strip=True)
        if len(title) < 5:
            logger.debug("NGS.ru: слишком короткий заголовок для %s", url)
            return None

        # ===== ДАТА =====
        published_at = None
        time_el = soup.select_one("time[datetime]") or soup.select_one(
            "[class*='date']"
        )
        if time_el:
            date_str = time_el.get("datetime") or time_el.get_text(strip=True)
            if date_str:
                published_at = self._parse_iso_date(date_str)

        # ===== КОММЕНТАРИИ И РЕЙТИНГ (СМАЙЛИКИ) =====
        comments_count = self._extract_comments_count(soup)
        rating = self._extract_emoji_rating(soup)

        # ===== ТЕКСТ СТАТЬИ =====
        description = self._extract_text(soup)
        if not description:
            logger.debug("NGS.ru: текст статьи не прошёл валидацию для %s", url)
            return None

        logger.info("NGS.ru: статья распарсена: %s", title[:80])

        return {
            "title": title,
            "description": description,
            "url": url,
            "published_at": published_at,
            "comments_count": comments_count,
            "rating": rating,
        }

    # ================= ВСПОМОГАТЕЛЬНЫЕ МЕТОДЫ =================

    def _extract_comments_count(self, soup: BeautifulSoup) -> Optional[int]:
        """
        Попробовать вытащить количество комментариев.

        На NGS число комментариев часто рядом со словом "комментариев"
        или в ссылке /comments/.
        """
        txt = soup.get_text(" ", strip=True)
        m = re.search(r"(\d+)\s+комментари", txt, re.IGNORECASE)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass

        link = soup.select_one("a[href$='/comments/']")
        if link:
            m = re.search(r"\d+", link.get_text())
            if m:
                try:
                    return int(m.group(0))
                except ValueError:
                    pass

        return None

    def _extract_emoji_rating(self, soup: BeautifulSoup) -> Optional[int]:
        """
        Считать рейтинг по смайликам.

        Идея: найти блоки с эмодзи и числом рядом (например, <span>👍 123</span>)
        и просуммировать/выбрать максимум как "rating".
        Если ничего не нашли — вернуть None.
        """
        rating = None

        # типичные места: блоки с классами reaction/emoji/like
        candidates = soup.select(
            "[class*='emoji'], [class*='reaction'], [class*='reactions'], "
            "[class*='rating'], [class*='likes']"
        )

        for el in candidates:
            text = el.get_text(" ", strip=True)
            # ищем числа в таких блоках
            for m in re.finditer(r"\d{1,4}", text):
                try:
                    num = int(m.group(0))
                except ValueError:
                    continue
                if rating is None or num > rating:
                    rating = num

        return rating

    def _extract_text(self, soup: BeautifulSoup) -> Optional[str]:
        """
        Извлечь и очистить текст статьи с мягкой валидацией.
        """
        body = (
            soup.select_one('[class*="article"]')
            or soup.select_one('[class*="content"]')
            or soup.select_one("article")
            or soup.select_one("main")
        )

        if not body:
            body = soup

        paragraphs: List[str] = []
        for p in body.select("p"):
            t = p.get_text(strip=True)
            if len(t) < 40:
                continue
            if t.startswith("©"):
                continue
            paragraphs.append(t)

        if not paragraphs:
            return None

        raw_text = "\n".join(paragraphs)
        description = self._clean_text(raw_text)
        return description
