"""
Главный скрипт парсера новостных сайтов.

Порядок выполнения:
1. Инициализация базы данных (БД) для хранения статей
2. Для каждого парсера новостного сайта:
   - Собрать список URL статей со страниц сайта 
   - Распарсить каждый URL в отдельную задачу (асинхронно)
   - Сохранить полученные статьи в БД
3. Вывести итоговую статистику по сбору данных
"""

import asyncio
import logging
from typing import List

# Библиотеки для асинхронных HTTP-запросов
import aiohttp
from aiohttp import ClientSession

# Конфигурационные константы и классы парсеров
from config import MIN_ARTICLES_TARGET, GLOBAL_CONCURRENCY
from database import NewsDatabase
from parsers import (
    RiaParser, LentaParser, Ngs24Parser, NakedScienceParser, 
    IndicatorParser, TassParser, PrimRbcParser, HabrParser
)
from parsers.base import BaseSiteParser


# ========== НАСТРОЙКА ЛОГИРОВАНИЯ ==========
def setup_logging() -> None:
    """
    Настраивает систему логирования.
    
    - Уровень логирования: DEBUG (подробные сообщения)
    - Формат: timestamp [модуль] уровень: сообщение
    - Вывод: только в консоль (StreamHandler)
    """
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        handlers=[logging.StreamHandler()],
    )


# Создаем логгер для текущего модуля
logger = logging.getLogger(__name__)


# ========== ОСНОВНАЯ ЛОГИКА ПАРСИНГА ==========


async def parse_and_save_single(
    *,
    session: ClientSession,
    parser: BaseSiteParser,
    url: str,
    db: NewsDatabase,
) -> bool:
    """
    Асинхронно парсит одну статью и сохраняет её в базу данных.
    
    Args:
        session: Активная HTTP-сессия для запросов
        parser: Парсер конкретного сайта
        url: URL статьи для парсинга
        db: Экземпляр базы данных
        
    Returns:
        bool: True если статья успешно сохранена, False при ошибке
        
    Обрабатывает исключения и логирует результат.
    """
    try:
        # Парсим статью с помощью специализированного парсера
        article = await parser.parse_article(session, url)
        if not article:
            logger.debug("Пустая статья пропущена: %s", url[:100])
            return False

        # Сохраняем статью в БД с обязательными и опциональными полями
        success = db.insert_article(
            title=article["title"],                    # Заголовок (обязательный)
            description=article["description"],        # Описание (обязательный)
            url=article["url"],                        # Ссылка (обязательный)
            published_at=article.get("published_at"),  # Дата публикации (опционально)
            comments_count=article.get("comments_count"),  # Кол-во комментариев
            rating=article.get("rating"),              # Рейтинг статьи
        )

        if success:
            # Логируем успех с усеченным заголовком для читаемости
            logger.debug("✓ Сохранена: %s", article["title"][:60])
        else:
            logger.warning("Не удалось сохранить в БД: %s", article["title"][:60])
            
        return success

    except Exception as exc:
        # Логируем любую ошибку парсинга с указанием URL
        logger.error("Ошибка при парсинге %s: %s", url, exc)
        return False


async def collect_from_parser(
    parser: BaseSiteParser,
    db: NewsDatabase,
    max_pages: int,
    max_urls: int,
) -> int:
    """
    Полностью обрабатывает один новостной сайт:
    1. Собирает URL статей (с учетом пагинации)
    2. Асинхронно парсит все статьи
    3. Сохраняет в БД и возвращает статистику
    
    Args:
        parser: Парсер конкретного сайта
        db: База данных
        max_pages: Максимум страниц для сбора ссылок
        max_urls: Максимум URL с одного сайта
        
    Returns:
        int: Количество успешно сохраненных статей
    """
    saved = 0

    # Этап 1: Сбор списка URL статей
    logger.info("Начинаем сбор URL с %s", parser.domain)
    async with aiohttp.ClientSession() as session:
        # Собираем URL с нескольких страниц сайта
        urls = await parser.get_article_urls(session, max_pages=max_pages)
        # Ограничиваем количество для избежания перегрузки
        urls = urls[:max_urls]
        logger.info("Собрано %d URL с %s", len(urls), parser.domain)

    # Проверяем, что URL найдены
    if not urls:
        logger.warning("Не удалось собрать URL с %s", parser.domain)
        return 0

    # Этап 2: Параллельный парсинг всех статей
    logger.info("Начинаем парсинг %d статей с %s", len(urls), parser.domain)
    async with aiohttp.ClientSession() as session:
        # Создаем задачи для каждой статьи
        tasks = [
            parse_and_save_single(
                session=session, 
                parser=parser, 
                url=url, 
                db=db
            )
            for url in urls
        ]

        # Запускаем все задачи параллельно
        results = await asyncio.gather(*tasks, return_exceptions=True)
        # Подсчитываем успешные сохранения
        saved = sum(1 for r in results if r is True)

    # Логируем итоги обработки сайта
    logger.info(
        "Завершено: сохранено %d из %d статей с %s",
        saved, len(urls), parser.domain,
    )
    return saved


