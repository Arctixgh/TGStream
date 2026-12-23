"""
Automatic bot profile configuration module for TGStream.

This module handles automatic configuration of bot names, bios, descriptions,
and profile pictures on application startup, ensuring consistent branding
across all bots.
"""

import asyncio
import os
from pathlib import Path
from typing import Optional, Tuple

from pyrogram import Client
from pyrogram.errors import FloodWait, BadRequest

from tgstream.helpers.alerts import schedule_log_alert
from tgstream.config import Telegram
from tgstream.helpers.tgstream_client import ClientManager
from tgstream.logger import get_logger
from tgstream.content import BOT_PROFILE

LOGGER = get_logger("tgstream.bot_profile")
_configuration_task: Optional[asyncio.Task] = None


# Asset file paths
ASSETS_DIR = Path(__file__).parent.parent / "assets"
MAIN_BOT_IMAGE = ASSETS_DIR / "main_bot.jpg"
HELPER_BOT_IMAGE = ASSETS_DIR / "helper_bot.jpg"
WORKER_BOT_IMAGE = ASSETS_DIR / "worker_bot.jpg"

# Target profile configurations
TARGET_PROFILES = {
    "main": {
        "name": BOT_PROFILE["main_bot_name"],
        "bio": BOT_PROFILE["main_bot_bio"],
        "description": BOT_PROFILE["main_bot_description"],
        "image_path": MAIN_BOT_IMAGE,
        "client_attr": "bot",
    },
    "helper": {
        "name": BOT_PROFILE["helper_bot_name"],
        "bio": BOT_PROFILE["helper_bot_bio"],
        "description": BOT_PROFILE["helper_bot_description"],
        "image_path": HELPER_BOT_IMAGE,
        "client_attr": "helper",
    },
}


