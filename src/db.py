from sqlalchemy import create_engine, inspect, text, Column, Integer, String, Text, DateTime, Boolean
from sqlalchemy.orm import declarative_base, sessionmaker
from datetime import datetime
from .config import config
import os

os.makedirs(os.path.dirname(config.DATABASE_PATH) or ".", exist_ok=True)

engine = create_engine(f"sqlite:///{config.DATABASE_PATH}")
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()

class Draft(Base):
    __tablename__ = "drafts"

    id = Column(Integer, primary_key=True)
    room_id = Column(String, index=True)
    room_name = Column(String, nullable=True)
    story_id = Column(String, index=True, nullable=True)  # Upwork message this draft answers
    client_message = Column(Text)
    draft_text = Column(Text)
    status = Column(String, default="pending")  # pending, approved, rejected, sent, failed
    created_at = Column(DateTime, default=datetime.utcnow)
    sent_at = Column(DateTime, nullable=True)
    upwork_message_id = Column(String, nullable=True)

class Room(Base):
    """One Upwork conversation, as shown on the dashboard."""
    __tablename__ = "rooms"

    room_id = Column(String, primary_key=True)
    inbox = Column(String, index=True)          # e.g. "clients" or "hiring"
    name = Column(String, nullable=True)        # room name (usually the other person)
    topic = Column(String, nullable=True)       # job / contract title
    contact = Column(String, nullable=True)     # other participant's display name
    unread = Column(Integer, default=0)
    message_count = Column(Integer, default=0)
    first_message_at = Column(String, nullable=True)   # ISO timestamps from Upwork
    last_message_at = Column(String, index=True, nullable=True)
    last_message = Column(Text, nullable=True)
    last_sender = Column(String, nullable=True)
    last_from_us = Column(Boolean, default=False)
    first_seen_at = Column(DateTime, default=datetime.utcnow)
    synced_at = Column(DateTime, nullable=True)
    # AI summary for the project manager
    stage = Column(String, nullable=True)
    summary = Column(Text, nullable=True)
    next_step = Column(Text, nullable=True)
    summary_story_id = Column(String, nullable=True)   # newest message it covers
    summary_version = Column(Integer, nullable=True)
    budget = Column(String, nullable=True)
    timeline = Column(String, nullable=True)
    skills = Column(String, nullable=True)              # comma separated
    action_items = Column(Text, nullable=True)          # one per line


class Message(Base):
    __tablename__ = "messages"

    story_id = Column(String, primary_key=True)
    room_id = Column(String, index=True)
    sender = Column(String, nullable=True)
    text = Column(Text, nullable=True)
    created_at = Column(String, index=True, nullable=True)
    is_own = Column(Boolean, default=False)


class Note(Base):
    """Internal team notes on a conversation (never sent to Upwork)."""
    __tablename__ = "notes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    room_id = Column(String, index=True)
    author = Column(String)
    text = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow)


Base.metadata.create_all(bind=engine)

# Add columns that newer versions introduced to tables created earlier.
for _table in (Room.__table__,):
    _have = {c["name"] for c in inspect(engine).get_columns(_table.name)}
    for _col in _table.columns:
        if _col.name not in _have:
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {_table.name} ADD COLUMN {_col.name} "
                                  f"{_col.type.compile(engine.dialect)}"))

# Databases created before story_id existed need the column added.
if "story_id" not in [c["name"] for c in inspect(engine).get_columns("drafts")]:
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE drafts ADD COLUMN story_id VARCHAR"))

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
