import asyncio
import ast
import inspect
import io
import os
import subprocess
from contextlib import redirect_stdout, redirect_stderr

from pyrogram import Client
from pyrogram.types import Message

from tgstream.content import ADMIN_CONSOLE_TEXT as CONSOLE_TEXT
from tgstream.utils.filter_code import CustomFilters
from tgstream.logger import get_logger
from tgstream.utils.pro import new_task
from tgstream.utils.rich_styles import H, MESSAGE, P, PRE, reply_rich


LOGGER = get_logger("tgstream.handlers.admin_console")
MAX_OUTPUT_CHARS = 3500
MAX_CODE_FILE_BYTES = 256 * 1024
COMMAND_TIMEOUT = 60
_EVAL_NAMESPACES: dict[int, dict] = {}
_EVAL_NAMESPACE_LOCKS: dict[int, asyncio.Lock] = {}


class CodeFileInputError(ValueError):
    pass


def _command_input(message: Message) -> str:
    text = (message.text or message.caption or "").strip()
    if not text:
        return ""
    parts = text.split(maxsplit=1)
    return parts[1].strip() if len(parts) == 2 else ""


def _truncate_output(output: str) -> str:
    output = output or ""
    if len(output) <= MAX_OUTPUT_CHARS:
        return output or CONSOLE_TEXT["no_output"]
    return output[:MAX_OUTPUT_CHARS] + CONSOLE_TEXT["output_truncated"]


def _eval_context(client: Client, message: Message) -> dict:
    return {
        "client": client,
        "bot": client,
        "message": message,
        "user": message.from_user or message.sender_chat,
        "chat": message.chat,
    }


def _eval_session_key(message: Message) -> int:
    return message.chat.id


async def _code_input(client: Client, message: Message) -> str:
    inline_code = _command_input(message)
    if inline_code:
        return inline_code

    file_message = (
        message
        if getattr(message, "document", None) is not None
        else message.reply_to_message
    )
    document = getattr(file_message, "document", None)
    if document is None:
        return ""

    filename = getattr(document, "file_name", "") or ""
    if os.path.splitext(filename)[1].lower() not in {".py", ".txt"}:
        raise CodeFileInputError(CONSOLE_TEXT["file_extension_error"])

    file_size = getattr(document, "file_size", None)
    if file_size is not None and file_size > MAX_CODE_FILE_BYTES:
        raise CodeFileInputError(
            CONSOLE_TEXT["file_size_error"].format(
                limit_kb=MAX_CODE_FILE_BYTES // 1024
            )
        )

    try:
        downloaded = await client.download_media(file_message, in_memory=True)
    except Exception as exc:
        LOGGER.warning(f"Could not download eval code file {filename!r}: {exc}")
        raise CodeFileInputError(
            CONSOLE_TEXT["file_download_error"].format(
                error_type=type(exc).__name__,
                error=exc,
            )
        ) from exc

    if downloaded is None:
        raise CodeFileInputError(CONSOLE_TEXT["file_missing_error"])

    try:
        downloaded.seek(0)
        content = downloaded.read(MAX_CODE_FILE_BYTES + 1)
    except (AttributeError, OSError) as exc:
        raise CodeFileInputError(CONSOLE_TEXT["file_read_error"]) from exc

    if len(content) > MAX_CODE_FILE_BYTES:
        raise CodeFileInputError(
            CONSOLE_TEXT["file_size_error"].format(
                limit_kb=MAX_CODE_FILE_BYTES // 1024
            )
        )

    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CodeFileInputError(CONSOLE_TEXT["file_encoding_error"]) from exc


def _eval_session_lock(key: int) -> asyncio.Lock:
    lock = _EVAL_NAMESPACE_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _EVAL_NAMESPACE_LOCKS[key] = lock
    return lock


def _eval_namespace(client: Client, message: Message) -> dict:
    key = _eval_session_key(message)
    namespace = _EVAL_NAMESPACES.get(key)
    if namespace is None:
        namespace = {
            "__name__": "__main__",
            "__file__": "<exec>",
            **_eval_context(client, message),
        }
        _EVAL_NAMESPACES[key] = namespace
    return namespace


def _clear_eval_namespace(key: int) -> bool:
    return _EVAL_NAMESPACES.pop(key, None) is not None


def _run_shell(command: str) -> str:
    try:
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT,
            cwd=os.getcwd(),
        )
        output = result.stdout
        if result.stderr:
            output += ("\n" if output else "") + result.stderr
        if result.returncode != 0:
            output += ("\n" if output else "") + CONSOLE_TEXT["shell_exit_code"].format(
                code=result.returncode
            )
        return output
    except subprocess.TimeoutExpired:
        return CONSOLE_TEXT["shell_timeout"].format(seconds=COMMAND_TIMEOUT)
    except Exception as exc:
        return CONSOLE_TEXT["execution_error"].format(
            error_type=type(exc).__name__,
            error=exc,
        )


def _run_eval(
    code: str,
    event_loop: asyncio.AbstractEventLoop | None = None,
    namespace: dict | None = None,
) -> str:
    stdout = io.StringIO()
    stderr = io.StringIO()
    if namespace is None:
        namespace = {"__name__": "__tgstream_console__"}
    previous_loop = None

    try:
        if event_loop is not None:
            try:
                previous_loop = asyncio.get_event_loop()
            except RuntimeError:
                pass
            asyncio.set_event_loop(event_loop)

        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                value = eval(code, namespace, namespace)
            except SyntaxError:
                exec(code, namespace, namespace)
                value = None
        captured = stdout.getvalue()
        error = stderr.getvalue()
        if error:
            captured += ("\n" if captured else "") + error
        if value is not None:
            captured += ("\n" if captured else "") + repr(value)
        return captured
    except Exception as exc:
        return CONSOLE_TEXT["eval_error"].format(
            error_type=type(exc).__name__,
            error=exc,
        )
    finally:
        if event_loop is not None:
            asyncio.set_event_loop(previous_loop)


