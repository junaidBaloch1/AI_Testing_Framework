"""
agents/healer/locator_history.py
MySQL-backed store for versioned locator history.

Every healed selector is persisted in MySQL so the Healer can
fall back to known-good locators without calling the LLM again.
Screenshots (PNG bytes) are stored as LONGBLOB for visual matching.

Table: locator_history
Table: screenshots
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime
from typing import List, Optional

import pymysql
import pymysql.cursors

from .models import LocatorRecord, HealStrategy

logger = logging.getLogger(__name__)

import os
from dotenv import load_dotenv

load_dotenv()  # ← make sure this is at the top

# ── DDL ───────────────────────────────────────────────────────────────────────

_DDL_LOCATORS = """
CREATE TABLE IF NOT EXISTS locator_history (
    record_id    VARCHAR(36)  PRIMARY KEY,
    test_file    VARCHAR(500) NOT NULL,
    test_name    VARCHAR(500) NOT NULL,
    element_key  VARCHAR(500) NOT NULL,
    selector     TEXT         NOT NULL,
    strategy     VARCHAR(50)  NOT NULL,
    success      TINYINT(1)   NOT NULL DEFAULT 1,
    created_at   DATETIME     NOT NULL,
    page_url     VARCHAR(1000),
    INDEX idx_element (test_file(200), test_name(200), element_key(200))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

_DDL_SCREENSHOTS = """
CREATE TABLE IF NOT EXISTS screenshots (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    test_file    VARCHAR(500) NOT NULL,
    test_name    VARCHAR(500) NOT NULL,
    page_url     VARCHAR(1000),
    screenshot   LONGBLOB     NOT NULL,
    captured_at  DATETIME     NOT NULL,
    INDEX idx_shot (test_file(200), test_name(200))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""


class LocatorHistoryDB:
    """
    MySQL-backed locator version store.

    Parameters
    ----------
    host, port, user, password, database
        Standard MySQL connection parameters (read from Settings / env).
    """

    def __init__(
        self,
        host:     str = "localhost",
        port:     int = 3306,
        user:     str = "root",
        password: str = "1234",
        database: str = "shopify_healer",
    ):
        self._cfg = dict(
            host=host, port=port, user=user,
            password=password, database=database,
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=False,
        )
        self._ensure_database(host, port, user, password, database)
        self._init_tables()

    # ── Bootstrap ─────────────────────────────────────────────────────────

    def _ensure_database(self, host, port, user, password, database):
        """Create the database if it doesn't exist."""
        cfg = dict(host=host, port=port, user=user, password=password,
                   charset="utf8mb4", autocommit=True)
        try:
            con = pymysql.connect(**cfg)
            with con.cursor() as cur:
                cur.execute(
                    f"CREATE DATABASE IF NOT EXISTS `{database}` "
                    f"CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
                )
            con.close()
        except Exception as exc:
            logger.error("[LocatorDB] Could not ensure database: %s", exc)
            raise

    def _init_tables(self):
        with self._conn() as cur:
            cur.execute(_DDL_LOCATORS)
            cur.execute(_DDL_SCREENSHOTS)
        logger.info("[LocatorDB] MySQL tables ready (host=%s db=%s)",
                    self._cfg["host"], self._cfg["database"])

    # ── Connection ────────────────────────────────────────────────────────

    @contextmanager
    def _conn(self):
        con = pymysql.connect(**self._cfg)
        try:
            with con.cursor() as cur:
                yield cur
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    # ── Locator write ─────────────────────────────────────────────────────

    def save(self, record: LocatorRecord) -> None:
        sql = """
            INSERT INTO locator_history
                (record_id, test_file, test_name, element_key,
                 selector, strategy, success, created_at, page_url)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE
                selector=VALUES(selector),
                strategy=VALUES(strategy),
                success=VALUES(success),
                created_at=VALUES(created_at)
        """
        with self._conn() as cur:
            cur.execute(sql, (
                record.record_id, record.test_file, record.test_name,
                record.element_key, record.selector, record.strategy.value,
                int(record.success), record.created_at, record.page_url,
            ))
        logger.debug("[LocatorDB] saved %s::%s", record.test_name, record.element_key)

    # ── Locator read ──────────────────────────────────────────────────────

    def get_last_working(
        self, test_file: str, test_name: str, element_key: str
    ) -> Optional[LocatorRecord]:
        sql = """
            SELECT * FROM locator_history
            WHERE test_file=%s AND test_name=%s AND element_key=%s AND success=1
            ORDER BY created_at DESC LIMIT 1
        """
        with self._conn() as cur:
            cur.execute(sql, (test_file, test_name, element_key))
            row = cur.fetchone()
        return self._to_record(row) if row else None

    def get_history(
        self, test_file: str, test_name: str, element_key: str, limit: int = 10
    ) -> List[LocatorRecord]:
        sql = """
            SELECT * FROM locator_history
            WHERE test_file=%s AND test_name=%s AND element_key=%s
            ORDER BY created_at DESC LIMIT %s
        """
        with self._conn() as cur:
            cur.execute(sql, (test_file, test_name, element_key, limit))
            rows = cur.fetchall()
        return [self._to_record(r) for r in rows]

    def mark_failed(self, record_id: str) -> None:
        """Mark a previously-saved locator as broken."""
        with self._conn() as cur:
            cur.execute(
                "UPDATE locator_history SET success=0 WHERE record_id=%s",
                (record_id,)
            )

    # ── Screenshot store ──────────────────────────────────────────────────

    def save_screenshot(
        self,
        test_file: str,
        test_name: str,
        screenshot_bytes: bytes,
        page_url: Optional[str] = None,
    ) -> int:
        """Store a PNG screenshot; returns the new row id."""
        sql = """
            INSERT INTO screenshots (test_file, test_name, page_url, screenshot, captured_at)
            VALUES (%s, %s, %s, %s, %s)
        """
        with self._conn() as cur:
            cur.execute(sql, (test_file, test_name, page_url,
                               screenshot_bytes, datetime.utcnow()))
            return cur.lastrowid

    def get_last_screenshot(
        self, test_file: str, test_name: str
    ) -> Optional[bytes]:
        """Return the most recent screenshot for a test, or None."""
        sql = """
            SELECT screenshot FROM screenshots
            WHERE test_file=%s AND test_name=%s
            ORDER BY captured_at DESC LIMIT 1
        """
        with self._conn() as cur:
            cur.execute(sql, (test_file, test_name))
            row = cur.fetchone()
        return row["screenshot"] if row else None

    # ── Helper ────────────────────────────────────────────────────────────

    @staticmethod
    def _to_record(row: dict) -> LocatorRecord:
        return LocatorRecord(
            record_id=row["record_id"],
            test_file=row["test_file"],
            test_name=row["test_name"],
            element_key=row["element_key"],
            selector=row["selector"],
            strategy=HealStrategy(row["strategy"]),
            success=bool(row["success"]),
            created_at=row["created_at"] if isinstance(row["created_at"], datetime)
                       else datetime.fromisoformat(str(row["created_at"])),
            page_url=row.get("page_url"),
        )
