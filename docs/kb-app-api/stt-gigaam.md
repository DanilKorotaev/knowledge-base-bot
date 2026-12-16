# STT: Whisper + GigaAM on Mac mini

**Code:** `services/gigaam_service.py`, `services/stt_resolve.py`, `services/transcription_service.py`, `routes/voice.py`, `routes/capabilities.py`, `routes/me.py`

## Overview

Speech-to-text for Telegram bot and KB App can use:

| Provider | Where | Offline |
|----------|--------|---------|
| `whisper` | OpenAI Whisper API | no |
| `gigaam` | Local GigaAM v3 on the API host (Mac mini) | yes (after model download) |
| `auto` | Prefer GigaAM for RU when available, else Whisper | — |

GigaAM is **optional**. Default remains Whisper until `STT_GIGAAM_ENABLED=true` and deps are installed.

## Host env (Mac mini)

```bash
# enable local GigaAM
STT_GIGAAM_ENABLED=true
STT_DEFAULT_PROVIDER=auto          # auto | whisper | gigaam
STT_GIGAAM_BACKEND=auto            # auto | mlx | transformers
STT_GIGAAM_FALLBACK_TO_WHISPER=true
STT_GIGAAM_SKIP_POLISH=true        # e2e already punctuates

# optional
# STT_GIGAAM_MODEL_DIR=/Users/…/Models/GigaAM-v3
# STT_GIGAAM_HF_REVISION=e2e_rnnt
# STT_GIGAAM_MLX_MODEL_TYPE=rnnt
```

Install optional deps on the Mac host venv (MLX). The staging API image is Linux, so it cannot load MLX: that image installs `ffmpeg` and `requirements-gigaam-linux.txt` and must set `STT_GIGAAM_BACKEND=transformers`.

```bash
cd ~/Projects/knowledge-base-bot   # or runtime path
source .venv/bin/activate          # adjust
pip install -r requirements-gigaam.txt
# ffmpeg must be on PATH (Homebrew)
```

Restart `kb-app-api` (and bot if it shares the same STT path).

## API

### Admin default (web admin)

```http
GET  /api/admin/settings
PATCH /api/admin/settings
{"stt_default_provider": "gigaam"}
```

Also returned: `stt` capabilities snapshot. UI: admin-web card «Транскрибация (STT)».

Priority when transcribing for a user:

1. user `stt_provider` if not `auto`
2. else admin `stt_default_provider` (or env `STT_DEFAULT_PROVIDER`)
3. resolve against availability (fallback Whisper if configured)

### Capabilities

```http
GET /api/capabilities/stt
Authorization: Bearer …
```

```json
{
  "providers": [
    {"id": "whisper", "available": true, "offline": false},
    {"id": "gigaam", "available": true, "offline": true, "enabled": true, "backend": "mlx"}
  ],
  "default": "auto",
  "fallback_to_whisper": true
}
```

### User preference (API ready; iOS UI later)

```http
GET /api/me/settings
PATCH /api/me/settings
{"stt_provider": "gigaam"}
```

Values: `auto` | `whisper` | `gigaam`.

### Transcribe response

```http
POST /api/query/voice/transcribe
```

```json
{
  "transcription": "…",
  "stt": {
    "provider": "gigaam",
    "backend": "mlx",
    "duration_ms": 420,
    "language": "ru",
    "requested_provider": "auto"
  }
}
```

If GigaAM fails and fallback is on, `provider` is `whisper` and `fallback_reason` is set.

## Ops checklist

1. `ffmpeg -version`
2. `pip install -r requirements-gigaam.txt`
3. Set env, restart API
4. `GET /api/capabilities/stt` → gigaam `available: true`
5. Short RU clip via app or curl; check `stt.duration_ms`
6. Optional: `PATCH` preference to `gigaam` for yourself
