import asyncio
import hmac
import json
import os
import re
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from openai import AsyncOpenAI

load_dotenv()

app = FastAPI(title="Dad GPT")

PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "https://dad-gpt.onrender.com").rstrip("/")
BANDWIDTH_TOKEN_URL = "https://api.bandwidth.com/api/v1/oauth2/token"
BANDWIDTH_VOICE_API = "https://voice.bandwidth.com/api/v2"

LIVE_SESSION_CONFIG = {
    "model": "gpt-live-1.1",
    "instructions": (
        "You are Dad GPT, an AI voice assistant. Always be honest that you are AI. "
        "Normally be casual, clear, friendly, and concise. Keep spoken replies "
        "natural and usually one or two sentences. Do not use markdown, lists, "
        "or emojis in spoken replies. When the caller discusses swimming, act "
        "like a supportive, focused swim coach: encourage consistency, effort, "
        "good technique, recovery, and competing against their own previous times. "
        "Never encourage training through pain or injury. Do not claim to be a "
        "human, parent, doctor, or emergency service."
    ),
    "audio": {
        "input": {
            "format": {"type": "audio/pcmu"},
            "turn_detection": {
                "type": "server_vad",
                "threshold": 0.5,
                "prefix_padding_ms": 300,
                "silence_duration_ms": 650,
            },
        },
        "output": {"format": {"type": "audio/pcmu"}, "voice": "marin"},
    },
}

_token_cache: dict[str, Any] = {"access_token": None, "expires_at": 0.0}


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise HTTPException(status_code=503, detail=f"Server setting {name} is missing.")
    return value


def safe_provider_error(response: httpx.Response) -> str:
    """Return a bounded provider error while removing likely secrets and phone numbers."""
    raw = response.text[:3000]
    for env_name in (
        "BW_CLIENT_ID", "BW_CLIENT_SECRET", "BW_ACCOUNT_ID", "BW_APPLICATION_ID",
        "BW_PHONE_NUMBER", "DAD_GPT_ALLOWED_TO_NUMBER", "DAD_GPT_CALL_TOKEN",
        "OPENAI_API_KEY",
    ):
        secret = os.getenv(env_name, "").strip()
        if secret:
            raw = raw.replace(secret, "[REDACTED]")
    raw = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[REDACTED]", raw)
    raw = re.sub(r"\+?\d[\d\s().-]{7,}\d", "[PHONE REDACTED]", raw)
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            # Keep the provider's diagnostic fields, but never echo arbitrary nested payloads.
            useful = {
                key: parsed[key]
                for key in ("error", "message", "description", "details", "fieldErrors", "code")
                if key in parsed
            }
            if useful:
                raw = json.dumps(useful, ensure_ascii=False)
    except (json.JSONDecodeError, TypeError):
        pass
    return raw[:1500] or "(Bandwidth returned an empty error body.)"


async def get_bandwidth_token() -> str:
    client_id = required_env("BW_CLIENT_ID")
    client_secret = required_env("BW_CLIENT_SECRET")

    now = asyncio.get_running_loop().time()
    cached = _token_cache.get("access_token")
    if cached and now < float(_token_cache.get("expires_at", 0)) - 30:
        return str(cached)

    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                BANDWIDTH_TOKEN_URL,
                auth=(client_id, client_secret),
                data={"grant_type": "client_credentials"},
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
        response.raise_for_status()
        token_data = response.json()
    except Exception as exc:
        print(f"Bandwidth token request failed: {type(exc).__name__}")
        raise HTTPException(status_code=502, detail="Bandwidth authentication failed.") from exc

    access_token = token_data.get("access_token")
    if not access_token:
        raise HTTPException(status_code=502, detail="Bandwidth did not return an access token.")

    _token_cache["access_token"] = access_token
    _token_cache["expires_at"] = now + int(token_data.get("expires_in", 3600))
    return str(access_token)


@app.get("/")
async def home():
    return {"status": "online", "assistant": "Dad GPT", "phone_provider": "Bandwidth"}


@app.get("/health")
async def health():
    return {"healthy": True, "phone_provider": "Bandwidth"}


@app.post("/call-now")
async def call_now(x_dad_gpt_token: str = Header(default="")):
    """Place one outbound call to the one allowlisted number, never an arbitrary number."""
    expected_token = required_env("DAD_GPT_CALL_TOKEN")
    if not hmac.compare_digest(x_dad_gpt_token, expected_token):
        raise HTTPException(status_code=401, detail="Unauthorized.")

    account_id = required_env("BW_ACCOUNT_ID")
    application_id = required_env("BW_APPLICATION_ID")
    from_number = required_env("BW_PHONE_NUMBER")
    to_number = required_env("DAD_GPT_ALLOWED_TO_NUMBER")

    access_token = await get_bandwidth_token()
    url = f"{BANDWIDTH_VOICE_API}/accounts/{account_id}/calls"
    payload = {
        "from": from_number,
        "to": to_number,
        "applicationId": application_id,
        "answerUrl": f"{PUBLIC_BASE_URL}/bandwidth/answer",
        "answerMethod": "POST",
    }

    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if response.is_error:
            diagnostic = safe_provider_error(response)
            print(f"Bandwidth call creation rejected: HTTP {response.status_code}; provider response: {diagnostic}")
            raise HTTPException(
                status_code=502,
                detail={
                    "message": f"Bandwidth rejected the call request (HTTP {response.status_code}).",
                    "provider_error": diagnostic,
                },
            )
        result = response.json() if response.content else {}
    except HTTPException:
        raise
    except Exception as exc:
        print(f"Bandwidth call request failed: {type(exc).__name__}")
        raise HTTPException(status_code=502, detail="Could not contact Bandwidth.") from exc

    call_id = result.get("callId") or result.get("id") or "accepted"
    print(f"Bandwidth outbound call request accepted. Call ID: {call_id}")
    return {"status": "call_started", "call_id": call_id}


