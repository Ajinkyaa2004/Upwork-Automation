"""Keeps a local copy of the Upwork conversations for the team dashboard,
plus a short AI status summary per conversation. Read-only towards Upwork."""
import time
import traceback
from datetime import datetime

from .config import config
from .db import Message, Room, SessionLocal
from .llm import SUMMARY_VERSION, summarize_conversation
from .poller import _is_own
from .upwork_client import upwork

last_sync_at = 0.0
MAX_SUMMARIES_PER_CYCLE = 6   # per minute-cycle; stays well under Groq's per-minute limits


def _sender(node):
    return ((node.get("user") or {}).get("name") or "").strip()


def sync_room(db, inbox, tenant, node):
    room_id = node.get("id")
    if not room_id:
        return
    room = db.get(Room, room_id) or Room(room_id=room_id)
    room.inbox = inbox
    room.name = node.get("roomName") or room.name
    room.topic = node.get("topic") or room.topic
    room.unread = int(node.get("numUnread") or 0)

    edges = upwork.get_room_stories(room_id, limit=200, tenant=tenant)["roomStories"]["edges"]
    stories = [e.get("node") or {} for e in edges]            # newest first
    real = [s for s in stories if (s.get("message") or "").strip() and s.get("id")]

    for s in real:
        msg = db.get(Message, s["id"]) or Message(story_id=s["id"])
        msg.room_id = room_id
        msg.sender = _sender(s) or None
        msg.text = s["message"].strip()
        msg.created_at = str(s.get("createdDateTime") or "")
        msg.is_own = _is_own(s)
        db.merge(msg)

    if real:
        newest, oldest = real[0], real[-1]
        room.message_count = len(real)
        room.last_message_at = str(newest.get("createdDateTime") or "")
        room.first_message_at = str(oldest.get("createdDateTime") or "")
        room.last_message = newest["message"].strip()[:500]
        room.last_sender = _sender(newest) or None
        room.last_from_us = _is_own(newest)
        others = [_sender(s) for s in real if not _is_own(s) and _sender(s)]
        room.contact = others[0] if others else (room.contact or room.name)
    room.synced_at = datetime.utcnow()
    db.merge(room)


_pause_summaries_until = 0.0


def summarize_pending(db, limit=MAX_SUMMARIES_PER_CYCLE):
    global _pause_summaries_until
    done = 0
    if time.time() < _pause_summaries_until:
        return 0
    rooms = db.query(Room).filter(Room.message_count > 0).order_by(Room.last_message_at.desc()).all()
    for room in rooms:
        if done >= limit:
            break
        msgs = (db.query(Message).filter(Message.room_id == room.room_id)
                .order_by(Message.created_at.desc()).limit(25).all())
        if not msgs or (msgs[0].story_id == room.summary_story_id
                        and room.summary_version == SUMMARY_VERSION):
            continue
        transcript = "\n".join(
            f"{'IFA (' + config.OWN_NAME + ')' if m.is_own else (m.sender or 'Them')}: {m.text}"
            for m in reversed(msgs))[-6000:]
        try:
            s = summarize_conversation(room.contact or room.name, room.topic, transcript, room.inbox)
        except Exception as e:
            if "rate_limit" in str(e) or "429" in str(e):
                _pause_summaries_until = time.time() + 15 * 60
                print("[dashboard] Groq rate limit reached; pausing AI summaries for 15 minutes")
                break
            print(f"[dashboard] summary failed for {room.room_id}: {str(e)[:200]}")
            continue
        for k in ("stage", "summary", "next_step", "budget", "timeline", "skills", "action_items"):
            setattr(room, k, s.get(k))
        room.summary_version = SUMMARY_VERSION
        room.summary_story_id = msgs[0].story_id
        db.commit()
        done += 1
    return done


_seen = {}          # (tenant, room_id) -> (unread, lastVisited, position)
_cycle = 0
FULL_SYNC_EVERY = 15    # cycles; every cycle is SYNC_INTERVAL_SECONDS
ALWAYS_CHECK_TOP = 3    # newest rooms re-read every cycle


def _changed(tenant, node, pos):
    key = (tenant, node.get("id"))
    sig = (int(node.get("numUnread") or 0), node.get("lastVisitedDateTime"))
    old = _seen.get(key)
    _seen[key] = sig + (pos,)
    return old is None or old[:2] != sig or pos < old[2] or pos < ALWAYS_CHECK_TOP


def sync_once():
    """Quick cycles re-read only conversations that moved or changed (new messages
    push a room to the top of Upwork's list); every FULL_SYNC_EVERY cycles all are re-read."""
    global last_sync_at, _cycle
    if not upwork.is_user_connected():
        return
    full = _cycle % FULL_SYNC_EVERY == 0
    _cycle += 1
    fetched = 0
    for inbox, tenant in config.DASHBOARD_INBOXES:
        try:
            nodes = [e.get("node") or {} for e in
                     upwork.list_rooms(limit=config.SYNC_ROOMS_PER_INBOX, tenant=tenant)
                     .get("roomList", {}).get("edges", [])]
        except Exception as e:
            print(f"[dashboard] could not list {inbox} rooms: {str(e)[:200]}")
            continue
        db = SessionLocal()
        try:
            for pos, node in enumerate(nodes):
                try:
                    changed = _changed(tenant, node, pos)
                    existing = db.get(Room, node.get("id")) if node.get("id") else None
                    if full or changed or existing is None:
                        sync_room(db, inbox, tenant, node)
                        fetched += 1
                    else:
                        existing.unread = int(node.get("numUnread") or 0)
                    db.commit()
                except Exception as e:
                    db.rollback()
                    print(f"[dashboard] {inbox} room {node.get('id')} failed: {str(e)[:200]}")
        finally:
            db.close()
    db = SessionLocal()
    try:
        summarize_pending(db)
    finally:
        db.close()
    last_sync_at = time.time()
    if full:
        print(f"[dashboard] full sync done ({fetched} conversations read)")


def run_dashboard_sync():
    if not config.DASHBOARD_INBOXES:
        print("[dashboard] no inboxes configured; sync disabled")
        return
    print(f"[dashboard] syncing inboxes: {', '.join(n for n, _ in config.DASHBOARD_INBOXES)}")
    while True:
        try:
            sync_once()
        except Exception:
            traceback.print_exc()
        time.sleep(config.SYNC_INTERVAL_SECONDS)
