import threading

from .config import config
from .dashboard_sync import run_dashboard_sync
from .poller import run_poller
from .telegram_bot import run_bot
from .upwork_client import upwork
from .web import run_web_server


def main():
    print("=== Upwork Agent Starting ===")
    print(f"Draft delivery mode: {config.DRAFT_DELIVERY}")
    print("Upwork account connected:", upwork.is_user_connected())
    if not config.AGENT_API_KEY:
        print("WARNING: AGENT_API_KEY is not set; the extension and login link are disabled.")

    threading.Thread(target=run_web_server, daemon=True).start()
    threading.Thread(target=run_poller, daemon=True).start()
    if config.DASHBOARD_HOST:
        threading.Thread(target=run_dashboard_sync, daemon=True).start()

    if config.TELEGRAM_BOT_TOKEN:
        run_bot()
    else:
        # Keep the process alive without Telegram.
        threading.Event().wait()


if __name__ == "__main__":
    main()
