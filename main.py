import hmac
import os

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException

from tac import TAC, TACConfig
from tac.channels.voice import VoiceChannel
from tac.channels.voice.media_streams.gpt_live import (
    TWILIO_AUDIO_FORMAT_FOR_GPT_LIVE,
    GPTLiveProviderConfig,
)
from tac.models.outbound import InitiateVoiceConversationOptionsGPTLive
from tac.server import TACFastAPIServer


load_dotenv()

# TAC reads Twilio and OpenAI credentials from the environment.
tac = TAC(config=TACConfig.from_env())

SESSION_CONFIG = {
    "model": "gpt-live-1",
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
        "format": TWILIO_AUDIO_FORMAT_FOR_GPT_LIVE,
        "output": {"voice": "marin"},
    },
}

voice_channel = VoiceChannel(
    tac,
    config=GPTLiveProviderConfig(
        welcome_instruction=(
            "Greet the caller immediately. Clearly identify yourself as Dad GPT, "
            "an AI assistant, then ask how you can help. Do not wait for the "
            "caller to speak first."
        ),
        default_session_config=SESSION_CONFIG,
    ),
)

app = FastAPI(title="Dad GPT")


@app.get("/")
async def home():
    return {
        "status": "online",
        "assistant": "Dad GPT",
        "voice": "GPT-Live via Twilio Agent Connect",
    }


@app.get("/health")
async def health():
    return {"healthy": True}


@app.post("/call-now")
async def call_now(x_dad_gpt_token: str = Header(default="")):
    """
    Start one outbound call, but only to the single allowlisted number stored
    in DAD_GPT_ALLOWED_TO_NUMBER. This route is disabled until both secrets
    are configured in the hosting provider's environment settings.
    """
    expected_token = os.getenv("DAD_GPT_CALL_TOKEN", "")
    allowed_number = os.getenv("DAD_GPT_ALLOWED_TO_NUMBER", "")

    if not expected_token or not allowed_number:
        raise HTTPException(
            status_code=503,
            detail="Outbound calling is not configured.",
        )

    if not hmac.compare_digest(x_dad_gpt_token, expected_token):
        raise HTTPException(status_code=401, detail="Unauthorized.")

    try:
        result = await voice_channel.initiate_outbound_conversation(
            InitiateVoiceConversationOptionsGPTLive(to=allowed_number)
        )
    except Exception as exc:
        # Keep credentials and provider response details out of the HTTP reply.
        print(f"Outbound call failed: {type(exc).__name__}")
        raise HTTPException(
            status_code=502,
            detail="Twilio could not start the call. Check the Render logs.",
        ) from exc

    print(f"Outbound call request accepted. Call SID: {result.call_sid}")
    return {"status": "call_started"}


if __name__ == "__main__":
    server = TACFastAPIServer(
        tac=tac,
        voice_channel=voice_channel,
        app=app,
    )
    server.start()
