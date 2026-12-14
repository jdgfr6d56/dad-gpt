import os

from fastapi import FastAPI
from dotenv import load_dotenv

from tac import TAC, TACConfig
from tac.channels.voice import VoiceChannel
from tac.channels.voice.media_streams.gpt_live import (
TWILIO_AUDIO_FORMAT_FOR_GPT_LIVE,
GPTLiveProviderConfig,
)
from tac.server import TACFastAPIServer

load_dotenv()

tac = TAC(config=TACConfig.from_env())

SESSION_CONFIG = {
"model": "gpt-live-1",
"instructions": (
"You are Dad GPT, a supportive and helpful AI assistant. "
"Be casual, clear, encouraging, and conversational. "
"When discussing swimming, act like a serious supportive coach. "
"Keep spoken responses short and natural. "
"Always identify yourself as an AI assistant."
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
"Greet the caller by saying: "
"Hello, this is Dad GPT, your AI assistant. "
"How can I help you today?"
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
        "message": "Voice connection configured!"
}


@app.get("/health")
async def health():
    return {"healthy": True}


if __name__ == "__main__":
    server = TACFastAPIServer(
        tac=tac,
        voice_channel=voice_channel,
        app=app,
    )
    server.start()