async def _run_async_eval(code: str, namespace: dict | None = None) -> str:
    stdout = io.StringIO()
    stderr = io.StringIO()
    if namespace is None:
        namespace = {"__name__": "__tgstream_async_console__"}
    flags = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT

    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                compiled = compile(code, "<tgstream-aexec>", "eval", flags=flags)
            except SyntaxError:
                compiled = compile(code, "<tgstream-aexec>", "exec", flags=flags)

            value = eval(compiled, namespace, namespace)
            if inspect.isawaitable(value):
                value = await asyncio.wait_for(value, timeout=COMMAND_TIMEOUT)

        captured = stdout.getvalue()
        error = stderr.getvalue()
        if error:
            captured += ("\n" if captured else "") + error
        if value is not None:
            captured += ("\n" if captured else "") + repr(value)
        return captured
    except asyncio.TimeoutError:
        return CONSOLE_TEXT["eval_timeout"].format(seconds=COMMAND_TIMEOUT)
    except Exception as exc:
        return CONSOLE_TEXT["eval_error"].format(
            error_type=type(exc).__name__,
            error=exc,
        )


async def _reply_eval_output(client: Client, message: Message, title: str, output: str):
    output = output or CONSOLE_TEXT["no_output"]
    if len(output) > MAX_OUTPUT_CHARS:
        document = io.BytesIO(output.encode("utf-8"))
        document.name = CONSOLE_TEXT["output_file_name"]
        await client.send_document(
            chat_id=message.chat.id,
            document=document,
            caption=CONSOLE_TEXT["output_file_caption"].format(
                title=title,
                length=len(output),
            ),
            parse_mode=None,
            reply_to_message_id=message.id,
        )
        return

    await reply_rich(
        message,
        MESSAGE(H(title, size=2), PRE(output, language="text")),
    )


@new_task
async def shell_cmd(client: Client, message: Message):
    user = message.from_user or message.sender_chat
    if not user or not CustomFilters.is_owner(user.id):
        return

    command = _command_input(message)
    if not command:
        await reply_rich(
            message,
            MESSAGE(
                H(CONSOLE_TEXT["shell_title"], size=2),
                P(CONSOLE_TEXT["shell_prompt"]),
                PRE(CONSOLE_TEXT["shell_usage"], language="text"),
            ),
        )
        return

    output = await asyncio.to_thread(_run_shell, command)
    await reply_rich(
        message,
        MESSAGE(
            H(CONSOLE_TEXT["shell_output_title"], size=2),
            PRE(_truncate_output(output), language="text"),
        ),
    )


@new_task
async def eval_cmd(client: Client, message: Message):
    user = message.from_user or message.sender_chat
    if not user or not CustomFilters.is_owner(user.id):
        return

    try:
        code = await _code_input(client, message)
    except CodeFileInputError as exc:
        await reply_rich(
            message,
            MESSAGE(H("❌ Invalid Code File", size=2), P(str(exc))),
        )
        return

    if not code:
        await reply_rich(
            message,
            MESSAGE(
                H(CONSOLE_TEXT["eval_title"], size=2),
                P(CONSOLE_TEXT["eval_help"]),
                PRE(CONSOLE_TEXT["eval_examples"], language="text"),
            ),
        )
        return

    key = _eval_session_key(message)
    async with _eval_session_lock(key):
        namespace = _eval_namespace(client, message)
        output = await asyncio.to_thread(
            _run_eval,
            code,
            asyncio.get_running_loop(),
            namespace,
        )
    await _reply_eval_output(
        client,
        message,
        CONSOLE_TEXT["eval_result_title"],
        output,
    )


@new_task
async def aexec_cmd(client: Client, message: Message):
    user = message.from_user or message.sender_chat
    if not user or not CustomFilters.is_owner(user.id):
        return

    try:
        code = await _code_input(client, message)
    except CodeFileInputError as exc:
        await reply_rich(
            message,
            MESSAGE(H("❌ Invalid Code File", size=2), P(str(exc))),
        )
        return

    if not code:
        await reply_rich(
            message,
            MESSAGE(
                H(CONSOLE_TEXT["aexec_title"], size=2),
                P(CONSOLE_TEXT["aexec_help"]),
                PRE(CONSOLE_TEXT["aexec_examples"], language="text"),
            ),
        )
        return

    key = _eval_session_key(message)
    async with _eval_session_lock(key):
        namespace = _eval_namespace(client, message)
        output = await _run_async_eval(code, namespace)
    await _reply_eval_output(
        client,
        message,
        CONSOLE_TEXT["aexec_result_title"],
        output,
    )


@new_task
async def clear_eval_cmd(client: Client, message: Message):
    user = message.from_user or message.sender_chat
    if not user or not CustomFilters.is_owner(user.id):
        return

    key = _eval_session_key(message)
    async with _eval_session_lock(key):
        cleared = _clear_eval_namespace(key)

    status = (
        CONSOLE_TEXT["clear_done"]
        if cleared
        else CONSOLE_TEXT["clear_empty"]
    )
    await reply_rich(
        message,
        MESSAGE(H(CONSOLE_TEXT["clear_title"], size=2), P(status)),
    )
