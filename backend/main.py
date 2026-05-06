from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel
import edge_tts
import uuid
import os
import uvicorn
from openai import OpenAI
from dotenv import load_dotenv
import jwt
import time
import httpx
import subprocess
import shutil
import re
import pathlib
import json
import dashscope
from dashscope.audio.asr import Recognition, RecognitionCallback

# Load environment variables from .env file
load_dotenv()
dashscope.api_key = os.getenv("DASHSCOPE_API_KEY")

app = FastAPI()

# Enable CORS for frontend communication
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Ensure static directory exists
os.makedirs("static", exist_ok=True)
# Mount static files to serve generated audio
app.mount("/static", StaticFiles(directory="static"), name="static")

class ChatRequest(BaseModel):
    message: str

class ChatResponse(BaseModel):
    reply: str
    audio_url: str
    latency_ms: int

class TokenResponse(BaseModel):
    sign: str
    appId: str
    conversationId: str
    platform: str
    defaultVoice: str

class TtsRequest(BaseModel):
    text: str
    voice: str | None = None

class TtsResponse(BaseModel):
    audio_url: str

class SessionStartRequest(BaseModel):
    session_id: str | None = None
    device_id: str | None = None

class SessionStartResponse(BaseModel):
    session_id: str
    stream_url: str
    player_type: str

class SpeakRequest(BaseModel):
    session_id: str
    text: str
    voice: str | None = None
    interrupt: bool = True
    device_id: str | None = None

class SpeakResponse(BaseModel):
    ok: bool
    audio_url: str

class AvatarConfigResponse(BaseModel):
    mode: str
    stream_url: str
    player_type: str
    control_url: str

class AsrResponse(BaseModel):
    text: str

class DeviceRegisterRequest(BaseModel):
    device_id: str
    control_url: str

class DeviceRegisterResponse(BaseModel):
    ok: bool
    device_id: str
    control_url: str

# Initialize OpenAI client for DashScope
# Ensure DASHSCOPE_API_KEY is set in .env
client = OpenAI(
    api_key=os.getenv("DASHSCOPE_API_KEY"),
    base_url=os.getenv("DASHSCOPE_BASE_URL"),
)

# Duix Configuration
DUIX_APP_ID = (os.getenv("DUIX_APP_ID") or "").strip()
DUIX_APP_KEY = (os.getenv("DUIX_APP_KEY") or "").strip()
DUIX_CONVERSATION_ID = (os.getenv("DUIX_CONVERSATION_ID") or "").strip()
DUIX_PLATFORM = (os.getenv("DUIX_PLATFORM") or "duix.com").strip()
QWEN_MODEL = (os.getenv("QWEN_MODEL") or "qwen-turbo").strip()
EDGE_TTS_VOICE = (os.getenv("EDGE_TTS_VOICE") or "zh-CN-XiaoxiaoNeural").strip()
AVATAR_MODE = (os.getenv("AVATAR_MODE") or "local").strip().lower()
LOCAL_AVATAR_STREAM_URL = (os.getenv("LOCAL_AVATAR_STREAM_URL") or "").strip()
LOCAL_AVATAR_PLAYER_TYPE = (os.getenv("LOCAL_AVATAR_PLAYER_TYPE") or "hls").strip().lower()
LOCAL_AVATAR_CONTROL_URL = (os.getenv("LOCAL_AVATAR_CONTROL_URL") or "").strip()
BACKEND_PUBLIC_BASE_URL = (os.getenv("BACKEND_PUBLIC_BASE_URL") or "http://127.0.0.1:8000").strip().rstrip("/")
TTS_AUDIO_FORMAT = (os.getenv("TTS_AUDIO_FORMAT") or "wav").strip().lower()
TTS_MAX_CHARS = int((os.getenv("TTS_MAX_CHARS") or "180").strip())
SRS_HTTP_BASE_URL = (os.getenv("SRS_HTTP_BASE_URL") or "http://127.0.0.1:8080").strip().rstrip("/")

def normalize_http_url(value: str) -> str:
    url = (value or "").strip().strip("`").strip('"').strip("'")
    if not url:
        return ""
    if not (url.startswith("http://") or url.startswith("https://")):
        url = f"http://{url}"
    return url.rstrip("/")