class BotProfileConfigurator:
    """Handles automatic bot profile configuration on startup."""

    def __init__(self):
        self._results = {
            "main": {
                "name_updated": False,
                "bio_updated": False,
                "description_updated": False,
                "photo_updated": False,
                "error": None,
            },
            "helper": {
                "name_updated": False,
                "bio_updated": False,
                "description_updated": False,
                "photo_updated": False,
                "error": None,
            },
            "workers": [],
        }

    def _verify_assets(self) -> bool:
        """Verify that all required asset files exist."""
        missing = []
        for role, config in TARGET_PROFILES.items():
            if not config["image_path"].exists():
                missing.append(f"{role}: {config['image_path']}")
        if not WORKER_BOT_IMAGE.exists():
            missing.append(f"worker: {WORKER_BOT_IMAGE}")

        if missing:
            LOGGER.error(BOT_PROFILE["missing_assets"].format(missing_list=', '.join(missing)))
            return False
        return True

    async def _get_current_profile(
        self, client: Client
    ) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[bool]]:
        """
        Get current bot profile info.
        Returns (current_name, current_bio, current_description, has_photo),
        or Nones on error.
        """
        try:
            current_name = await client.get_bot_name(language_code="")
            current_bio = await client.get_bot_info_short_description(language_code="")
            current_description = await client.get_bot_info_description(language_code="")
            # Check if bot has a profile photo
            has_photo = False
            try:
                photos = await client.get_chat_photos("me", limit=1)
                has_photo = len(photos) > 0
            except Exception:
                pass
            return current_name, current_bio, current_description, has_photo
        except Exception as e:
            LOGGER.warning(BOT_PROFILE["get_profile_failed"].format(username=getattr(client.me, 'username', 'unknown'), error=e))
            return None, None, None, None

    async def _update_bot_name(
        self,
        client: Client,
        target_name: str,
        current_name: Optional[str],
    ) -> Optional[bool]:
        """
        Update bot name if different from target.
        Returns True if updated, False if skipped or failed.
        """
        if current_name == target_name:
            LOGGER.debug(BOT_PROFILE["name_already_correct"].format(username=client.me.username))
            return False  # Skipped - already correct

        try:
            updated = await client.set_bot_name(target_name, language_code="")
            if not updated:
                LOGGER.warning(BOT_PROFILE["telegram_no_confirm_name"].format(username=client.me.username))
                return None
            LOGGER.debug(BOT_PROFILE["name_updated"].format(username=client.me.username, target_name=target_name))
            return True
        except FloodWait as e:
            LOGGER.warning(f"FloodWait updating name for @{client.me.username}: {e.value}s")
            # Don't retry on startup - just log and continue
            return None
        except BadRequest as e:
            LOGGER.warning(f"BadRequest updating name for @{client.me.username}: {e}")
            return None
        except Exception as e:
            LOGGER.error(BOT_PROFILE["name_update_failed"].format(username=client.me.username, error=e))
            return None

    async def _update_bot_description(
        self,
        client: Client,
        target_description: str,
        current_description: Optional[str],
    ) -> Optional[bool]:
        """Update the bot description if it differs from the target."""
        if current_description == target_description:
            LOGGER.debug(BOT_PROFILE["description_already_correct"].format(username=client.me.username))
            return False

        try:
            updated = await client.set_bot_info_description(
                target_description,
                language_code="",
            )
            if not updated:
                LOGGER.warning(BOT_PROFILE["telegram_no_confirm_description"].format(username=client.me.username))
                return None
            LOGGER.debug(BOT_PROFILE["description_updated"].format(username=client.me.username))
            return True
        except FloodWait as e:
            LOGGER.warning(f"FloodWait updating description for @{client.me.username}: {e.value}s")
            return None
        except BadRequest as e:
            LOGGER.warning(f"BadRequest updating description for @{client.me.username}: {e}")
            return None
        except Exception as e:
            LOGGER.error(BOT_PROFILE["description_update_failed"].format(username=client.me.username, error=e))
            return None

    async def _update_bot_bio(
        self,
        client: Client,
        target_bio: str,
        current_bio: Optional[str],
    ) -> Optional[bool]:
        """Update the short profile bio if it differs from the target."""
        if current_bio == target_bio:
            LOGGER.debug(BOT_PROFILE["bio_already_correct"].format(username=client.me.username))
            return False

        try:
            updated = await client.set_bot_info_short_description(
                target_bio,
                language_code="",
            )
            if not updated:
                LOGGER.warning(BOT_PROFILE["telegram_no_confirm_bio"].format(username=client.me.username))
                return None
            LOGGER.debug(BOT_PROFILE["bio_updated"].format(username=client.me.username))
            return True
        except FloodWait as e:
            LOGGER.warning(f"FloodWait updating bio for @{client.me.username}: {e.value}s")
            return None
        except BadRequest as e:
            LOGGER.warning(f"BadRequest updating bio for @{client.me.username}: {e}")
            return None
        except Exception as e:
            LOGGER.error(BOT_PROFILE["bio_update_failed"].format(username=client.me.username, error=e))
            return None

    async def _update_bot_photo(
        self,
        client: Client,
        image_path: Path,
        has_photo: Optional[bool],
    ) -> Optional[bool]:
        """
        Update bot profile photo.
        Returns True if updated, False if skipped or failed.
        """
        if has_photo:
            LOGGER.debug(BOT_PROFILE["photo_already_exists"].format(username=client.me.username))
            return False  # Skipped - already has photo

        try:
            await client.set_profile_photo(photo=str(image_path))
            LOGGER.debug(BOT_PROFILE["photo_updated"].format(username=client.me.username, image_name=image_path.name))
            return True
        except FloodWait as e:
            LOGGER.warning(f"FloodWait updating photo for @{client.me.username}: {e.value}s")
            return None
        except BadRequest as e:
            LOGGER.warning(f"BadRequest updating photo for @{client.me.username}: {e}")
            return None
        except Exception as e:
            LOGGER.error(BOT_PROFILE["photo_update_failed"].format(username=client.me.username, error=e))
            return None

    async def _configure_single_bot(self, role: str, config: dict) -> dict:
        """Configure a single bot (main or helper)."""
        result = {
            "role": role,
            "name_updated": False,
            "bio_updated": False,
            "description_updated": False,
            "photo_updated": False,
            "error": None,
        }

        client_attr = config["client_attr"]
        client = getattr(ClientManager, client_attr, None)

        if client is None:
            result["error"] = BOT_PROFILE["client_unavailable"]
            LOGGER.error(BOT_PROFILE["client_unavailable"])
            return result

        if not client.me:
            result["error"] = BOT_PROFILE["bot_not_started"]
            LOGGER.error(BOT_PROFILE["bot_not_started"])
            return result

        username = getattr(client.me, "username", "unknown")
        LOGGER.debug(f"Configuring {role} bot @{username}")

        # Get current profile
        current_name, current_bio, current_description, has_photo = await self._get_current_profile(client)

        if current_name is None or current_bio is None or current_description is None:
            result["error"] = BOT_PROFILE["fetch_profile_failed"]
            return result

        outcomes = {
            "name": await self._update_bot_name(client, config["name"], current_name),
            "bio": await self._update_bot_bio(client, config["bio"], current_bio),
            "description": await self._update_bot_description(
                client,
                config["description"],
                current_description,
            ),
            "photo": await self._update_bot_photo(client, config["image_path"], has_photo),
        }
        for field, outcome in outcomes.items():
            result[f"{field}_updated"] = outcome is True
        failed_fields = [field for field, outcome in outcomes.items() if outcome is None]
        if failed_fields:
            result["error"] = f"Failed to update {', '.join(failed_fields)}"

        if any(outcome is True for outcome in outcomes.values()):
            LOGGER.debug(BOT_PROFILE["main_success"].format(role=role, username=username))
        else:
            LOGGER.debug(BOT_PROFILE["main_skipped"].format(role=role, username=username))

        return result

    async def _configure_worker_bots(self) -> list:
        """Configure all worker bots."""
        results = []
        worker_ids = sorted(ClientManager.multi_clients.keys())

        if not worker_ids:
            LOGGER.debug("No worker bots to configure")
            return results

        for worker_id in worker_ids:
            client = ClientManager.multi_clients.get(worker_id)
            if client is None or not client.me:
                results.append({
                    "worker_id": worker_id,
                    "name_updated": False,
                    "bio_updated": False,
                    "description_updated": False,
                    "photo_updated": False,
                    "error": BOT_PROFILE["client_unavailable"],
                })
                continue

            username = getattr(client.me, "username", f"worker_{worker_id}")
            target_name = BOT_PROFILE["worker_bot_name_template"].format(worker_id=worker_id)
            target_bio = BOT_PROFILE["worker_bot_bio"]
            target_description = BOT_PROFILE["worker_bot_description"]

            LOGGER.debug(f"Configuring worker bot #{worker_id} @{username}")

            # Get current profile
            current_name, current_bio, current_description, has_photo = await self._get_current_profile(client)

            if current_name is None or current_bio is None or current_description is None:
                results.append({
                    "worker_id": worker_id,
                    "username": username,
                    "name_updated": False,
                    "bio_updated": False,
                    "description_updated": False,
                    "photo_updated": False,
                    "error": BOT_PROFILE["fetch_profile_failed"],
                })
                continue

            outcomes = {
                "name": await self._update_bot_name(client, target_name, current_name),
                "bio": await self._update_bot_bio(client, target_bio, current_bio),
                "description": await self._update_bot_description(
                    client,
                    target_description,
                    current_description,
                ),
                "photo": await self._update_bot_photo(client, WORKER_BOT_IMAGE, has_photo),
            }
            failed_fields = [field for field, outcome in outcomes.items() if outcome is None]

            result = {
                "worker_id": worker_id,
                "username": username,
                "name_updated": outcomes["name"] is True,
                "bio_updated": outcomes["bio"] is True,
                "description_updated": outcomes["description"] is True,
                "photo_updated": outcomes["photo"] is True,
                "error": f"Failed to update {', '.join(failed_fields)}" if failed_fields else None,
            }
            results.append(result)

            if any(outcome is True for outcome in outcomes.values()):
                LOGGER.debug(BOT_PROFILE["worker_success"].format(worker_id=worker_id, username=username))
            else:
                LOGGER.debug(BOT_PROFILE["worker_skipped"].format(worker_id=worker_id, username=username))

        return results

    async def configure_all(self) -> dict:
        """
        Configure all bot profiles on startup.
        Returns a summary of results.
        """
        LOGGER.debug(BOT_PROFILE["starting"])

        # Verify assets exist
        if not self._verify_assets():
            return {
                "success": False,
                "error": "Missing required asset files",
                "main": self._results["main"],
                "helper": self._results["helper"],
                "workers": self._results["workers"],
            }

        # Configure main bot
        main_result = await self._configure_single_bot("main", TARGET_PROFILES["main"])
        self._results["main"] = main_result

        # Configure helper bot
        helper_result = await self._configure_single_bot("helper", TARGET_PROFILES["helper"])
        self._results["helper"] = helper_result

        # Configure worker bots
        worker_results = await self._configure_worker_bots()
        self._results["workers"] = worker_results

        # Log summary
        self._log_summary()

        return {
            "success": True,
            "main": self._results["main"],
            "helper": self._results["helper"],
            "workers": self._results["workers"],
        }

    def _log_summary(self):
        """Log a summary of profile configuration results."""
        main = self._results["main"]
        helper = self._results["helper"]
        workers = self._results["workers"]

        results = [main, helper, *workers]
        fields = ("name_updated", "bio_updated", "description_updated", "photo_updated")
        updates = sum(
            bool(result.get(field))
            for result in results
            for field in fields
        )
        errors = sum(bool(result.get("error")) for result in results)
        LOGGER.info(
            BOT_PROFILE["sync_complete"].format(bot_count=len(results), updates=updates, errors=errors)
        )

        # Log any errors
        for role, result in [("main", main), ("helper", helper)]:
            if result.get("error"):
                LOGGER.error(BOT_PROFILE["config_error"].format(role=role, error=result['error']))

        for worker in workers:
            if worker.get("error"):
                LOGGER.error(
                    BOT_PROFILE["worker_config_error"].format(
                        worker_id=worker.get('worker_id'),
                        username=worker.get('username', 'unknown'),
                        error=worker['error']
                    )
                )


