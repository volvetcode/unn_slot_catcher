"""Bot core."""

import logging
from datetime import datetime, timedelta
from functools import wraps
from time import sleep
from types import TracebackType
from typing import Any, Self
from zoneinfo import ZoneInfo

from selenium.common.exceptions import NoSuchElementException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from catcher.browser import create_driver
from catcher.config import Settings, get_settings
from catcher.logging_config import configure_logging
from catcher.notifier import Notifier, TelegramNotifier

MOSCOW_TZ = ZoneInfo("Europe/Moscow")


class RetryExhaustedError(RuntimeError):
    """Raised when retries for a function are exhausted, i.e. tried to login too many
    times."""


logger = logging.getLogger(__name__)


class Catcher:
    """Core class for the bot.

    Monitors and Notifies.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        notifier: Notifier | None = None,
    ):
        configure_logging()
        logger.info("Logging configured")

        try:
            logger.info("Loading settings")
            self.settings = settings or get_settings()
        except Exception as e:
            logger.exception("Failed to log setting")
            raise RuntimeError("Couldn't load settings. Check your .env file") from e

        logger.info("setting up...")
        self.driver = create_driver(self.settings)
        self.notifier = notifier or TelegramNotifier(
            token=self.settings.telegram_token,
            chat_id=self.settings.chat_id,
        )
        logger.info("finished setting up")

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        logger.info("quitting")
        self.driver.quit()

    @staticmethod
    def retry(func: Any) -> Any:
        """Retry anything."""

        @wraps(func)
        def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            name = func.__name__.strip("_").title()
            for attempt in range(1, self.settings.retries + 1):
                try:
                    result = func(self, *args, **kwargs)
                    logger.info("%s succeeded on attempt №%d", name, attempt)
                    return result
                except NoSuchElementException, TimeoutException:
                    logger.warning("%s failed. Attempt №%d", name, attempt)
                    sleep(self.settings.retry_delay)

            raise RetryExhaustedError(f"{func.__name__} failed after all retries")

        return wrapper

    @retry
    def _login(self) -> None:
        """Authenticate user."""
        wait = WebDriverWait(self.driver, self.settings.time_to_wait)
        self.driver.get(str(self.settings.base_url))

        sleep(self.settings.action_delay)
        login_input = wait.until(
            EC.visibility_of_element_located((By.ID, "mat-input-0"))
        )
        login_input.send_keys(self.settings.login)

        sleep(self.settings.action_delay)
        password_input = wait.until(
            EC.visibility_of_element_located((By.ID, "mat-input-1"))
        )
        password_input.send_keys(self.settings.password)

        sleep(self.settings.action_delay)
        login_button = wait.until(
            EC.element_to_be_clickable((By.XPATH, "//button[span[text()='ВОЙТИ']]"))
        )
        login_button.click()

        wait.until(
            EC.visibility_of_element_located(
                (
                    By.XPATH,
                    "//h1[contains(text(), 'Форма записи на приём к психологу')]",
                )
            )
        )

    def _refresh(self) -> None:
        self.driver.refresh()
        logger.info("Refreshed the schedule")

    @retry
    def _next_page(self) -> None:
        """Go to next page in calendar."""
        wait = WebDriverWait(self.driver, self.settings.time_to_wait)
        next_week_button = wait.until(
            EC.element_to_be_clickable((By.CLASS_NAME, "week-next"))
        )
        logger.info("Opened the next week page")
        next_week_button.click()

    def _open_schedule_page(self) -> None:
        try:
            self._refresh()
            self._next_page()
        except RetryExhaustedError:
            logger.exception("Couldn't go to the next page")
            self._login()

    def _is_slot_availiable(self, psychologist: str) -> bool:
        """Searches for a slot from a particular psychologist."""
        logger.info("searching for %s", psychologist)
        result = False
        try:
            wait = WebDriverWait(self.driver, self.settings.time_to_wait)
            psychologist_slot = wait.until(
                EC.element_to_be_clickable(
                    (By.XPATH, f"//div[normalize-space(text())='{psychologist}']")
                )
            )

            psychologist_slot.click()
            logger.info("found %s", psychologist)
            result = True
        except TimeoutException:
            # No available slot is the expected/default state.
            pass
        return result

    def _send_report(self, psychologist: str, found_slot: bool) -> None:
        if found_slot:
            found_at = datetime.now(MOSCOW_TZ).strftime("%H:%M:%S")
            message = f"{psychologist} открыла слот в {found_at}. Бегом записываться!"
        else:
            message = f"{psychologist} не открыла слот"
            logger.warning("couldn't find a psychologist")

        self.notifier.send(message)

    def monitor(self) -> None:
        """Main monitoring loop."""
        psychologist = self.settings.psychologists[0]
        time_start = datetime.now(MOSCOW_TZ)
        target_time = time_start + timedelta(hours=self.settings.duration_hours)

        self._login()
        found_slot = False
        while datetime.now(MOSCOW_TZ) < target_time:
            self._open_schedule_page()
            found_slot = self._is_slot_availiable(psychologist)

            if found_slot:
                break

        self._send_report(psychologist, found_slot)

        total_time = datetime.now(MOSCOW_TZ) - time_start
        total_minutes = total_time.total_seconds() / 60
        logger.info(
            "Statistics: runtime=%.1fmins, slot_found=%s for %s",
            total_minutes,
            found_slot,
            psychologist,
        )
