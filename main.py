import asyncio
import json
import logging
import mimetypes
import os
import re
from urllib.parse import quote

import aiohttp
from telethon import TelegramClient, events
from telethon.tl.types import DocumentAttributeFilename

from config import (
    API_ID, API_HASH, BOT_TOKEN, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET,
    GOOGLE_REFRESH_TOKEN, DRIVE_FOLDER_ID, CHUNK_SIZE, MAX_FILE_SIZE,
    ALLOWED_USER_IDS,
)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("drive-uploader")

TELEGRAM_API = "https://api.telegram.org"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"


def safe_filename(name: str) -> str:
    name = os.path.basename(name or "telegram-file")
    name = re.sub(r"[\x00-\x1f<>:\"/\\\\|?*]", "_", name).strip(" .")
    return name[:180] or "telegram-file"


def get_filename(message) -> str:
    if message.file and message.file.name:
        return safe_filename(message.file.name)
    if message.document:
        for attr in message.document.attributes:
            if isinstance(attr, DocumentAttributeFilename):
                return safe_filename(attr.file_name)
    if message.photo:
        return "telegram-photo.jpg"
    return "telegram-file"


async def telegram_send(session, chat_id: int, text: str):
    url = f"{TELEGRAM_API}/bot{BOT_TOKEN}/sendMessage"
    async with session.post(url, json={
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }) as resp:
        body = await resp.text()
        if resp.status >= 300:
            log.error("Telegram sendMessage failed (%s): %s", resp.status, body[:500])


async def google_access_token(session) -> str:
    data = {
        "client_id": GOOGLE_CLIENT_ID,
        "client_secret": GOOGLE_CLIENT_SECRET,
        "refresh_token": GOOGLE_REFRESH_TOKEN,
        "grant_type": "refresh_token",
    }
    async with session.post(GOOGLE_TOKEN_URL, data=data) as resp:
        payload = await resp.json(content_type=None)
        if resp.status != 200:
            raise RuntimeError(f"Google token refresh failed: {payload}")
        return payload["access_token"]


async def create_drive_upload_session(session, token: str, filename: str, mime: str) -> str:
    metadata = {"name": filename}
    if DRIVE_FOLDER_ID:
        metadata["parents"] = [DRIVE_FOLDER_ID]

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": mime,
    }
    async with session.post(
        f"{DRIVE_UPLOAD}?uploadType=resumable&fields=id,name,webViewLink",
        headers=headers,
        json=metadata,
    ) as resp:
        body = await resp.text()
        if resp.status not in (200, 201):
            raise RuntimeError(f"Could not start Drive upload ({resp.status}): {body[:1000]}")
        location = resp.headers.get("Location")
        if not location:
            raise RuntimeError("Google Drive did not return an upload session URL")
        return location


async def upload_chunk(session, upload_url: str, chunk: bytes, start: int, total: int):
    end = start + len(chunk) - 1
    headers = {
        "Content-Length": str(len(chunk)),
        "Content-Range": f"bytes {start}-{end}/{total}",
    }
    async with session.put(upload_url, headers=headers, data=chunk) as resp:
        body = await resp.text()
        if resp.status in (200, 201):
            return json.loads(body) if body else {}
        if resp.status == 308:
            return None
        raise RuntimeError(f"Drive chunk upload failed ({resp.status}): {body[:1000]}")


async def make_public_link(session, token: str, file_id: str) -> str:
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    async with session.post(
        f"{DRIVE_API}/files/{quote(file_id)}/permissions",
        headers=headers,
        json={"type": "anyone", "role": "reader"},
    ) as resp:
        body = await resp.text()
        if resp.status not in (200, 201):
            raise RuntimeError(f"Could not make Drive file public ({resp.status}): {body[:1000]}")

    async with session.get(
        f"{DRIVE_API}/files/{quote(file_id)}",
        headers={"Authorization": f"Bearer {token}"},
        params={"fields": "id,name,webViewLink"},
    ) as resp:
        payload = await resp.json(content_type=None)
        if resp.status != 200:
            raise RuntimeError(f"Could not get Drive link: {payload}")
        return payload.get("webViewLink") or f"https://drive.google.com/file/d/{file_id}/view"


async def stream_telegram_to_drive(client, message, session, chat_id: int):
    file_size = message.file.size if message.file else None
    if not file_size:
        raise RuntimeError("Could not determine file size for this message")
    if file_size > MAX_FILE_SIZE:
        raise RuntimeError(
            f"File is {file_size / (1024**3):.2f} GiB; configured limit is "
            f"{MAX_FILE_SIZE / (1024**3):.2f} GiB."
        )

    filename = get_filename(message)
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    token = await google_access_token(session)
    upload_url = await create_drive_upload_session(session, token, filename, mime)

    await telegram_send(session, chat_id,
        f"شروع آپلود: {filename}\nحجم: {file_size / (1024**2):.1f} MB")

    buffer = bytearray()
    sent = 0
    result = None

    # Telethon yields chunks from Telegram; only one Drive chunk is buffered in memory.
    async for part in client.iter_download(
        message.media,
        request_size=512 * 1024,
        chunk_size=512 * 1024,
    ):
        buffer.extend(part)
        while len(buffer) >= CHUNK_SIZE:
            chunk = bytes(buffer[:CHUNK_SIZE])
            del buffer[:CHUNK_SIZE]
            result = await upload_chunk(session, upload_url, chunk, sent, file_size)
            sent += len(chunk)
            if sent % (64 * 1024 * 1024) < CHUNK_SIZE:
                log.info("Uploaded %.1f / %.1f MB", sent / 2**20, file_size / 2**20)

    if buffer:
        result = await upload_chunk(session, upload_url, bytes(buffer), sent, file_size)
        sent += len(buffer)

    if sent != file_size:
        raise RuntimeError(f"Telegram stream ended early: received {sent} of {file_size} bytes")
    if not result or not result.get("id"):
        # A final Drive response should include the created file metadata.
        raise RuntimeError("Drive upload ended without a file ID")

    link = await make_public_link(session, token, result["id"])
    await telegram_send(session, chat_id, f"آپلود کامل شد:\n{filename}\n{link}")


async def main():
    client = TelegramClient("telegram_drive_uploader", API_ID, API_HASH)
    await client.start(bot_token=BOT_TOKEN)
    log.info("Telegram MTProto bot is running")

    timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=300)
    connector = aiohttp.TCPConnector(limit=10)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as http:
        @client.on(events.NewMessage(incoming=True))
        async def handler(event):
            message = event.message
            sender_id = event.sender_id
            if ALLOWED_USER_IDS and sender_id not in ALLOWED_USER_IDS:
                await telegram_send(http, event.chat_id, "اجازه استفاده از این ربات را ندارید.")
                return

            if not message.media or not message.file:
                await telegram_send(http, event.chat_id, "یک فایل را برای من فوروارد یا ارسال کن.")
                return

            try:
                await stream_telegram_to_drive(client, message, http, event.chat_id)
            except Exception as exc:
                log.exception("Upload failed")
                # Avoid exposing tokens or internal request headers in chat.
                await telegram_send(http, event.chat_id, f"آپلود ناموفق بود:\n{str(exc)[:700]}")

        await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
