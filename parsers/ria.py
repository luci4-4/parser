"""
Парсер для RIA.ru (федеральный новостной сайт).
"""

from typing import List, Optional, Tuple
import logging
import re

from aiohttp import ClientSession
from bs4 import BeautifulSoup
from urllib.parse import urljoin

from .base import BaseSiteParser


logger = logging.getLogger(__name__)


class RiaParser(BaseSiteParser):
    """Парсер RIA.ru с расширенным сбором ссылок и мягкой валидацией."""

    domain = "https://ria.ru"

    # Расширенный набор разделов, чтобы собрать больше статей
    SECTIONS = [
        "/world/",
        "/russia/",
        "/politics/",
        "/business/",
        "/sport/",
        "/society/",
        "/incidents/",
        "/culture/",
        "/religion/",
        "/science/",
        "/economy/",
        "/auto/",
        "/realty/",
    ]

    async def get_article_urls(
        self, session: ClientSession, max_pages: int = 30
    ) -> List[str]:
        """
        Собрать URL статей с разных разделов RIA.ru.

        Возвращает список строк-URL, как ожидает общий пайплайн.
        """
        urls: List[str] = []
        MAX_URLS = 3000  # общий лимит для этого сайта

        for section in self.SECTIONS:
            if len(urls) >= MAX_URLS:
                logger.info(
                    "RIA.ru: достигнут глобальный лимит %d URL, остальные разделы пропускаем",
                    MAX_URLS,
                )
                break

            logger.info("RIA.ru: раздел %s", section)
            section_count = 0

            for page in range(1, max_pages + 1):
                if len(urls) >= MAX_URLS:
                    logger.info(
                        "RIA.ru: достигнут лимит %d URL, выходим из раздела %s",
                        MAX_URLS,
                        section,
                    )
                    break

                # RIA использует несколько вариантов пагинации
                page_variants = [
                    f"{self.domain}{section}?page={page}",
                    f"{self.domain}{section}page/{page}/",
                ]
                if page == 1:
                    page_variants.append(f"{self.domain}{section}")

                found_any_on_page = False

                for page_url in page_variants:
                    logger.info("RIA.ru: загружаем страницу %s", page_url)
                    html = await self._fetch_text(session, page_url)
                    if not html:
                        logger.info("RIA.ru: страница %s не загрузилась", page_url)
                        continue

                    soup = BeautifulSoup(html, "lxml")

                    # Типичные контейнеры ссылок на новости
                    candidates = (
                        soup.select("a[href*='/20']") +
                        soup.select("a[href*='/article/']") +
                        soup.select(".list-item__content a, .cell-list__item a") +
                        soup.select("h2 a, h3 a")
                    )

                    for a in candidates:
                        if len(urls) >= MAX_URLS:
                            break

                        href = (a.get("href") or "").strip()
                        if not href or href.startswith("#") or href.startswith("javascript"):
                            continue

                        if href.startswith("/"):
                            full_url = urljoin(self.domain, href)
                        elif href.startswith("https://ria.ru"):
                            full_url = href
                        else:
                            continue

                        # Фильтр "это похоже на новость"
                        if "/20" not in full_url:
                            continue

                        # Отбрасываем заведомо не подходящие разделы
                        if any(bad in full_url for bad in ["/video/", "/photo/", "/infographics/", "/live/"]):
                            continue

                        if full_url not in urls:
                            urls.append(full_url)
                            section_count += 1
                            found_any_on_page = True

                logger.info(
                    "RIA.ru: в разделе %s после страницы %d — всего URL: %d",
                    section,
                    page,
                    len(urls),
                )

                # если на этой странице совсем нет новых статей — выходим из раздела
                if not found_any_on_page:
                    logger.info(
                        "RIA.ru: в разделе %s страница %d без новых ссылок, выходим",
                        section,
                        page,
                    )
                    break

            logger.info("RIA.ru: в разделе %s собрано %d URL", section, section_count)

        logger.info("RIA.ru: всего собрано %d URL", len(urls))
        return urls

    async def parse_article(
        self, session: ClientSession, url: str
    ) -> Optional[dict]:
        """
        Парсить одну статью RIA.ru.

        Возвращает dict в формате, который ожидает общий код.
        Если статья не подходит (нет текста, слишком короткая и т.п.) — возвращает None.
        """
        logger.debug("RIA.ru: парсим %s", url)
        html = await self._fetch_text(session, url)
        if not html:
            logger.debug("RIA.ru: не удалось загрузить HTML для %s", url)
            return None

        soup = BeautifulSoup(html, "lxml")

        # ===== ЗАГОЛОВОК =====
        title = self._extract_title(soup)
        if not title:
            logger.debug("RIA.ru: не найден заголовок для %s", url)
            return None

        # ===== ДАТА ПУБЛИКАЦИИ =====
        published_at = self._extract_published_at(soup)

        # ===== МЕТРИКИ (просмотры / реакции) =====
        views, reactions = self._extract_metrics(soup)

        # ===== ТЕКСТ СТАТЬИ =====
        description = self._extract_text(soup)
        if not description:
            logger.debug("RIA.ru: текст статьи не прошёл валидацию для %s", url)
            return None

        logger.info("RIA.ru: статья распарсена: %s", title[:80])

        return {
            "title": title,
            "description": description,
            "url": url,
            "published_at": published_at,
            "comments_count": reactions if reactions is not None else 0,
            "rating": views if views is not None else 0,
        }

    # ================= ВСПОМОГАТЕЛЬНЫЕ МЕТОДЫ =================

    def _extract_title(self, soup: BeautifulSoup) -> Optional[str]:
        """Вытащить заголовок статьи несколькими попытками."""
        selectors = [
            "h1",
            "h2[class*='title']",
            ".article__title",
            "[class*='headline']",
        ]
        for sel in selectors:
            el = soup.select_one(sel)
            if el:
                text = el.get_text(strip=True)
                if len(text) > 10:
                    return text

        og = soup.select_one('meta[property="og:title"]')
        if og and og.get("content"):
            text = og["content"].strip()
            if len(text) > 10:
                return text

        title_tag = soup.select_one("title")
        if title_tag:
            text = title_tag.get_text(strip=True)
            if "|" in text:
                text = text.split("|", 1)[0].strip()
            if len(text) > 10:
                return text

        return None

    def _extract_published_at(self, soup: BeautifulSoup) -> Optional[str]:
        """Извлечь дату и привести к ISO 8601 через базовый метод."""
        for meta_name in ["og:published_time", "article:published_time"]:
            meta = soup.select_one(f'meta[property="{meta_name}"]')
            if meta and meta.get("content"):
                iso = self._parse_iso_date(meta["content"])
                if iso:
                    return iso

        time_el = soup.select_one("time[datetime]")
        if time_el and time_el.has_attr("datetime"):
            iso = self._parse_iso_date(time_el["datetime"])
            if iso:
                return iso

        return None

    def _extract_metrics(self, soup: BeautifulSoup) -> Tuple[Optional[int], Optional[int]]:
        """
        Универсальный поиск просмотров и реакций.

        Если не находим ничего достоверного — возвращаем (None, None),
        а снаружи уже подставляем 0.
        """
        views: Optional[int] = None
        reactions: Optional[int] = None

        # Попытка 1: явные классы и data-атрибуты
        stat_elements = soup.select(
            ".article__views, span.article__views, "
            ".m-value, span.m-value, "
            "[data-stat], [data-metric], "
            "[aria-label*='просмотр'], [aria-label*='view']"
        )
        for el in stat_elements:
            text = el.get_text(strip=True)
            m = re.search(r"(\d[\d\s\u00a0,]*)", text)
            if not m:
                continue
            try:
                num = int(
                    m.group(1)
                    .replace(" ", "")
                    .replace("\u00a0", "")
                    .replace(",", "")
                )
            except ValueError:
                continue

            label = (el.get("aria-label") or "").lower()
            if "просмотр" in label or "view" in label:
                views = num
            else:
                if num >= 10000:
                    views = num
                elif 10 <= num <= 10000:
                    reactions = num

        # Попытка 2: рядом с заголовком
        if views is None or reactions is None:
            header = soup.select_one("h1, .article__title, .article__header")
            if header:
                container = header.find_parent() or header
                nearby = container.select("span, div, em")[:10]
                for el in nearby:
                    text = el.get_text(strip=True)
                    m = re.search(r"\d[\d\s\u00a0]*", text)
                    if not m:
                        continue
                    try:
                        num = int(
                            m.group(0)
                            .replace(" ", "")
                            .replace("\u00a0", "")
                        )
                    except ValueError:
                        continue

                    if num >= 10000 and views is None:
                        views = num
                    elif 10 <= num <= 10000 and reactions is None:
                        reactions = num

        return views, reactions

    def _extract_text(self, soup: BeautifulSoup) -> Optional[str]:
        """
        Извлечь и очистить текст статьи.

        Делается чуть мягче, чем в первоначальном варианте,
        чтобы как можно больше статей проходили валидацию,
        но при этом сохранялись требования ДЗ.
        """
        body_selectors = [
            "article",
            "[class*='article']",
            "[class*='content']",
            "[role='article']",
            "main",
            "[class*='text']",
        ]

        body = None
        for sel in body_selectors:
            el = soup.select_one(sel)
            if el and el.find_all("p"):
                body = el
                break

        if not body:
            paragraphs = soup.find_all("p")
        else:
            paragraphs = body.find_all("p")

        text_parts: List[str] = []
        for p in paragraphs:
            text = p.get_text(strip=True)
            if len(text) < 40:
                continue
            if text.startswith("©") or "РИА Новости" in text[:40]:
                continue
            text_parts.append(text)

        if not text_parts:
            return None

        raw_text = "\n".join(text_parts)

        cleaned = self._clean_text(raw_text)
        return cleaned