async def main() -> None:
    """
    Главная функция программы. Выполняет весь процесс парсинга:
    
    1. Настройка логирования
    2. Инициализация БД
    3. Последовательная обработка всех сайтов
    4. Вывод финальной статистики
    """
    # Настраиваем логирование в начале
    setup_logging()

    # Красивое приветствие с параметрами запуска
    logger.info("=" * 70)
    logger.info("ЗАПУСК ПАРСЕРА НОВОСТНЫХ САЙТОВ")
    logger.info("Целевое количество статей: %d", MIN_ARTICLES_TARGET)
    logger.info("Максимум одновременных соединений: %d", GLOBAL_CONCURRENCY)
    logger.info("=" * 70)

    # Инициализация базы данных
    db = NewsDatabase()
    logger.info("✓ База данных инициализирована")

    # Семафор ограничивает количество одновременных HTTP-соединений
    semaphore = asyncio.Semaphore(GLOBAL_CONCURRENCY)

    # Список всех доступных парсеров (раскомментируйте нужные)
    parsers: List[BaseSiteParser] = [
        RiaParser(semaphore),           # RIA Новости (федеральный)
        LentaParser(semaphore),         # Лента.ру (федеральное)
        Ngs24Parser(semaphore),         # NGS24 (Новосибирск, региональное)
        NakedScienceParser(semaphore),  # Научные новости
        IndicatorParser(semaphore),        # Индикатор (наука/технологии)
        TassParser(semaphore),          # ТАСС (государственное агентство)
        PrimRbcParser(semaphore),       # РБК Приморье (региональное)
        HabrParser(semaphore),          # Хабр (IT/технологии)
    ]

    total_saved = 0  # Счетчик статей, сохраненных в текущем запуске

    # Основной цикл: обрабатываем сайты по очереди
    for parser in parsers:
        # Проверяем целевой лимит перед началом нового сайта
        if db.count_articles() >= MIN_ARTICLES_TARGET:
            logger.info("✓ Достигнут целевой лимит статей (%d)!", MIN_ARTICLES_TARGET)
            break

        # Обрабатываем текущий сайт
        saved = await collect_from_parser(
            parser=parser,
            db=db,
            max_pages=2000,    # Сколько страниц просканировать для ссылок
            max_urls=2000,     # Максимум статей с одного сайта
        )
        total_saved += saved

        # Пауза между сайтами для снижения нагрузки на серверы
        logger.info("Пауза 5 сек перед следующим сайтом...")
        await asyncio.sleep(5)

    # Финальная статистика
    logger.info("=" * 70)
    logger.info("ИТОГОВАЯ СТАТИСТИКА ПАРСЕРА")
    stats = db.stats()
    logger.info("Всего статей в БД: %d", stats["total_articles"])
    logger.info("Количество источников: %d", stats["sources"])
    logger.info("Сохранено за сеанс: %d", total_saved)
    logger.info("=" * 70)

    # Проверяем выполнение цели
    if stats["total_articles"] >= MIN_ARTICLES_TARGET:
        logger.info("🎉 УСПЕХ! Целевой лимит статей достигнут.")
    else:
        logger.warning(
            "⚠️  Целевой лимит НЕ достигнут! "
            "Требуется: %d, собрано: %d",
            MIN_ARTICLES_TARGET, stats["total_articles"],
        )


# Точка входа в программу
if __name__ == "__main__":
    """
    Запускает асинхронную главную функцию.
    asyncio.run() обеспечивает корректную работу event loop.
    """
    asyncio.run(main())
