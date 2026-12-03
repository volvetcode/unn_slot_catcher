"""Entry point for the bot."""

import logging
import sys

from catcher import Catcher

logger = logging.getLogger(__name__)


def main() -> None:
    """Runs the bot."""
    try:
        with Catcher() as bot:
            bot.monitor()
    # pylint: disable-next=broad-exception-caught
    except Exception:
        logger.exception("Fatal error")
        sys.exit(1)


if __name__ == "__main__":
    main()
