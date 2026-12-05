import threading
import time
import traceback
from datetime import datetime

from .config import config
from .db import Draft, SessionLocal
from .llm import generate_draft
from .telegram_bot import send_draft_notification
from .upwork_client import upwork

# Set after every completed poll cycle; the health endpoint reads it.
last_poll_at = 0.0
# Serializes draft creation so the poller and an extension request
# never draft the same message twice.
_draft_lock = threading.Lock()


def _existing_draft(db, room_id, story_id, client_msg):
    q = db.query(Draft).filter(Draft.room_id == room_id)
    if story_id:
        return q.filter(Draft.story_id == story_id).order_by(Draft.id.desc()).first()
    return q.filter(Draft.client_message == client_msg).order_by(Draft.id.desc()).first()


def _name_key(name):
    """'Anmol Pathak' and 'Anmol P.' both become ('anmol', 'p')."""
    parts = (name or "").replace(".", " ").lower().split()
    if not parts:
        return None
    return (parts[0], parts[-1][0] if len(parts) > 1 else "")


def _is_own(node):
    # Upwork shows names shortened ("Anmol P."), so compare first name and
    # last-name initial.
    theirs = _name_key((node.get("user") or {}).get("name"))
    mine = _name_key(config.OWN_NAME)
    if not theirs or not mine:
        return False
    return theirs[0] == mine[0] and (not theirs[1] or not mine[1] or theirs[1] == mine[1])


def draft_for_room(room_id, room_name=None, notify=True):
    """Return the draft for the latest message in a room, creating it if needed.

    Returns None when there is nothing to reply to.
    """
    stories = upwork.get_room_stories(room_id, limit=30)
    story_edges = stories.get("roomStories", {}).get("edges", [])
    # Keep real messages only: Upwork also returns system events
    # ("X joined the room") that have no text. Newest first.
    messages = [e.get("node") or {} for e in story_edges]
    messages = [n for n in messages if (n.get("message") or "").strip()]
    if not messages:
        return None

    latest = messages[0]
    if _is_own(latest):
        return None  # the last word is already ours; nothing to reply to
    story_id = latest.get("id")
    client_msg = latest["message"].strip()

    with _draft_lock:
        db = SessionLocal()
        try:
            existing = _existing_draft(db, room_id, story_id, client_msg)
            if existing:
                db.expunge(existing)
                return existing

            history_lines = []
            for n in reversed(messages[1:9]):  # previous messages, oldest first
                who = "You" if _is_own(n) else ((n.get("user") or {}).get("name") or "Client")
                history_lines.append(f"{who}: {n['message'].strip()}")
            sender = (latest.get("user") or {}).get("name") or ""
            draft_text = generate_draft(client_msg, "\n".join(history_lines),
                                        sender_name=sender, topic=room_name or "")

            draft = Draft(
                room_id=room_id,
                room_name=room_name,
                story_id=story_id,
                client_message=client_msg,
                draft_text=draft_text,
                status="pending",
            )
            db.add(draft)
            db.commit()
            db.refresh(draft)
            db.expunge(draft)
            print(f"Created draft #{draft.id} for room {room_id}")
        finally:
            db.close()

    if notify:
        send_draft_notification(draft)
    return draft


_waiting_logged = False


def process_new_messages():
    global _waiting_logged
    if not upwork.is_user_connected():
        # Nothing to read until Anmol links his Upwork account.
        if not _waiting_logged:
            print("Waiting for the Upwork account to be linked (open /upwork/login).")
            _waiting_logged = True
        return
    _waiting_logged = False
    print(f"[{datetime.utcnow()}] Polling Upwork rooms...")
    try:
        rooms_data = upwork.list_rooms(limit=15)
        edges = rooms_data.get("roomList", {}).get("edges", [])
    except Exception as e:
        print(f"Failed to list rooms: {e}")
        return

    for edge in edges:
        node = edge.get("node", {})
        if not node.get("numUnread"):
            continue
        room_id = node.get("id")
        room_name = node.get("roomName") or node.get("topic")
        try:
            draft_for_room(room_id, room_name)
        except Exception as e:
            # Not recorded as drafted, so the next poll retries it.
            print(f"Draft failed for room {room_id}: {e}")


def run_poller():
    global last_poll_at
    print("Starting Upwork poller...")
    if not upwork.is_user_connected():
        print("Upwork account not connected yet: open /upwork/login to connect it.")
    while True:
        try:
            process_new_messages()
        except Exception:
            # Never let one bad cycle kill the polling thread.
            print("Poll cycle crashed:")
            traceback.print_exc()
        last_poll_at = time.time()
        time.sleep(config.POLL_INTERVAL_SECONDS)
