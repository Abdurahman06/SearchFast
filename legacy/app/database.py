import sqlite3
import json
from dataclasses import asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute('PRAGMA busy_timeout = 5000')
        self.initialize()

    def initialize(self) -> None:
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                telegram_id INTEGER PRIMARY KEY,
                username TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS search_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                telegram_id INTEGER NOT NULL,
                query TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (telegram_id) REFERENCES users(telegram_id)
            );
            CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY,
                brand TEXT NOT NULL,
                model TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS product_characteristics (
                product_id TEXT NOT NULL,
                parameter_name TEXT NOT NULL,
                parameter_value TEXT NOT NULL,
                parameter_unit TEXT DEFAULT '',
                PRIMARY KEY (product_id, parameter_name),
                FOREIGN KEY (product_id) REFERENCES products(id)
            );
            CREATE TABLE IF NOT EXISTS sellers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                city TEXT NOT NULL,
                address TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS offers (
                id TEXT PRIMARY KEY,
                product_id TEXT NOT NULL,
                seller_id TEXT NOT NULL,
                price INTEGER NOT NULL,
                quantity INTEGER DEFAULT 0,
                availability TEXT DEFAULT 'unknown',
                url TEXT DEFAULT '',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (product_id) REFERENCES products(id),
                FOREIGN KEY (seller_id) REFERENCES sellers(id)
            );
            CREATE TABLE IF NOT EXISTS search_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                search_id INTEGER NOT NULL,
                product_id TEXT NOT NULL,
                score REAL NOT NULL,
                reasons TEXT DEFAULT '',
                FOREIGN KEY (search_id) REFERENCES search_history(id)
            );
            CREATE TABLE IF NOT EXISTS source_runs (
                source TEXT PRIMARY KEY,
                checked_at TEXT NOT NULL,
                scanned_pages INTEGER NOT NULL,
                total_candidates INTEGER NOT NULL,
                warnings TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS offer_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                offer_id TEXT NOT NULL,
                source TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                kind TEXT NOT NULL,
                old_price REAL,
                new_price REAL,
                old_availability TEXT,
                new_availability TEXT
            );
            CREATE TABLE IF NOT EXISTS refresh_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                checked_at TEXT NOT NULL,
                scanned_pages INTEGER NOT NULL,
                products INTEGER NOT NULL,
                warnings TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS refresh_workers (
                id TEXT PRIMARY KEY,
                mode TEXT NOT NULL,
                phase TEXT NOT NULL,
                heartbeat_at TEXT NOT NULL,
                next_run_at TEXT NOT NULL DEFAULT ''
            );
        """)
        for table, column, definition in [
            ('sellers', 'website', "TEXT DEFAULT ''"),
            ('sellers', 'latitude', 'REAL'),
            ('sellers', 'longitude', 'REAL'),
            ('offers', 'source', "TEXT DEFAULT 'demo'"),
            ('offers', 'currency', "TEXT DEFAULT 'RUB'"),
            ('offers', 'condition', "TEXT DEFAULT 'unknown'"),
            ('offers', 'originality', "TEXT DEFAULT 'unknown'"),
            ('offers', 'is_demo', 'INTEGER DEFAULT 0'),
            ('offers', 'last_checked_at', "TEXT DEFAULT ''"),
            ('offers', 'last_check_status', "TEXT DEFAULT ''"),
            ('offers', 'missing_count', 'INTEGER DEFAULT 0'),
            ('offers', 'last_missing_at', "TEXT DEFAULT ''"),
            ('products', 'payload', 'TEXT'),
        ]:
            columns = {row[1] for row in self.connection.execute(f'PRAGMA table_info({table})')}
            if column not in columns:
                self.connection.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
        self.connection.commit()

    def upsert_user(self, telegram_id: int, username: str | None) -> None:
        self.connection.execute(
            """INSERT INTO users(telegram_id, username) VALUES (?, ?)
               ON CONFLICT(telegram_id) DO UPDATE SET username=excluded.username""",
            (telegram_id, username),
        )
        self.connection.commit()

    def save_search(self, telegram_id: int, query: str) -> int:
        cursor = self.connection.execute(
            "INSERT INTO search_history(telegram_id, query) VALUES (?, ?)",
            (telegram_id, query),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def save_results(self, search_id: int, results) -> None:
        self.connection.executemany(
            "INSERT INTO search_results(search_id, product_id, score, reasons) VALUES (?, ?, ?, ?)",
            [(search_id, item.product.id, item.score, "; ".join(item.reasons)) for item in results],
        )
        self.connection.commit()

    def save_catalog(self, catalog) -> None:
        from .sources.base import SourceResult
        self.save_source_result(SourceResult('demo', catalog.all(), catalog.sellers()))

    def save_source_result(self, result) -> None:
        """Upsert one crawl result so the next user query stays on the fast path."""
        with self.connection:
            self._save_source_result(result)

    def _save_source_result(self, result) -> None:
        now = datetime.now(timezone.utc).isoformat()
        for seller in result.sellers:
            self.connection.execute(
                """INSERT OR REPLACE INTO sellers(id, name, city, address, website, latitude, longitude)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (seller.id, seller.name, seller.city, seller.address, seller.website, seller.latitude, seller.longitude),
            )
        for product in result.products:
            self.connection.execute(
                "INSERT OR REPLACE INTO products(id, brand, model, category, description, payload) VALUES (?, ?, ?, ?, ?, ?)",
                (product.id, product.brand, product.model, product.category, product.description,
                 json.dumps({**asdict(product), 'offers': []}, ensure_ascii=False)),
            )
            self.connection.execute("DELETE FROM product_characteristics WHERE product_id = ?", (product.id,))
            self.connection.executemany(
                "INSERT INTO product_characteristics(product_id, parameter_name, parameter_value) VALUES (?, ?, ?)",
                [(product.id, key, str(value)) for key, value in product.specs.items()],
            )
            for offer in product.offers:
                old = self.connection.execute('SELECT * FROM offers WHERE id=?', (offer.id,)).fetchone()
                if old is None or old['price'] != offer.price or old['availability'] != offer.availability:
                    self._event(offer.id, result.source, now, 'created' if old is None else 'changed',
                                old['price'] if old else None, offer.price,
                                old['availability'] if old else None, offer.availability)
                self.connection.execute(
                    """INSERT OR REPLACE INTO offers(id, product_id, seller_id, price, quantity, availability, url,
                       updated_at, source, currency, condition, originality, is_demo)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (offer.id, offer.product_id, offer.seller_id, offer.price, offer.quantity, offer.availability,
                     offer.url, offer.updated_at, offer.source, offer.currency, offer.condition, offer.originality,
                     int(offer.is_demo)),
                )
                self.connection.execute("UPDATE offers SET last_checked_at=?, last_check_status='found' WHERE id=?",
                                        (now, offer.id))
        self._apply_observations(result.source, result.observations, now)
        self.connection.execute(
            'INSERT OR REPLACE INTO source_runs VALUES (?, ?, ?, ?, ?)',
            (result.source, now, result.scanned_pages,
             result.total_candidates, json.dumps(result.warnings, ensure_ascii=False)),
        )
        self.connection.execute('INSERT INTO refresh_runs(source,checked_at,scanned_pages,products,warnings) VALUES (?,?,?,?,?)',
                                (result.source, now, result.scanned_pages, len(result.products), json.dumps(result.warnings, ensure_ascii=False)))

    def _event(self, offer_id, source, now, kind, old_price, new_price, old_availability, new_availability):
        self.connection.execute('''INSERT INTO offer_events(offer_id,source,occurred_at,kind,old_price,new_price,old_availability,new_availability)
                                   VALUES (?,?,?,?,?,?,?,?)''',
                                (offer_id, source, now, kind, old_price, new_price, old_availability, new_availability))

    def _apply_observations(self, source, observations, now):
        # Absence from a partial crawl is never evidence that an offer disappeared.
        for observation in observations:
            if observation.status == 'found':
                continue  # Successful product upserts already reset missing checks.
            rows = self.connection.execute('SELECT * FROM offers WHERE source=? AND url=?', (source, observation.url)).fetchall()
            for old in rows:
                count, last_missing, availability = old['missing_count'], old['last_missing_at'], old['availability']
                if observation.status == 'missing':
                    # Repeated requests within one outage or run count only once.
                    if not last_missing or datetime.fromisoformat(now) - datetime.fromisoformat(last_missing) >= timedelta(hours=6):
                        count += 1
                        last_missing = now
                    if count >= 2:
                        availability = 'removed'
                elif observation.status == 'gone':
                    availability = 'removed'
                else:
                    # A timeout, captcha, redirect or changed markup is not a 404 confirmation.
                    count, last_missing = 0, ''
                if availability != old['availability']:
                    self._event(old['id'], source, now, 'removed', old['price'], old['price'], old['availability'], availability)
                self.connection.execute('''UPDATE offers SET last_checked_at=?,last_check_status=?,missing_count=?,last_missing_at=?,availability=? WHERE id=?''',
                                        (now, observation.status, count, last_missing, availability, old['id']))

    def verification_urls(self, source, limit=100, now=None):
        now = now or datetime.now(timezone.utc)
        normal_cutoff = (now - timedelta(hours=6)).isoformat()
        removed_cutoff = (now - timedelta(hours=24)).isoformat()
        rows = self.connection.execute('''SELECT url, MIN(last_checked_at) AS checked FROM offers
            WHERE source=? AND is_demo=0 AND url<>'' AND
            last_checked_at < CASE WHEN availability='removed' THEN ? ELSE ? END
            GROUP BY url ORDER BY checked LIMIT ?''', (source, removed_cutoff, normal_cutoff, limit))
        return [row['url'] for row in rows]

    def lifecycle_summary(self):
        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        counts = dict(self.connection.execute('SELECT last_check_status, COUNT(*) FROM offers WHERE is_demo=0 GROUP BY last_check_status').fetchall())
        return {'checks': counts,
                'workers': [dict(r) for r in self.connection.execute("SELECT * FROM refresh_workers WHERE phase <> 'stopped' AND heartbeat_at > ?",
                            ((datetime.now(timezone.utc) - timedelta(seconds=90)).isoformat(),))],
                'removed': self.connection.execute("SELECT COUNT(*) FROM offers WHERE is_demo=0 AND availability='removed'").fetchone()[0],
                'expired': self.connection.execute("SELECT COUNT(*) FROM offers WHERE is_demo=0 AND updated_at < ? AND availability <> 'removed'", (cutoff,)).fetchone()[0],
                'recent_changes': [dict(r) for r in self.connection.execute('SELECT * FROM offer_events ORDER BY id DESC LIMIT 20')],
                'last_runs': [dict(r) for r in self.connection.execute('SELECT id,source,checked_at,scanned_pages,products FROM refresh_runs ORDER BY id DESC LIMIT 20')]}

    def worker_heartbeat(self, worker_id, mode, phase, next_run_at=''):
        with self.connection:
            self.connection.execute('INSERT OR REPLACE INTO refresh_workers VALUES (?,?,?,?,?)',
                                    (worker_id, mode, phase, datetime.now(timezone.utc).isoformat(), next_run_at))

    def read_catalog(self, include_demo: bool = True):
        from .models import Product, Offer, Seller
        products = {}
        for row in self.connection.execute('SELECT * FROM products'):
            product = Product.from_dict(json.loads(row['payload'])) if row['payload'] else Product(
                row['id'], row['brand'], row['model'], row['category'], description=row['description'])
            product.offers = []
            products[product.id] = product
        for row in self.connection.execute('SELECT * FROM offers'):
            offer = Offer(**{**dict(row), 'is_demo': bool(row['is_demo'])})
            if offer.availability in {'unverified', 'price_unverified'}:
                continue
            if (include_demo or not (offer.is_demo or offer.source == 'demo')) and offer.product_id in products:
                products[offer.product_id].offers.append(offer)
        result = [p for p in products.values() if p.offers]
        seller_ids = {o.seller_id for p in result for o in p.offers}
        sellers = [Seller(**dict(row)) for row in self.connection.execute('SELECT * FROM sellers')
                   if row['id'] in seller_ids]
        return result, sellers

    def source_status(self):
        return [{**dict(row), 'warnings': json.loads(row['warnings'])}
                for row in self.connection.execute('SELECT * FROM source_runs ORDER BY source')]

    def close(self) -> None:
        self.connection.close()
