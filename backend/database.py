import os

from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SQLALCHEMY_DATABASE_URL = f"sqlite:///{os.path.join(BASE_DIR, 'cms.db')}"

# WAL lets readers and the writer work at the same time (the default rollback
# journal blocks every reader while an upload is being written). Set
# SQLITE_JOURNAL_MODE=DELETE if the database ever lives on a network filesystem,
# where WAL is not supported.
SQLITE_JOURNAL_MODE = os.getenv("SQLITE_JOURNAL_MODE", "WAL")

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 15},
    pool_pre_ping=False,
)


@event.listens_for(engine, "connect")
def _sqlite_tuning(dbapi_connection, _record):
    cur = dbapi_connection.cursor()
    try:
        cur.execute(f"PRAGMA journal_mode={SQLITE_JOURNAL_MODE}")
        cur.execute("PRAGMA synchronous=NORMAL")      # safe with WAL, far fewer fsyncs
        cur.execute("PRAGMA busy_timeout=15000")      # wait for locks instead of failing
        cur.execute("PRAGMA cache_size=-32000")       # ~32 MB page cache per connection
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.execute("PRAGMA mmap_size=268435456")     # memory-map up to 256 MB of the file
    finally:
        cur.close()


SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, expire_on_commit=False)

Base = declarative_base()

# Dependency
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