async def configure_bot_profiles() -> dict:
    """
    Main entry point for bot profile configuration.
    Call this during application startup after all clients are initialized.
    """
    configurator = BotProfileConfigurator()
    return await configurator.configure_all()


async def _run_profile_configuration() -> None:
    try:
        result = await configure_bot_profiles()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        LOGGER.exception(BOT_PROFILE["background_failed"])
        schedule_log_alert(
            BOT_PROFILE["alert_title"],
            [("Error", str(exc)[:500])],
            level="ERROR",
            key="bot_profile_configuration",
        )
        return

    failed_bots = [
        item
        for item in (result.get("main"), result.get("helper"), *result.get("workers", []))
        if isinstance(item, dict) and item.get("error")
    ]
    if not result.get("success") or failed_bots:
        details = [
            (
                "Error",
                str(result.get("error", "One or more bots could not be configured"))[:500],
            ),
            ("Failed bot count", len(failed_bots)),
        ]
        details.extend(
            (
                f"Bot {item.get('username', item.get('role', item.get('worker_id', 'unknown')))}",
                str(item["error"])[:300],
            )
            for item in failed_bots[:5]
        )
        if len(failed_bots) > 5:
            details.append(("Additional failures omitted", len(failed_bots) - 5))
        schedule_log_alert(
            BOT_PROFILE["alert_title"],
            details,
            level="ERROR",
            key="bot_profile_configuration",
        )


def schedule_bot_profile_configuration() -> asyncio.Task:
    """Run profile synchronization in the background without delaying startup."""
    global _configuration_task

    if _configuration_task is None or _configuration_task.done():
        _configuration_task = asyncio.create_task(
            _run_profile_configuration(),
            name="bot-profile-configuration",
        )
    return _configuration_task


async def cancel_bot_profile_configuration() -> None:
    """Stop an in-progress profile sync before its Telegram clients shut down."""
    task = _configuration_task
    if task is None or task.done():
        return

    task.cancel()
    try:
        await asyncio.wait_for(
            asyncio.gather(task, return_exceptions=True),
            timeout=2,
        )
    except asyncio.TimeoutError:
        LOGGER.warning("Timed out waiting for background bot profile sync to stop")