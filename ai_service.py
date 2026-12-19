import os
import json
import asyncio
import re
import base64
import aiohttp
from pypdf import PdfReader
from io import BytesIO

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip().replace("models/", "")


def extract_pdf_text(pdf_bytes: bytes) -> str:
    texts = []
    try:
        reader = PdfReader(BytesIO(pdf_bytes))
        for page in reader.pages:
            t = page.extract_text() or ""
            if t.strip():
                texts.append(t)
    except Exception:
        return ""
    return "\n".join(texts).strip()


def is_text_usable(text: str) -> bool:
    if not text or len(text.strip()) < 200:
        return False
    return sum(1 for c in text if c.isalpha()) >= 100


def clean_text(text: str, max_chars: int = 25000) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_chars]


async def _gemini_request(prompt: str, inline_parts=None, json_mode=True, retries=2):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY غير مضبوط")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY}

    parts = list(inline_parts or [])
    parts.append({"text": prompt})

    gen_cfg = {"maxOutputTokens": 8192}
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
    payload = {"contents": [{"parts": parts}], "generationConfig": gen_cfg}

    last_err = None
    timeout = aiohttp.ClientTimeout(total=180)

    for attempt in range(retries + 1):
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    raw = await resp.text()
                    if resp.status != 200:
                        raise RuntimeError(f"Gemini HTTP {resp.status}: {raw[:300]}")
                    data = json.loads(raw)
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError("استجابة فارغة من Gemini")
            out_parts = candidates[0].get("content", {}).get("parts", [])
            text = "\n".join(p.get("text", "") for p in out_parts if "text" in p).strip()
            if not text:
                raise RuntimeError("نص فارغ من Gemini")
            return text
        except Exception as e:
            last_err = e
            if attempt < retries:
                await asyncio.sleep(2 * (attempt + 1))
    raise RuntimeError(str(last_err))


def _parse_questions_json(text):
    raw = text.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    try:
        parsed = json.loads(raw)
    except Exception:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            raise RuntimeError("تعذر قراءة JSON من استجابة Gemini")
        parsed = json.loads(m.group(0))
    if isinstance(parsed, dict) and "questions" in parsed:
        return parsed["questions"]
    if isinstance(parsed, list):
        return parsed
    raise RuntimeError("صيغة JSON غير متوقعة من Gemini")


def _clean_questions(questions, count):
    cleaned = []
    for q in (questions or [])[:count]:
        opts = q.get("options", [])
        if len(opts) != 4:
            continue
        try:
            idx = int(q.get("correct_index", 0))
        except Exception:
            idx = 0
        if idx < 0 or idx > 3:
            idx = 0
        cleaned.append({
            "question": str(q.get("question", "")).strip(),
            "options": [str(x).strip() for x in opts],
            "correct_index": idx,
            "hint": str(q.get("hint", "")).strip(),
            "explanation": str(q.get("explanation", "")).strip(),
        })
    return cleaned


def _build_prompt(source_block: str, difficulty: str, count: int) -> str:
    diff_ar = {"easy": "سهلة", "medium": "متوسطة", "hard": "صعبة"}.get(difficulty, "متوسطة")
    return f"""
أنت خبير في إعداد اختبارات جامعية متعددة الخيارات (MCQ).

{source_block}

أنشئ {count} سؤال اختيار من متعدد بمستوى صعوبة ({diff_ar}).
شروط صارمة:
- كل سؤال له 4 خيارات فقط.
- خيار واحد صحيح.
- الأسئلة بنفس لغة المحتوى الأصلي.
- أضف تلميحاً قصيراً (hint) لا يكشف الإجابة مباشرة.
- أضف شرحاً مختصراً للإجابة الصحيحة (explanation).
- أعِد النتيجة بصيغة JSON فقط:
{{
  "questions": [
    {{"question": "نص السؤال", "options": ["A","B","C","D"], "correct_index": 0, "hint": "تلميح", "explanation": "شرح"}}
  ]
}}
"""


async def generate_questions_batch(text: str, difficulty: str, count: int, pdf_bytes: bytes = None):
    use_pdf = pdf_bytes is not None and not is_text_usable(text)
    inline = []
    if use_pdf:
        inline.append({"inlineData": {"mimeType": "application/pdf",
                                      "data": base64.b64encode(pdf_bytes).decode()}})
        source_block = "اعتمد على ملف PDF المرفق بالكامل (اقرأ الصور والنصوص الموجودة فيه)."
    else:
        source_block = f'المحتوى:\n"""\n{clean_text(text)}\n"""'
    prompt = _build_prompt(source_block, difficulty, count)
    raw = await _gemini_request(prompt, inline_parts=inline, json_mode=True)
    return _clean_questions(_parse_questions_json(raw), count)


async def generate_questions_from_media(media_items, difficulty: str, count: int):
    inline = []
    for item in media_items or []:
        data = item.get("data")
        if isinstance(data, bytes):
            b64 = base64.b64encode(data).decode()
        else:
            b64 = str(data)
        inline.append({"inlineData": {"mimeType": item.get("mimeType", "image/jpeg"), "data": b64}})
    source_block = "اعتمد على المحتوى المرفق (صور/ملفات) بالكامل لاستخراج الأسئلة."
    prompt = _build_prompt(source_block, difficulty, count)
    raw = await _gemini_request(prompt, inline_parts=inline, json_mode=True)
    return _clean_questions(_parse_questions_json(raw), count)


async def transcribe_audio(audio_bytes: bytes, mime: str = "audio/ogg") -> str:
    inline = [{"inlineData": {"mimeType": mime or "audio/ogg",
                              "data": base64.b64encode(audio_bytes).decode()}}]
    prompt = ("قم بتفريغ التسجيل الصوتي التالي إلى نص مكتوب بدقة بنفس اللغة المنطوقة. "
              "أعد النص فقط دون أي إضافات أو شروح.")
    return (await _gemini_request(prompt, inline_parts=inline, json_mode=False)).strip()
