"""
Базовый класс для всех парсеров.
Содержит общую логику:
- загрузка страниц с rate limit и retry
- очистка текста от HTML и мусора
- унификация дат в ISO 8601
"""

import asyncio
from typing import List, Optional
import logging
import re
from abc import ABC, abstractmethod
import time

import aiohttp
from aiohttp import ClientSession
from bs4 import BeautifulSoup
import bleach
from dateutil import parser as date_parser

from config import (
    REQUEST_DELAY_SECONDS,
    MAX_RETRIES,
    REQUEST_TIMEOUT,
    random_user_agent,
)

logger = logging.getLogger(__name__)


class SimpleThrottle:
    """
    Простой throttle для ограничения частоты запросов.
    Гарантирует задержку между вызовами.
    """

    def __init__(self, delay: float):
        self.delay = delay
        self.last_call = 0.0

    async def __aenter__(self):
        elapsed = time.time() - self.last_call
        if elapsed < self.delay:
            await asyncio.sleep(self.delay - elapsed)
        self.last_call = time.time()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


class BaseSiteParser(ABC):
    """
    Абстрактный базовый класс для парсеров сайтов.
    
    Наследники должны переопределить:
    - domain: str
    - get_article_urls()
    - parse_article()
    """

    domain: str = ""

    def __init__(self, semaphore: asyncio.Semaphore) -> None:
        self.semaphore = semaphore
        self.throttle = SimpleThrottle(REQUEST_DELAY_SECONDS)

    async def _fetch_text(self, session: ClientSession, url: str) -> Optional[str]:
        """
        Загрузить HTML-страницу с учётом:
        - Rate limit (SimpleThrottle + Semaphore)
        - Случайный User-Agent
        - Retry при ошибках и 429
        """
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                async with self.throttle:
                    async with self.semaphore:
                        headers = {
                            "User-Agent": random_user_agent(),
                            "Accept": (
                                "text/html,application/xhtml+xml,application/xml;"
                                "q=0.9,*/*;q=0.8"
                            ),
                            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                            "Connection": "keep-alive",
                        }
                        async with session.get(
                            url, headers=headers, timeout=REQUEST_TIMEOUT
                        ) as resp:
                            if resp.status == 200:
                                return await resp.text()
                            if resp.status == 429:
                                wait_time = 2**attempt
                                logger.warning(
                                    "429 Too Many Requests для %s. "
                                    "Ждём %d сек перед попыткой %d",
                                    url,
                                    wait_time,
                                    attempt,
                                )
                                await asyncio.sleep(wait_time)
                                continue
                            if 500 <= resp.status < 600:
                                wait_time = 2**attempt
                                logger.warning(
                                    "HTTP %s для %s (попытка %d). "
                                    "Ждём %d сек",
                                    resp.status,
                                    url,
                                    attempt,
                                    wait_time,
                                )
                                await asyncio.sleep(wait_time)
                                continue
                            logger.debug("HTTP %s для %s", resp.status, url)
                            return None
            except asyncio.TimeoutError:
                logger.warning("Timeout при загрузке %s (попытка %d)", url, attempt)
                await asyncio.sleep(2**attempt)
            except Exception as exc:
                logger.warning(
                    "Ошибка загрузки %s (попытка %d): %s", url, attempt, exc
                )
                await asyncio.sleep(2**attempt)
        
        logger.error("Не удалось загрузить %s после %d попыток", url, MAX_RETRIES)
        return None

    @staticmethod
    def _clean_text(raw_text: str) -> Optional[str]:
        """
        Очистить текст статьи:
        - удалить HTML-теги и скрипты
        - удалить ссылки, email, телефоны
        - нормализовать переносы и пробелы
        - отбросить слишком короткие тексты
        
        Возвращает None если текст меньше 200 символов.
        """
        if not raw_text or not isinstance(raw_text, str):
            return None

        # Удаляем HTML-теги
        text = bleach.clean(raw_text, tags=[], strip=True)

        # Удаляем скрипты, стили и комментарии
        text = re.sub(r"<script.*?</script>", "", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<style.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)

        # Удаляем HTTP/HTTPS ссылки
        text = re.sub(
            r"http[s]?://(?:[a-zA-Z0-9]|[$-_@.&+]|[!*\\(\\),]|"
            r"(?:%[0-9a-fA-F][0-9a-fA-F]))+",
            "",
            text,
        )

        # Удаляем email
        text = re.sub(
            r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "", text
        )

        # Удаляем российские телефоны (+7, 8)
        text = re.sub(
            r"[\+]?[78][\s\-()]?\d{3}[\s\-()]?\d{3}[\s\-()]?\d{2}[\s\-()]?\d{2}",
            "",
            text,
        )

        # Нормализуем переносы: двойные переносы становятся \n\n
        text = re.sub(r"\n\s*\n", "\n\n", text)
        # Убираем лишние пробелы и табуляцию
        text = re.sub(r"[ \t]+", " ", text)
        text = text.strip()

        # Фильтр по минимальной длине
        if len(text) < 200:
            logger.debug("Текст слишком короткий (%d символов), пропускаем", len(text))
            return None

        return text

    @staticmethod
    def _parse_iso_date(raw: str) -> Optional[str]:
        """
        Парсить дату в любом формате и привести к ISO 8601 (TEXT).
        Если не удалось парсить — вернуть None.
        """
        if not raw:
            return None
        try:
            dt = date_parser.parse(raw)
            return dt.isoformat()
        except Exception as exc:
            logger.debug("Не удалось парсить дату '%s': %s", raw, exc)
            return None

    @abstractmethod
    async def get_article_urls(
        self, session: ClientSession, max_pages: int
    ) -> List[str]:
        """Получить список URL статей со страниц сайта."""
        pass

    @abstractmethod
    async def parse_article(
        self, session: ClientSession, url: str
    ) -> Optional[dict]:
        """
        Парсить одну статью.
        
        Возвращает dict:
        {
            'title': str,
            'description': str (очищенный текст),
            'url': str,
            'published_at': str или None (ISO 8601),
            'comments_count': int или None,
            'rating': int или None,
        }
        или None если не удалось распарсить.
        """
        pass
