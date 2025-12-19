"""
Модуль работы с SQLite базой данных для новостного парсера.
Содержит класс NewsDatabase с полной схемой таблицы articles.

Основные возможности:
- Автоматическая инициализация таблицы и индексов
- WAL-режим для высокой производительности при параллельном доступе
- Безопасная вставка с обработкой дубликатов (INSERT OR IGNORE)
- Статистика и подсчет записей
"""


import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Optional, Dict, Any
import logging


# Настраиваем логгер для модуля базы данных
logger = logging.getLogger(__name__)


class NewsDatabase:
    """
    Основной класс для работы с SQLite базой данных новостных статей.
    

    guid: TEXT PRIMARY KEY (UUID v4, уникальный идентификатор)    
    title: TEXT NOT NULL (заголовок статьи)                       
    description: TEXT NOT NULL (очищенный текст без HTML)         
    url: TEXT UNIQUE NOT NULL (уникальная ссылка)                 
    published_at: TEXT (ISO 8601 дата публикации или NULL)        
    comments_count: INTEGER (кол-во комментариев, 0 по умолчанию) 
    created_at_utc: TEXT NOT NULL (ISO 8601, момент добавления)   
    rating: INTEGER (рейтинг статьи, 0 по умолчанию)              
    
    Особенности:
    - UNIQUE INDEX на поле url для предотвращения дубликатов
    - WAL journal_mode для высокой скорости записи при параллельном доступе
    - Автоматическая обработка NULL значений
    """

    def __init__(self, path: str = "articles.db") -> None:
        """
        Инициализация базы данных.
        
        Args:
            path: Путь к файлу SQLite (по умолчанию 'articles.db')
        """
        self.path = path  # Путь к файлу БД
        self._init_db()   # Автоматически создаем таблицу при первом запуске
        logger.info("✓ Создан объект NewsDatabase: %s", self.path)

    def _connect(self) -> sqlite3.Connection:
        """
        Создает оптимизированное соединение с SQLite.
        
        Настройки производительности:
        - PRAGMA journal_mode=WAL: Write-Ahead Logging (быстрее для чтения/записи)
        - PRAGMA synchronous=NORMAL: Баланс между скоростью и надежностью
        """
        conn = sqlite3.connect(self.path)
        # Включаем WAL-режим для параллельных операций чтения/записи
        conn.execute("PRAGMA journal_mode=WAL;")
        # NORMAL синхронизация: быстрее, но с минимальным риском потери данных
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        """
        Инициализирует структуру БД:
        1. Создает таблицу articles (IF NOT EXISTS)
        2. Создает UNIQUE INDEX на поле url для быстрого поиска дубликатов
        3. Фиксирует изменения (commit)
        """
        try:
            with self._connect() as conn:
                # Создаем основную таблицу со всеми требуемыми полями
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS articles (
                        guid TEXT PRIMARY KEY,              -- Уникальный UUID
                        title TEXT NOT NULL,                -- Заголовок статьи
                        description TEXT NOT NULL,          -- Описание (без HTML)
                        url TEXT UNIQUE NOT NULL,           -- Уникальная ссылка
                        published_at TEXT,                  -- Дата публикации (ISO)
                        comments_count INTEGER DEFAULT 0,   -- Комментарии (0 по умолчанию)
                        created_at_utc TEXT NOT NULL,       -- Время добавления в БД
                        rating INTEGER DEFAULT 0            -- Рейтинг (0 по умолчанию)
                    )
                    """
                )

                # Создаем индекс для быстрого поиска по URL (предотвращает дубли)
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_url ON articles(url)"
                )
                
                conn.commit()  # Фиксируем создание структуры
                logger.info("✓ База данных инициализирована: %s", self.path)
                
        except Exception as exc:
            logger.error("❌ Ошибка инициализации БД %s: %s", self.path, exc)
            raise

    def insert_article(
        self,
        *,
        title: str,
        description: str,
        url: str,
        published_at: Optional[str] = None,
        comments_count: Optional[int] = None,
        rating: Optional[int] = None,
    ) -> bool:
        """
        Безопасно вставляет статью в базу данных.
        
        🔧 Логика обработки данных:
        - Генерирует уникальный UUID v4 для каждой статьи
        - Устанавливает created_at_utc (текущее UTC время)
        - comments_count и rating = 0 если None
        - INSERT OR IGNORE: пропускает дубликаты URL без ошибки
        
        Args:
            title: Заголовок статьи (обязательный)
            description: Описание (обязательный, без HTML)
            url: Ссылка на статью (обязательный, уникальный)
            published_at: Дата публикации ISO 8601 (опционально)
            comments_count: Количество комментариев (опционально)
            rating: Рейтинг статьи (опционально)
            
        Returns:
            bool: True если вставка успешна или дубликат, False при ошибке
        """
        # Генерируем уникальный идентификатор статьи
        guid = str(uuid.uuid4())
        
        # Записываем момент добавления в БД (UTC, ISO 8601 формат)
        created_at_utc = datetime.now(timezone.utc).isoformat()
        
        # Устанавливаем значения по умолчанию для опциональных полей
        comments_count = comments_count or 0
        rating = rating or 0

        try:
            with self._connect() as conn:
                # INSERT OR IGNORE автоматически пропустит дубликаты URL
                conn.execute(
                    """
                    INSERT OR IGNORE INTO articles (
                        guid, title, description, url,
                        published_at, comments_count,
                        created_at_utc, rating
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        guid,           # 1. Уникальный ID
                        title,          # 2. Заголовок
                        description,    # 3. Описание
                        url,            # 4. Ссылка (проверка уникальности)
                        published_at,   # 5. Дата публикации
                        comments_count, # 6. Кол-во комментариев
                        created_at_utc, # 7. Время добавления
                        rating,         # 8. Рейтинг
                    ),
                )
                conn.commit()
                
                # Логируем успешную вставку (не дублируем для IGNORE)
                logger.debug("✓ Добавлена статья: %s", title[:50])
                return True
                
        except sqlite3.IntegrityError as exc:
            # Дубликат URL - это нормальная ситуация, просто пропускаем
            logger.debug("⏭️  Дубликат пропущен: %s", url[:100])
            return True  # Считаем дубликат как "успех" (не ошибка)
            
        except Exception as exc:
            logger.error("❌ Ошибка вставки статьи '%s': %s", url[:100], exc)
            return False

    def count_articles(self) -> int:
        """
        Возвращает общее количество статей в базе данных.
        
        Использует быстрый COUNT(*) запрос.
        """
        try:
            with self._connect() as conn:
                cur = conn.execute("SELECT COUNT(*) FROM articles")
                (count,) = cur.fetchone()
                return int(count)
        except Exception as exc:
            logger.error("Ошибка подсчета статей: %s", exc)
            return 0

    def stats(self) -> Dict[str, Any]:
        """
        Возвращает базовую статистику базы данных.
        
        Возвращает словарь с:
        - total_articles: общее количество записей
        - sources: количество уникальных источников (заглушка)
        """
        try:
            with self._connect() as conn:
                # Подсчитываем общее количество статей
                cur = conn.execute("SELECT COUNT(*) FROM articles")
                (total,) = cur.fetchone()
                
                return {
                    "total_articles": int(total),
                }
        except Exception as exc:
            logger.error("Ошибка получения статистики: %s", exc)
            return {"total_articles": 0, "sources": 0}


# Тестирование класса (опционально)
if __name__ == "__main__":
    """
    Тестовый блок для проверки работы базы данных.
    Запускается только при прямом вызове модуля.
    """
    db = NewsDatabase("test_articles.db")
    print(f"Статистика: {db.stats()}")
    print(f"Количество статей: {db.count_articles()}")
