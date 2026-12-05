import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    UPWORK_CLIENT_ID = os.getenv("UPWORK_CLIENT_ID")
    UPWORK_CLIENT_SECRET = os.getenv("UPWORK_CLIENT_SECRET")
    UPWORK_TENANT_ID = os.getenv("UPWORK_TENANT_ID") or None

    GROQ_API_KEY = os.getenv("GROQ_API_KEY")
    GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

    # Your own Upwork display name: the agent never drafts a reply to a
    # conversation whose latest message is yours.
    OWN_NAME = (os.getenv("OWN_NAME") or "Anmol Pathak").strip()

    POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "120"))
    DATABASE_PATH = os.getenv("DATABASE_PATH", "data/agent.db")
    TOKEN_PATH = os.getenv("TOKEN_PATH", os.path.join(os.path.dirname(os.getenv("DATABASE_PATH", "data/agent.db")) or ".", "upwork_token.json"))

    # Public HTTPS address of this server, used for the Upwork login callback.
    PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or "").rstrip("/")
    # Callback URL registered on the Upwork API key. Defaults to this server's
    # own callback; set it to the key's existing URL to link without changing
    # the key (the code is then pasted in at /upwork/finish).
    UPWORK_REDIRECT_URI = os.getenv("UPWORK_REDIRECT_URI") or ""
    # Shared secret the Chrome extension sends; also protects the login link.
    AGENT_API_KEY = os.getenv("AGENT_API_KEY") or ""
    HTTP_PORT = int(os.getenv("HTTP_PORT", os.getenv("HEALTH_PORT", "8000")))

    # "extension": drafts are filled into the Upwork chat box by the Chrome
    #   extension and Telegram only notifies.
    # "telegram": drafts are approved and sent from Telegram.
    DRAFT_DELIVERY = (os.getenv("DRAFT_DELIVERY") or "extension").lower()

config = Config()
