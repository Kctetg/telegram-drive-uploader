# Telegram → Google Drive uploader

Python + Telethon (MTProto) + Google Drive resumable uploads. Designed to stream Telegram media to Drive in chunks without writing the entire file to local disk.

## Important limitations

- This project uses a Telegram bot account authenticated through MTProto (`API_ID`, `API_HASH`, `BOT_TOKEN`). Telegram's bot-account access and file-size limits can differ from user accounts and may change. Test with a small file first; 2 GB support is not guaranteed.
- The host must allow long-running processes, outbound connections to Telegram and Google, and enough CPU/network quota. Free hosting plans may sleep or terminate long uploads.
- Google Drive storage quota still applies. The file is shared as `anyone with the link` so the bot can return a public link. Do not use this setting for private files.
- Cloud hosting ephemeral disk is not used for file contents, but the Telegram client session file is created locally. Persistent storage is recommended for stable session handling.
- Google OAuth refresh tokens are secrets. Never commit them to GitHub.

## GitHub files

- `main.py`: bot and streaming upload
- `config.py`: environment configuration
- `Dockerfile`: container definition
- `requirements.txt`: Python dependencies

## 1. Telegram credentials

1. Create a bot with BotFather and copy its token.
2. Get `api_id` and `api_hash` from https://my.telegram.org.
3. Add these as environment variables in the hosting dashboard:
   - `BOT_TOKEN`
   - `API_ID`
   - `API_HASH`

## 2. Google Drive OAuth credentials

This app uses a Google OAuth refresh token (not a service-account key).

1. Create a Google Cloud project.
2. Enable the Google Drive API.
3. Configure the OAuth consent screen.
4. Create an OAuth client ID for a Desktop app.
5. Use Google's OAuth flow to obtain a refresh token with scope:
   `https://www.googleapis.com/auth/drive`
6. Add these environment variables to the hosting dashboard:
   - `GOOGLE_CLIENT_ID`
   - `GOOGLE_CLIENT_SECRET`
   - `GOOGLE_REFRESH_TOKEN`
   - `DRIVE_FOLDER_ID` (optional; destination folder ID)

Do not paste credentials into chat or commit them to the repository.

## 3. Optional configuration

- `ALLOWED_USER_IDS`: comma-separated Telegram numeric user IDs. If empty, anyone who can message the bot can use it.
- `MAX_FILE_SIZE`: maximum accepted size in bytes. Default is 2 GiB.
- `UPLOAD_CHUNK_SIZE`: Drive chunk size in bytes. Must be a multiple of 256 KiB. Default is 8 MiB.
- `LOG_LEVEL`: default `INFO`.

## 4. Deploy

Connect this repository to a Docker-capable host. It should detect the `Dockerfile` and build the image.

Add all required environment variables in the host's secret/environment-variable settings, then deploy.

## 5. Test

1. Start with a small non-sensitive file.
2. Confirm it appears in the intended Drive folder.
3. Confirm the returned link opens as expected.
4. Only then test larger files.

## Security

The bot creates public Drive links. Anyone with the link can view/download the file. Restrict usage with `ALLOWED_USER_IDS` if needed. Keep all API credentials private.