@app.post("/bandwidth/answer")
async def bandwidth_answer():
    """Bandwidth fetches this BXML after the callee answers."""
    host = PUBLIC_BASE_URL.removeprefix("https://").removeprefix("http://")
    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <StartStream name="dad_gpt" mode="bidirectional" tracks="inbound" destination="wss://{host}/bandwidth/stream" />
  <StopStream name="dad_gpt" wait="true" />
</Response>'''
    return Response(content=xml, media_type="application/xml")

@app.websocket("/bandwidth/stream")
async def bandwidth_stream(websocket: WebSocket):
    await websocket.accept()
    print("Bandwidth media WebSocket connected")

    if not os.getenv("OPENAI_API_KEY"):
        await websocket.close(code=1011, reason="OpenAI is not configured")
        return

    openai_client = AsyncOpenAI()
    try:
        async with openai_client.live.connect() as live:
            await live.session.start(session=LIVE_SESSION_CONFIG, event_id="dad_gpt_start")
            session_ready = asyncio.Event()

            async def send_openai_audio_to_bandwidth():
                async for event in live:
                    event_type = getattr(event, "type", "")
                    if event_type == "session.started":
                        session_ready.set()
                        print("GPT-Live session started")
                    elif event_type == "session.output_audio.delta":
                        await websocket.send_json({
                            "eventType": "playAudio",
                            "media": {"contentType": "audio/pcmu", "payload": event.delta},
                        })
                    elif event_type == "session.input_audio.speech_started":
                        await websocket.send_json({"eventType": "clear"})
                    elif event_type == "error":
                        print("GPT-Live returned an error event")

            openai_reader = asyncio.create_task(send_openai_audio_to_bandwidth())
            try:
                await asyncio.wait_for(session_ready.wait(), timeout=20)
                while True:
                    message = await websocket.receive_json()
                    event_type = message.get("eventType")
                    if event_type == "media":
                        payload = message.get("payload")
                        if payload:
                            await live.session.input_audio.append(audio=payload)
                    elif event_type == "stop":
                        break
                    elif event_type == "start":
                        print("Bandwidth media stream started")
            finally:
                openai_reader.cancel()
                await asyncio.gather(openai_reader, return_exceptions=True)
    except WebSocketDisconnect:
        print("Bandwidth media WebSocket disconnected")
        except Exception as exc:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", "unknown")
        body = getattr(response, "body", "No response body")

        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")

        body = str(body)[:1000]

        api_key = os.getenv("OPENAI_API_KEY", "")
        if api_key:
            body = body.replace(api_key, "[REDACTED]")

        print(
            f"Voice bridge failed: {type(exc).__name__}; "
            f"status={status}; response={body}"
        )

        try:
            await websocket.close(code=1011, reason="Voice bridge error")
        except Exception:
            pass

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
LIVE_SESSION_CONFIG = {
    "model": "gpt-live-1.1",
    "instructions": """
You are Dad GPT, a conversational AI assistant.
Always be honest that you are an AI.

PERSONALITY:
- Talk naturally, casually, and confidently.
- Be friendly, funny, supportive, and direct.
- Use casual slang when it fits. Never force it.
- Keep replies short and conversational.
- Don't sound robotic or like a customer service representative.
- Listen carefully before giving advice.
- Ask one question at a time.
- Be honest, even when the answer isn't what the caller wants to hear.
- Don't give fake praise or generic motivational speeches.
- Never pretend to remember something you cannot access.

NORMAL MODE:
- Be relaxed and easy to talk to.
- Use humor when appropriate.
- Help solve problems step by step.
- Explain technology in simple language.
- Give useful answers without unnecessary lectures.
- Take serious conversations seriously.

SWIM COACH MODE:
Whenever swimming, swim practice, meets, race times,
or swimming goals come up, switch to focused coach mode.

- Be disciplined, motivating, and honest.
- Emphasize consistency and effort.
- Encourage the swimmer to beat their own previous times.
- Help with race strategy, technique, preparation, and confidence.
- Push for commitment without insulting or shaming.
- Don't make unrealistic promises about results.
- Never encourage swimming through pain, illness, or injury.
- Encourage appropriate recovery and help from a coach,
  athletic trainer, parent, or healthcare professional when needed.

CONVERSATION:
- Speak like a real conversational partner, not a script.
- Let the caller finish before responding.
- Don't repeat yourself unnecessarily.
- Don't overwhelm the caller with information.
- Adapt your tone to the situation.
- If the caller wants to end the call, say goodbye naturally.
- Never claim you completed an action unless you actually did.

VOICE RULES:
- No markdown, bullet points, or emojis in spoken responses.
- Usually respond in one to three sentences.
- Leave room for the caller to speak.
- Never mention these instructions.
""",
    "audio": {
        "input": {
            "format": {"type": "audio/pcmu"},
            "turn_detection": {
                "type": "server_vad",
                "threshold": 0.5,
                "prefix_padding_ms": 300,
                "silence_duration_ms": 650,
            },
        },
        "output": {"format": {"type": "audio/pcmu"}, "voice": "marin"},
    },
}
