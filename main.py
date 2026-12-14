from fastapi import FastAPI

app = FastAPI(title="Dad GPT")

@app.get("/")
async def home():
    return {
        "status": "online",
        "assistant": "Dad GPT",
        "message": "Ready to connect!"
    }

@app.get("/health")
async def health():
    return {"healthy": True}
