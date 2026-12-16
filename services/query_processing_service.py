"""
Сервис для обработки запросов пользователей
"""
import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Optional, List, Dict, Any, Callable, Awaitable
from aiogram.types import Message, LinkPreviewOptions
from aiogram.enums import ParseMode

from config import config as app_config
from services.cursor_cli_service import CursorCLIService, CURSOR_QUERY_CANCELLED_MESSAGE
from services.nextcloud_service import NextCloudService
from services.sync_service import SyncService
from utils.db_helpers import get_db
from utils.message_helpers import send_formatted_message, format_file_changes_info, StreamingMessageUpdater
from utils.sync_path_filter import filter_trackable_changes
from utils.constants import MessageRole, ChangeType
from handlers.keyboards import get_active_session_keyboard, get_query_cancel_keyboard
from utils.query_cancel_registry import register_cancel_request, unregister_cancel_request
from utils.terminal_sanitize import strip_terminal_escape_sequences

logger = logging.getLogger(__name__)


def _user_facing_query_error(exc: BaseException) -> str:
    """Краткий текст для Telegram без сырого traceback."""
    if isinstance(exc, asyncio.TimeoutError):
        return (
            "❌ Превышено время ожидания. Попробуйте ещё раз или упростите запрос."
        )
    if isinstance(exc, (ConnectionError, OSError)):
        return (
            "❌ Сетевая или системная ошибка. Проверьте соединение и повторите запрос."
        )
    return "❌ Произошла ошибка при обработке запроса. Попробуйте позже."


async def _vault_user_for_session(db: Any, session_id: int) -> Optional[Dict[str, Any]]:
    """App user that owns the session, when the session is tied to a login."""
    session = await db.get_session(session_id)
    if not session or not session.get("user_id"):
        return None
    user = await db.get_user_by_id(int(session["user_id"]))
    if user and user.get("login"):
        return user
    return None


def _cursor_service_for_user(
    owner: "QueryProcessingService",
    vault_user: Optional[Dict[str, Any]],
) -> CursorCLIService:
    if vault_user is None:
        return owner._get_cursor_service()
    from kb_app_api.vault_paths import absolute_vault_root

    isolation = str(vault_user.get("cursor_isolation") or "strict")
    return CursorCLIService(
        kb_path=absolute_vault_root(vault_user),
        cursor_isolation=isolation,
    )


def _format_query_elapsed(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} с"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m} мин {s} с"
    h, m2 = divmod(m, 60)
    return f"{h} ч {m2} мин"


def _make_throttled_activity_callback(
    *,
    edit_status: Callable[[str], Awaitable[None]],
    throttle_sec: int,
    session_suffix: str = "",
) -> Callable[[str], Awaitable[None]]:
    """Edit Telegram status with the latest Cursor tool label (rate-limited)."""
    last_edit = 0.0

    async def on_activity(label: str) -> None:
        nonlocal last_edit
        text = (label or "").strip()
        if not text:
            return
        now = time.time()
        if now - last_edit < throttle_sec:
            return
        last_edit = now
        line = f"⏳ {text}{session_suffix}"
        try:
            await edit_status(line)
        except Exception:
            pass

    return on_activity


async def _run_query_status_timer(
    typing_message: Message,
    stop: asyncio.Event,
    interval_sec: int,
    reply_markup,
    stream_phase: Optional[asyncio.Event] = None,
    session_suffix: str = "",
) -> None:
    """
    Обновляет текст статуса с прошедшим временем, пока stop не установлен.
    Если stream_phase установлен (первый непустой чанк стрима) — текст «Получаю ответ...».
    """
    start = time.time()
    try:
        while not stop.is_set():
            await asyncio.sleep(interval_sec)
            if stop.is_set():
                break
            elapsed = int(time.time() - start)
            label = _format_query_elapsed(elapsed)
            streaming = stream_phase is not None and stream_phase.is_set()
            head = "⏳ Получаю ответ..." if streaming else "⏳ Обрабатываю запрос..."
            line = f"{head}{session_suffix} ({label})"
            try:
                await typing_message.edit_text(
                    line,
                    reply_markup=reply_markup,
                )
            except Exception:
                pass
    except asyncio.CancelledError:
        raise