LOCAL_AVATAR_CONTROL_URL = normalize_http_url(LOCAL_AVATAR_CONTROL_URL)
BACKEND_PUBLIC_BASE_URL = normalize_http_url(BACKEND_PUBLIC_BASE_URL) or "http://127.0.0.1:8000"
DEVICE_CONTROL_URLS: dict[str, str] = {}

def generate_duix_sign(app_id: str, app_key: str, expire_seconds: int = 1800) -> str:
    """
    Generate JWT signature for Duix SDK.
    Equivalent to the Java implementation provided.
    """
    if not app_id or not app_key:
        raise ValueError("DUIX_APP_ID or DUIX_APP_KEY is missing in environment variables.")

    # Note: Use UTC timestamp as integer
    now = int(time.time())
    expire_time = now + expire_seconds
    
    payload = {
        "iat": now,          # Issued at
        "exp": expire_time,  # Expiration time
        "appId": app_id
    }
    
    # Sign using HMAC256 with appKey
    token = jwt.encode(payload, app_key, algorithm="HS256")
    return token

@app.get("/token", response_model=TokenResponse)
async def get_token():
    try:
        if not DUIX_CONVERSATION_ID:
            raise ValueError("DUIX_CONVERSATION_ID is missing in environment variables.")
        sign = generate_duix_sign(DUIX_APP_ID, DUIX_APP_KEY)
        return TokenResponse(
            sign=sign,
            appId=DUIX_APP_ID,
            conversationId=DUIX_CONVERSATION_ID,
            platform=DUIX_PLATFORM,
            defaultVoice=EDGE_TTS_VOICE
        )
    except Exception as e:
        print(f"Token Generation Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

def get_llm_response(text: str) -> str:
    try:
        completion = client.chat.completions.create(
            model=QWEN_MODEL,
            messages=[{'role': 'user', 'content': text}]
        )
        return completion.choices[0].message.content
    except Exception as e:
        print(f"LLM Error: {e}")
        return f"Sorry, I encountered an error connecting to the AI model. (Error: {str(e)})"

def sanitize_tts_text(text: str) -> str:
    source = (text or "").strip()
    if not source:
        return source
    cleaned = re.sub(r"[\U00010000-\U0010FFFF]", "", source)
    cleaned = re.sub(r"[^\w\s\u4e00-\u9fff]", " ", cleaned, flags=re.UNICODE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or source

def build_fast_tts_text(text: str, limit: int) -> str:
    source = (text or "").strip()
    if not source:
        return source
    sentences = [s.strip() for s in re.split(r"[。！？!?；;]", source) if s.strip()]
    if not sentences:
        target = source
    else:
        target = sentences[0]
        need_more = len(target) < 8 or target in {"你好", "您好", "嗨", "hello", "hi"}
        if need_more and len(sentences) > 1:
            target = f"{target}。{sentences[1]}".strip("。")
    if len(target) > limit:
        target = target[:limit].rstrip()
    return target

def split_tts_chunks(text: str, max_chars: int) -> list[str]:
    source = (text or "").strip()
    if not source:
        return []
    raw_parts = [p.strip() for p in re.split(r"[。！？!?；;\n]", source) if p.strip()]
    if not raw_parts:
        return [source[:max_chars]] if max_chars > 0 else [source]
    chunks: list[str] = []
    current = ""
    for part in raw_parts:
        candidate = f"{current}。{part}".strip("。") if current else part
        if len(candidate) <= max_chars or not current:
            current = candidate
        else:
            chunks.append(current)
            current = part
    if current:
        chunks.append(current)
    return chunks

def resolve_control_url(device_id: str | None) -> str:
    if device_id:
        mapped = DEVICE_CONTROL_URLS.get(device_id.strip(), "")
        if mapped:
            return mapped
    return LOCAL_AVATAR_CONTROL_URL

async def push_speak_to_control(
    control_url: str,
    session_id: str,
    text: str,
    audio_url: str,
    interrupt: bool
) -> None:
    async with httpx.AsyncClient(timeout=45.0) as http:
        resp = await http.post(
            f"{control_url.rstrip('/')}/speak",
            json={
                "session_id": session_id,
                "text": text,
                "audio_url": audio_url,
                "interrupt": interrupt
            }
        )
        resp.raise_for_status()
        payload = resp.json() if resp.content else {}
        if isinstance(payload, dict) and payload.get("ok") is False:
            raise ValueError(payload.get("error") or "speak failed")

async def push_followup_chunks(
    chunks: list[str],
    voice: str,
    control_url: str,
    session_id: str
) -> None:
    for chunk in chunks:
        audio_url = await build_tts_audio_url(chunk, voice)
        await push_speak_to_control(
            control_url=control_url,
            session_id=session_id,
            text=chunk,
            audio_url=audio_url,
            interrupt=False
        )

async def build_tts_audio_url(text: str, voice: str) -> str:
    mp3_filename = f"{uuid.uuid4()}.mp3"
    mp3_path = os.path.join("static", mp3_filename)
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(mp3_path)
    if TTS_AUDIO_FORMAT == "mp3":
        return f"{BACKEND_PUBLIC_BASE_URL}/static/{mp3_filename}"
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required for wav output. Install ffmpeg or set TTS_AUDIO_FORMAT=mp3.")
    wav_filename = f"{uuid.uuid4()}.wav"
    wav_path = os.path.join("static", wav_filename)
    result = subprocess.run(
        [
            ffmpeg, "-y", "-i", mp3_path,
            "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
            wav_path
        ],
        capture_output=True,
        text=True
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg convert failed: {result.stderr[-300:]}")
    return f"{BACKEND_PUBLIC_BASE_URL}/static/{wav_filename}"

@app.get("/avatar/config", response_model=AvatarConfigResponse)
async def get_avatar_config():
    return AvatarConfigResponse(
        mode=AVATAR_MODE,
        stream_url=LOCAL_AVATAR_STREAM_URL,
        player_type=LOCAL_AVATAR_PLAYER_TYPE,
        control_url=LOCAL_AVATAR_CONTROL_URL
    )

@app.post("/device/register", response_model=DeviceRegisterResponse)
async def device_register(request: DeviceRegisterRequest):
    device_id = (request.device_id or "").strip()
    control_url = normalize_http_url(request.control_url)
    if not device_id:
        raise HTTPException(status_code=400, detail="device_id is required")
    if not control_url:
        raise HTTPException(status_code=400, detail="control_url is required")
    DEVICE_CONTROL_URLS[device_id] = control_url
    return DeviceRegisterResponse(ok=True, device_id=device_id, control_url=control_url)

@app.get("/proxy/live/{asset_path:path}")
@app.get("/live/{asset_path:path}")
async def proxy_srs_live(asset_path: str, request: Request):
    query = request.url.query
    url = f"{SRS_HTTP_BASE_URL}/live/{asset_path}"
    if query:
        url = f"{url}?{query}"
    async with httpx.AsyncClient(timeout=20.0) as client:
        upstream = await client.get(url)
    if upstream.status_code >= 400:
        raise HTTPException(status_code=upstream.status_code, detail=f"srs proxy failed: {upstream.text[:120]}")
    content_type = upstream.headers.get("content-type", "application/octet-stream")
    return Response(content=upstream.content, media_type=content_type)

@app.post("/session/start", response_model=SessionStartResponse)
async def session_start(request: SessionStartRequest):
    if AVATAR_MODE != "local":
        raise HTTPException(status_code=400, detail="session/start is for local mode only")
    session_id = request.session_id or str(uuid.uuid4())
    control_url = ""
    if request.device_id:
        control_url = DEVICE_CONTROL_URLS.get(request.device_id.strip(), "")
    if not control_url:
        control_url = LOCAL_AVATAR_CONTROL_URL
    if control_url:
        try:
            async with httpx.AsyncClient(timeout=10.0) as http:
                resp = await http.post(
                    f"{control_url.rstrip('/')}/session/start",
                    json={"session_id": session_id}
                )
                resp.raise_for_status()
                payload = resp.json() if resp.content else {}
                if isinstance(payload, dict) and payload.get("ok") is False:
                    raise ValueError(payload.get("error") or "session/start failed")
        except Exception as e:
            print(f"Session start warning: {e}")
    return SessionStartResponse(
        session_id=session_id,
        stream_url=LOCAL_AVATAR_STREAM_URL,
        player_type=LOCAL_AVATAR_PLAYER_TYPE
    )

@app.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    try:
        start_ts = int(time.time() * 1000)
        reply_text = get_llm_response(request.message)
        end_ts = int(time.time() * 1000)
        return ChatResponse(reply=reply_text, audio_url="", latency_ms=end_ts - start_ts)
    except Exception as e:
        print(f"Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/tts", response_model=TtsResponse)
async def tts(request: TtsRequest):
    try:
        voice = (request.voice or EDGE_TTS_VOICE).strip()
        speak_text = sanitize_tts_text(request.text)
        audio_url = await build_tts_audio_url(speak_text, voice)
        return TtsResponse(audio_url=audio_url)
    except Exception as e:
        print(f"TTS Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/speak", response_model=SpeakResponse)
async def speak(request: SpeakRequest):
    try:
        voice = (request.voice or EDGE_TTS_VOICE).strip()
        speak_text = sanitize_tts_text(request.text)
        audio_url = await build_tts_audio_url(speak_text, voice)
        control_url = resolve_control_url(request.device_id)
        if AVATAR_MODE == "local" and control_url:
            try:
                await push_speak_to_control(
                    control_url=control_url,
                    session_id=request.session_id,
                    text=speak_text,
                    audio_url=audio_url,
                    interrupt=request.interrupt
                )
            except Exception as e:
                raise HTTPException(status_code=502, detail=f"local avatar control failed: {e}")
        return SpeakResponse(ok=True, audio_url=audio_url)
    except HTTPException:
        raise
    except Exception as e:
        print(f"Speak Error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/asr", response_model=AsrResponse)
async def asr(file: UploadFile = File(...)):
    temp_audio_path = ""
    normalized_audio_path = ""
    try:
        ext = (os.path.splitext(file.filename)[1] if file.filename else ".wav").lower()
        temp_audio_path = f"static/temp_asr_{uuid.uuid4()}{ext}"
        with open(temp_audio_path, "wb") as f:
            content = await file.read()
            f.write(content)

        normalized_audio_path = temp_audio_path
        if ext != ".wav":
            ffmpeg = shutil.which("ffmpeg")
            if not ffmpeg:
                raise HTTPException(status_code=500, detail="ASR requires ffmpeg to convert uploaded audio to wav")
            normalized_audio_path = f"static/temp_asr_{uuid.uuid4()}.wav"
            result = subprocess.run(
                [
                    ffmpeg, "-y", "-i", temp_audio_path,
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                    normalized_audio_path
                ],
                capture_output=True,
                text=True
            )
            if result.returncode != 0:
                raise HTTPException(status_code=502, detail=f"ASR audio convert failed: {result.stderr[-200:]}")

        class _NoopCallback(RecognitionCallback):
            pass

        recognizer = Recognition(
            model=(os.getenv("ASR_MODEL") or "paraformer-realtime-v2").strip(),
            callback=_NoopCallback(),
            format="wav",
            sample_rate=16000,
            language_hints=["zh", "en"]
        )
        result = recognizer.call(normalized_audio_path)
        if getattr(result, "status_code", None) != 200:
            code = (getattr(result, "code", "") or "").upper()
            msg = getattr(result, "message", "") or ""
            if "DECODE_ERROR" in code or "DECODE_ERROR" in msg.upper():
                raise HTTPException(status_code=422, detail="ASR decode error: 音频过短、损坏或编码不受支持")
            raise HTTPException(status_code=502, detail=f"ASR failed: {code} {msg}")

        pieces: list[str] = []
        sentences = result.get_sentence()
        if isinstance(sentences, list):
            for sentence in sentences:
                text = (sentence.get("text") or "").strip()
                if text:
                    pieces.append(text)
        elif isinstance(sentences, dict):
            text = (sentences.get("text") or "").strip()
            if text:
                pieces.append(text)
        final_text = "".join(pieces).strip()
        if not final_text:
            raw = json.dumps(result.output if hasattr(result, "output") else {}, ensure_ascii=False)
            raise HTTPException(status_code=502, detail=f"ASR empty transcript: {raw[:300]}")
        return AsrResponse(text=final_text)
    except Exception as e:
        print(f"ASR Error: {e}")
        if isinstance(e, HTTPException):
            raise
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if temp_audio_path and os.path.exists(temp_audio_path):
            os.remove(temp_audio_path)
        if normalized_audio_path and normalized_audio_path != temp_audio_path and os.path.exists(normalized_audio_path):
            os.remove(normalized_audio_path)

if __name__ == "__main__":
    # Run with: uvicorn main:app --reload
    uvicorn.run(app, host="0.0.0.0", port=8000)
