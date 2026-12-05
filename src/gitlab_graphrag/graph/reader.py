"""Read-only access to Neo4j for the query pipeline.

Every query-time statement goes through here, in a READ-access session and a read
transaction, so nothing at query time can modify the graph even if a statement were wrong.
"""

from __future__ import annotations

from typing import Any


class GraphReader:
    def __init__(self, driver: Any, database: str = "") -> None:
        self.driver = driver
        self.database = database

    def run(self, query: str, **params: Any) -> list[dict]:
        with self.driver.session(
            database=self.database or None, default_access_mode="READ"
        ) as session:
            return session.execute_read(lambda tx: tx.run(query, **params).data())