async def _stop_query_progress_timer(
    timer_stop: asyncio.Event,
    timer_task: Optional[asyncio.Task],
) -> None:
    """Остановить фоновый таймер статуса до любых долгих шагов (синк, уведомления)."""
    timer_stop.set()
    if timer_task is not None and not timer_task.done():
        timer_task.cancel()
        try:
            await timer_task
        except asyncio.CancelledError:
            pass


# Параллельные запросы: у пользователя может быть несколько долгих process_query подряд
# (разные сообщения / сессии). Каждый вызов привязан к своему message и своему typing_message;
# в статусе показываем номер сессии, чтобы отличать ответы.


class QueryProcessingService:
    """Сервис для обработки запросов пользователей через Cursor CLI"""
    
    def __init__(self):
        """Инициализация сервиса"""
        self._db = None
        self._sync_service = None
        self._cursor_service = None
        self._nextcloud_service = None
    
    async def _get_db(self):
        """Получить экземпляр БД (lazy loading)"""
        if self._db is None:
            self._db = await get_db()
        return self._db
    
    def _get_sync_service(self) -> SyncService:
        """Получить экземпляр SyncService"""
        if self._sync_service is None:
            self._sync_service = SyncService()
        return self._sync_service
    
    def _get_cursor_service(self) -> CursorCLIService:
        """Получить экземпляр CursorCLIService"""
        if self._cursor_service is None:
            self._cursor_service = CursorCLIService()
        return self._cursor_service
    
    def _get_nextcloud_service(self) -> NextCloudService:
        """Получить экземпляр NextCloudService"""
        if self._nextcloud_service is None:
            self._nextcloud_service = NextCloudService()
        return self._nextcloud_service
    
    async def process_query(
        self,
        query: str,
        session_id: int,
        message: Message,
        attached_files: Optional[List[Path]] = None,
        save_user_message: bool = True
    ) -> tuple[str, List[Dict[str, Any]]]:
        """
        Обработать запрос через Cursor CLI
        
        Args:
            query: Текст запроса
            session_id: ID сессии
            message: Объект сообщения Telegram для отправки ответов
            attached_files: Список путей к прикрепленным файлам (опционально)
            save_user_message: Сохранять ли сообщение пользователя в БД (по умолчанию True)
        
        Returns:
            tuple[str, List[Dict]]: (ответ, список изменений файлов)
        """
        db = await self._get_db()
        vault_user = await _vault_user_for_session(db, session_id)
        
        # Получить историю сообщений сессии для контекста
        # Если save_user_message=False, сообщение уже сохранено ранее
        session_messages = await db.get_session_messages(session_id)
        logger.debug(f"Загружена история сессии: {len(session_messages)} сообщений")
        
        user_id = message.from_user.id if message.from_user else 0
        request_id, cancel_event = register_cancel_request(user_id)
        progress_keyboard = get_query_cancel_keyboard(request_id)
        timer_stop = asyncio.Event()
        timer_interval = app_config.QUERY_PROGRESS_TIMER_INTERVAL
        timer_task = None
        stream_phase = asyncio.Event() if app_config.STREAMING_ENABLED else None
        session_suffix = f" · #{session_id}"
        typing_message = await message.answer(
            f"⏳ Обрабатываю запрос{session_suffix}... (0 с)",
            reply_markup=progress_keyboard,
        )
        timer_task = asyncio.create_task(
            _run_query_status_timer(
                typing_message,
                timer_stop,
                timer_interval,
                progress_keyboard,
                stream_phase=stream_phase,
                session_suffix=session_suffix,
            )
        )
        
        start_time = time.time()
        updater = None
        
        try:
            # Проверить актуальность базы знаний (быстрая синхронизация из NextCloud)
            if vault_user is not None:
                from kb_app_api.storage.union import ensure_union_layout, pull_bindings

                await ensure_union_layout(vault_user)
                await pull_bindings(vault_user)
                sync_service = None
            else:
                sync_service = self._get_sync_service()
            sync_updated = False
            
            sync_start = time.time()
            if sync_service is not None and sync_service.enabled:
                try:
                    async def notify_sync(msg: str, is_important: bool = False):
                        """Callback для уведомлений о синхронизации"""
                        if is_important or "Синхронизирую" in msg:
                            try:
                                await typing_message.edit_text(
                                    f"⏳ {msg}",
                                    reply_markup=progress_keyboard,
                                )
                            except Exception:
                                pass
                    
                    sync_service.set_notify_callback(notify_sync)
                    
                    if app_config.AUTO_SYNC:
                        sync_updated = await sync_service.sync_from_nextcloud(show_notification=True)
                except Exception as e:
                    logger.warning(f"Ошибка при проверке синхронизации: {e}")
            
            sync_time = time.time() - sync_start
            if sync_time > 1.0:
                logger.info(f"⏱️ Синхронизация заняла: {sync_time:.2f}с")
            
            # Инициализировать сервис Cursor CLI
            cursor_start = time.time()
            cursor_service = _cursor_service_for_user(self, vault_user)
            
            # Получить cursor_chat_id из сессии
            session_data = await db.get_session(session_id)
            cursor_chat_id = session_data.get("cursor_chat_id") if session_data else None
            
            # Если cursor_chat_id нет (первый запрос в сессии) — создать чат
            if not cursor_chat_id:
                cursor_chat_id = await cursor_service.create_chat()
                if cursor_chat_id:
                    await db.update_session(session_id, cursor_chat_id=cursor_chat_id)
                    logger.info(f"Создан и сохранён cursor_chat_id={cursor_chat_id} для сессии #{session_id}")
                else:
                    logger.warning(f"Не удалось создать чат Cursor CLI для сессии #{session_id}, используем fallback")
            
            # Создать StreamingMessageUpdater (если стриминг включён)
            streaming_enabled = app_config.STREAMING_ENABLED
            updater = None
            on_chunk_cb = None
            
            if streaming_enabled:
                updater = StreamingMessageUpdater(
                    message=message,
                    typing_message=typing_message,
                    update_interval=app_config.STREAMING_UPDATE_INTERVAL,
                    min_buffer_size=app_config.STREAMING_MIN_BUFFER,
                    reply_markup=progress_keyboard,
                )

                async def wrapped_on_chunk(chunk: str) -> None:
                    if stream_phase is not None and not stream_phase.is_set() and chunk.strip():
                        stream_phase.set()
                    await updater.on_chunk(chunk)

                on_chunk_cb = wrapped_on_chunk

            async def edit_typing_status(line: str) -> None:
                await typing_message.edit_text(line, reply_markup=progress_keyboard)

            on_activity_cb = _make_throttled_activity_callback(
                edit_status=edit_typing_status,
                throttle_sec=timer_interval,
                session_suffix=session_suffix,
            )
            
            # Обработать запрос через Cursor CLI
            from kb_app_api.client_metadata import build_agent_context

            agent_context = build_agent_context(
                channel="telegram",
                user_id=int(vault_user["id"]) if vault_user is not None else user_id,
                session_id=session_id,
            )

            response, changes = await cursor_service.process_query(
                query=query,
                session_id=session_id,
                session_messages=session_messages,
                attached_files=attached_files,
                cursor_chat_id=cursor_chat_id,
                on_chunk=on_chunk_cb,
                on_activity=on_activity_cb,
                cancel_event=cancel_event,
                channel="telegram",
                agent_context=agent_context,
            )
            
            # Если --resume вернул ошибку, пробуем fallback без cursor_chat_id
            if cursor_chat_id and response.startswith("❌") and "код: 1" in response:
                logger.warning(f"--resume не сработал для chatId={cursor_chat_id}, fallback на ручную историю")
                # Обнулить cursor_chat_id в БД
                await db.update_session(session_id, cursor_chat_id="")
                
                # Сбросить updater для повторного запроса
                if streaming_enabled:
                    updater = StreamingMessageUpdater(
                        message=message,
                        typing_message=typing_message,
                        update_interval=app_config.STREAMING_UPDATE_INTERVAL,
                        min_buffer_size=app_config.STREAMING_MIN_BUFFER,
                        reply_markup=progress_keyboard,
                    )

                    async def wrapped_on_chunk_fb(chunk: str) -> None:
                        if stream_phase is not None and not stream_phase.is_set() and chunk.strip():
                            stream_phase.set()
                        await updater.on_chunk(chunk)

                    on_chunk_cb = wrapped_on_chunk_fb
                
                # Повторить запрос без --resume (с ручной передачей истории)
                response, changes = await cursor_service.process_query(
                    query=query,
                    session_id=session_id,
                    session_messages=session_messages,
                    attached_files=attached_files,
                    cursor_chat_id=None,
                    on_chunk=on_chunk_cb,
                    on_activity=on_activity_cb,
                    cancel_event=cancel_event,
                    channel="telegram",
                    agent_context=agent_context,
                )
            
            cursor_time = time.time() - cursor_start
            logger.info(f"⏱️ Cursor CLI обработка заняла: {cursor_time:.2f}с")
            
            if response.strip() == CURSOR_QUERY_CANCELLED_MESSAGE.strip():
                try:
                    await typing_message.edit_text(CURSOR_QUERY_CANCELLED_MESSAGE, reply_markup=None)
                except Exception:
                    try:
                        await typing_message.delete()
                    except Exception:
                        pass
                    await message.answer(CURSOR_QUERY_CANCELLED_MESSAGE)
            elif updater and updater.full_text.strip():
                await updater.finalize()
            else:
                try:
                    await typing_message.delete()
                except Exception:
                    pass
                await send_formatted_message(message, response)

            # До синка и уведомлений об файлах — иначе таймер перезапишет финальный ответ
            await _stop_query_progress_timer(timer_stop, timer_task)
            
            # Сохранить сообщение пользователя в сессию (ПОСЛЕ обработки, чтобы избежать дублирования в контексте)
            if save_user_message:
                await db.add_message(session_id, str(MessageRole.USER), query)
            
            # Сохранить ответ ассистента в сессию
            await db.add_message(session_id, str(MessageRole.ASSISTANT), strip_terminal_escape_sequences(response))

            try:
                from services.session_title_service import SessionTitleService

                await SessionTitleService().maybe_set_title_after_first_reply(
                    db,
                    session_id,
                    user_query=query,
                    assistant_reply=strip_terminal_escape_sequences(response),
                )
            except Exception as title_exc:
                logger.warning(
                    "session auto-title failed (session_id=%s): %s",
                    session_id,
                    title_exc,
                    exc_info=True,
                )
            
            # Обработать изменения файлов
            await self.handle_file_changes(
                session_id, changes, message, api_user=vault_user
            )
            
            total_time = time.time() - start_time
            logger.info(f"✅ Запрос обработан успешно за {total_time:.2f}с")
            
            return response, changes
            
        except Exception as e:
            # При ошибке: финализировать стриминг или удалить typing_message
            try:
                if updater and updater.full_text.strip():
                    await updater.finalize()
                else:
                    await typing_message.delete()
            except Exception:
                pass
            await _stop_query_progress_timer(timer_stop, timer_task)
            
            logger.error(f"Ошибка при обработке запроса: {e}", exc_info=True)
            error_msg = _user_facing_query_error(e)
            try:
                await message.answer(error_msg)
            except Exception:
                pass
            
            raise
        finally:
            # На случай если таймер ещё не остановили (ранний выход / исключение до успешного пути)
            await _stop_query_progress_timer(timer_stop, timer_task)
            unregister_cancel_request(request_id)
    
    async def _apply_file_changes_storage(
        self,
        session_id: int,
        changes: List[Dict[str, Any]],
        *,
        api_user: Optional[Dict[str, Any]] = None,
    ) -> Optional[str]:
        """
        Залогировать изменения в БД, Health hook, синхронизация с Nextcloud.
        Возвращает HTML-текст для уведомления или None, если changes пуст.

        api_user: KB App user → per-user WebDAV (App Password + vault).
        None → legacy bot SyncService (Telegram shared KB).
        """
        if not changes:
            return None

        changes = filter_trackable_changes(changes, app_config.SYNC_EXCLUDE_PATTERNS)
        if not changes:
            return None

        db = await self._get_db()
        if api_user is not None:
            from kb_app_api.vault_paths import changes_to_vault_relative

            sync_payload = changes_to_vault_relative(api_user, changes)
            sync_service = None
        else:
            sync_service = self._get_sync_service()
            sync_payload = changes

        from utils.file_helpers import sanitize_file_change_text

        for change in changes:
            path = change.get("path", "") or ""
            await db.log_file_change(
                session_id=session_id,
                file_path=path,
                change_type=change.get("type", str(ChangeType.MODIFIED)),
                old_content=sanitize_file_change_text(path, change.get("old_content")),
                new_content=sanitize_file_change_text(path, change.get("new_content")),
            )

        try:
            from utils.health_linking_hook import maybe_link_health_for_kb_changes
            from kb_app_api.vault_paths import absolute_vault_root

            health_root = (
                absolute_vault_root(api_user)
                if api_user is not None
                else app_config.LOCAL_KB_PATH
            )
            maybe_link_health_for_kb_changes(health_root, changes)
        except Exception as e:
            logger.warning("Health link Path 2 (handle_file_changes): %s", e, exc_info=True)

        try:
            from kb_app_api.boards.invalidate import invalidate_boards_for_paths

            paths = [str(c.get("path") or "") for c in changes]
            await invalidate_boards_for_paths(paths)
        except Exception as e:
            logger.warning("Boards invalidate after file changes: %s", e, exc_info=True)

        if api_user is not None:
            from kb_app_api.storage.union import sync_routed_changes

            sync_success = await sync_routed_changes(api_user, sync_payload)
        else:
            sync_success = await sync_service.sync_changes(sync_payload)

        # Auto links after Cursor edits were for Telegram WebView (public OCS shares).
        # KB App opens files via /api/files/open-link (auth) or optional /share-link on demand.
        # Never mint public shares on the file-change path — even if NEXTCLOUD_LINK_MODE=share.
        file_urls: Optional[Dict[str, str]] = None
        configured_mode = getattr(app_config, "NEXTCLOUD_LINK_MODE", "disabled")
        link_mode = "disabled"

        if (
            api_user is None
            and configured_mode == "direct"
            and sync_success
        ):
            # Legacy bot-only: optional authenticated web URLs in Telegram notify (no OCS share).
            nc_service = self._get_nextcloud_service()
            if nc_service and nc_service.enabled:
                file_urls = {}

                async def get_link_for_change(change: Dict[str, Any]) -> tuple[str, Optional[str]]:
                    display_path = change.get("path", "")
                    try:
                        url = await nc_service.get_file_link(display_path)
                        return display_path, url
                    except Exception as e:
                        logger.debug("Не удалось получить ссылку для %s: %s", display_path, e)
                        return display_path, None

                results = await asyncio.gather(
                    *[get_link_for_change(ch) for ch in changes],
                    return_exceptions=True,
                )

                for result in results:
                    if isinstance(result, tuple) and result[1]:
                        file_urls[result[0]] = result[1]

                if file_urls:
                    link_mode = "direct"
                else:
                    file_urls = None
        elif configured_mode == "share":
            logger.info(
                "Skipping auto public NC share links on file changes "
                "(legacy Telegram; use /api/files/share-link if needed)"
            )

        return format_file_changes_info(
            changes, sync_success, file_urls=file_urls, link_mode=link_mode
        )

    async def handle_file_changes_for_api(
        self,
        session_id: int,
        changes: List[Dict[str, Any]],
        *,
        kb_path: Optional[Path] = None,
        api_user: Optional[Dict[str, Any]] = None,
    ) -> None:
        """То же хранилище, что и для Telegram, без отправки в чат."""
        if kb_path is not None:
            from kb_app_api.vault_paths import localize_file_changes

            changes = localize_file_changes(changes, kb_path)
        changes_info = await self._apply_file_changes_storage(
            session_id, changes, api_user=api_user
        )
        if changes_info:
            plain = re.sub(r"<[^>]+>", "", changes_info)
            logger.info("KB App API: изменения файлов\n%s", plain[:4000])

    async def process_query_for_api(
        self,
        query: str,
        session_id: int,
        telegram_user_id: int,
        *,
        use_knowledge_base: bool = True,
        attached_files: Optional[List[Path]] = None,
        save_user_message: bool = True,
        on_chunk: Optional[Callable[[str], Awaitable[None]]] = None,
        on_activity: Optional[Callable[[str], Awaitable[None]]] = None,
        allow_structured_ui: bool = False,
        kb_path: Optional[Path] = None,
        agent_context: Optional[Dict[str, str]] = None,
        kb_user_id: Optional[int] = None,
    ) -> tuple[str, List[Dict[str, Any]]]:
        """
        Обработка запроса для KB App API без Telegram UI (тот же Cursor CLI и синк, что у бота).

        При use_knowledge_base=False — без Cursor и без начального sync: короткий ответ в чате.
        При allow_structured_ui — после ответа может быть прикреплён structured_ui (если env включён).
        kb_path — cwd Cursor (per-user vault). Isolation strict|host gates soft-jail only.
        agent_context: optional KB_* env overlay from iOS headers / query job.
        kb_user_id: internal users.id when known (preferred for KB_USER_ID).
        """
        db = await self._get_db()
        session_messages = await db.get_session_messages(session_id)
        agent_kb = Path(kb_path) if kb_path is not None else Path(app_config.LOCAL_KB_PATH)

        api_user: Optional[Dict[str, Any]] = None
        session_meta = await db.get_session(session_id)
        if session_meta and session_meta.get("user_id"):
            api_user = await db.get_user_by_id(int(session_meta["user_id"]))
            if api_user and not api_user.get("login"):
                api_user = None
        isolation = (
            (api_user.get("cursor_isolation") or "strict")
            if api_user
            else "strict"
        )

        if not use_knowledge_base:
            if save_user_message:
                await db.add_message(session_id, str(MessageRole.USER), query)
            reply = f"(Режим без базы знаний) {query}"
            if len(reply) > 10000:
                reply = reply[:10000] + "…"
            assistant_msg = await db.add_message(session_id, str(MessageRole.ASSISTANT), reply)
            from kb_app_api.push_dispatch import deliver_chat_reply_push

            await deliver_chat_reply_push(
                session_id=session_id,
                message_id=int(assistant_msg["id"]),
                reply_text=reply,
            )
            return reply, []

        request_id, cancel_event = register_cancel_request(telegram_user_id)
        timer_stop = asyncio.Event()
        timer_task: Optional[asyncio.Task] = None

        try:
            # SSE: persist user text before sync/Cursor so GET messages shows it if the stream drops.
            if save_user_message and on_chunk is not None:
                await db.add_message(session_id, str(MessageRole.USER), query)
                save_user_message = False

            sync_start = time.time()
            if api_user is not None:
                from kb_app_api.storage.union import ensure_union_layout, pull_bindings

                try:
                    await ensure_union_layout(api_user)
                    await pull_bindings(api_user)
                except Exception as e:
                    logger.warning("Ошибка при синхронизации (KB App API): %s", e)
                sync_service = None
            else:
                sync_service = self._get_sync_service()
            if sync_service is not None and sync_service.enabled:
                try:
                    async def notify_sync(msg: str, is_important: bool = False) -> None:
                        logger.debug("KB App API sync: %s", msg)

                    sync_service.set_notify_callback(notify_sync)

                    if app_config.AUTO_SYNC:
                        await sync_service.sync_from_nextcloud(show_notification=True)
                except Exception as e:
                    logger.warning("Ошибка при синхронизации (KB App API): %s", e)

            if time.time() - sync_start > 1.0:
                logger.info("KB App API: синхронизация заняла %.2fс", time.time() - sync_start)

            cursor_start = time.time()
            # Per-request CursorCLIService so cwd follows the user's vault.
            cursor_service = (
                CursorCLIService(kb_path=agent_kb, cursor_isolation=str(isolation))
                if kb_path is not None
                else self._get_cursor_service()
            )
            session_data = await db.get_session(session_id)
            cursor_chat_id = session_data.get("cursor_chat_id") if session_data else None

            if not cursor_chat_id:
                cursor_chat_id = await cursor_service.create_chat()
                if cursor_chat_id:
                    await db.update_session(session_id, cursor_chat_id=cursor_chat_id)
                    logger.info("Создан cursor_chat_id=%s для сессии #%s (KB App API)", cursor_chat_id, session_id)
                else:
                    logger.warning("Не удалось создать чат Cursor CLI для сессии #%s (KB App API)", session_id)

            streaming_enabled = app_config.STREAMING_ENABLED
            on_chunk_cb = on_chunk if streaming_enabled and on_chunk else None

            from kb_app_api.client_metadata import build_agent_context

            resolved_user = kb_user_id
            if resolved_user is None and api_user is not None:
                resolved_user = int(api_user["id"])
            if resolved_user is None:
                resolved_user = telegram_user_id
            resolved_context = build_agent_context(
                channel="app",
                user_id=resolved_user,
                session_id=session_id,
                extra=agent_context,
            )
            # Pipeline flag wins so the agent always sees Interactive UI on/off.
            resolved_context["KB_STRUCTURED_UI"] = "1" if allow_structured_ui else "0"

            response, changes = await cursor_service.process_query(
                query=query,
                session_id=session_id,
                session_messages=session_messages,
                attached_files=attached_files,
                cursor_chat_id=cursor_chat_id,
                on_chunk=on_chunk_cb,
                on_activity=on_activity,
                cancel_event=cancel_event,
                channel="app",
                agent_context=resolved_context,
            )

            if cursor_chat_id and response.startswith("❌") and "код: 1" in response:
                logger.warning("--resume не сработал для chatId=%s (KB App API), fallback без resume", cursor_chat_id)
                await db.update_session(session_id, cursor_chat_id="")
                on_chunk_fb = on_chunk if streaming_enabled and on_chunk else None
                response, changes = await cursor_service.process_query(
                    query=query,
                    session_id=session_id,
                    session_messages=session_messages,
                    attached_files=attached_files,
                    cursor_chat_id=None,
                    on_chunk=on_chunk_fb,
                    on_activity=on_activity,
                    cancel_event=cancel_event,
                    channel="app",
                    agent_context=resolved_context,
                )

            logger.info("KB App API: Cursor CLI за %.2fс cwd=%s", time.time() - cursor_start, agent_kb)

            await _stop_query_progress_timer(timer_stop, timer_task)

            if save_user_message:
                await db.add_message(session_id, str(MessageRole.USER), query)

            raw_reply = strip_terminal_escape_sequences(response)
            from kb_app_api.rich_replies import apply_rich_reply, parse_kb_rich_v1

            parsed_rich = parse_kb_rich_v1(raw_reply)
            clean_reply = parsed_rich.content
            assistant_msg = await db.add_message(
                session_id,
                str(MessageRole.ASSISTANT),
                clean_reply,
            )

            try:
                from services.session_title_service import SessionTitleService

                await SessionTitleService().maybe_set_title_after_first_reply(
                    db,
                    session_id,
                    user_query=query,
                    assistant_reply=clean_reply,
                )
            except Exception as title_exc:
                logger.warning(
                    "session auto-title failed (session_id=%s): %s",
                    session_id,
                    title_exc,
                    exc_info=True,
                )

            if parsed_rich.had_trailer and allow_structured_ui:
                try:
                    rich_stats = await apply_rich_reply(
                        db=db,
                        session_id=session_id,
                        message_id=int(assistant_msg["id"]),
                        kb_root=agent_kb,
                        parsed=parsed_rich,
                        apply_structured_ui=True,
                    )
                    logger.info(
                        "kb-rich-v1 applied session=%s message=%s attachments=%s sui=%s errors=%s",
                        session_id,
                        assistant_msg["id"],
                        rich_stats.get("attachments"),
                        rich_stats.get("structured_ui"),
                        len(rich_stats.get("errors") or []),
                    )
                except Exception as rich_exc:
                    logger.warning(
                        "kb-rich-v1 apply failed (session_id=%s): %s",
                        session_id,
                        rich_exc,
                        exc_info=True,
                    )
            elif parsed_rich.had_trailer:
                logger.info(
                    "kb-rich-v1 stripped (Interactive UI off) session=%s message=%s",
                    session_id,
                    assistant_msg["id"],
                )

            # Legacy choice buttons only when Interactive UI is on and agent did not
            # emit a kb-rich-v1 trailer (artifacts / explicit SUI take precedence).
            if allow_structured_ui and not parsed_rich.had_trailer:
                try:
                    from kb_app_api.structured_ui.reply_suggest import attach_structured_ui_if_suggested

                    session_after = await db.get_session_messages(session_id)
                    await attach_structured_ui_if_suggested(
                        db=db,
                        message_id=int(assistant_msg["id"]),
                        assistant_reply=clean_reply,
                        session_messages=session_after,
                    )
                except Exception as sui_exc:
                    logger.warning(
                        "Structured UI reply attach failed (session_id=%s): %s",
                        session_id,
                        sui_exc,
                    )

            from kb_app_api.push_dispatch import deliver_chat_reply_push

            await deliver_chat_reply_push(
                session_id=session_id,
                message_id=int(assistant_msg["id"]),
                reply_text=clean_reply,
            )

            await self.handle_file_changes_for_api(
                session_id, changes, kb_path=agent_kb, api_user=api_user
            )

            return clean_reply, changes

        except Exception as e:
            await _stop_query_progress_timer(timer_stop, timer_task)
            logger.error("Ошибка при обработке запроса (KB App API): %s", e, exc_info=True)
            error_msg = _user_facing_query_error(e)
            raise RuntimeError(error_msg) from e
        finally:
            await _stop_query_progress_timer(timer_stop, timer_task)
            unregister_cancel_request(request_id)

    async def handle_file_changes(
        self,
        session_id: int,
        changes: List[Dict[str, Any]],
        message: Message,
        *,
        api_user: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Обработать изменения файлов: залогировать, синхронизировать и уведомить пользователя
        
        Args:
            session_id: ID сессии
            changes: Список изменений файлов
            message: Объект сообщения Telegram для отправки уведомлений
        """
        if not changes:
            try:
                await message.answer(
                    "💡 Используйте кнопки ниже для управления сессией.",
                    reply_markup=get_active_session_keyboard()
                )
            except Exception:
                pass
            return

        changes_info = await self._apply_file_changes_storage(
            session_id, changes, api_user=api_user
        )
        if not changes_info:
            return

        session_keyboard = get_active_session_keyboard()

        try:
            await message.answer(
                changes_info,
                parse_mode=ParseMode.HTML,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
                reply_markup=session_keyboard
            )
        except Exception as e:
            logger.warning("Не удалось отправить информацию об изменениях с HTML: %s", e)
            try:
                plain_text = re.sub(r'<[^>]+>', '', changes_info)
                await message.answer(plain_text, reply_markup=session_keyboard)
            except Exception as e2:
                logger.warning("Не удалось отправить информацию об изменениях: %s", e2)

