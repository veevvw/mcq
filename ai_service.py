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
    letters = sum(1 for c in text if c.isalpha())
    return letters >= 100


def clean_text(text: str, max_chars: int = 25000) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_chars]


async def call_gemini_json(prompt: str, pdf_bytes: bytes = None, retries: int = 2):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY غير مضبوط")

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent"
    )

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": GEMINI_API_KEY
    }

    parts = []
    if pdf_bytes:
        b64 = base64.b64encode(pdf_bytes).decode("utf-8")
        parts.append({
            "inlineData": {
                "mimeType": "application/pdf",
                "data": b64
            }
        })
    parts.append({"text": prompt})

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "maxOutputTokens": 8192
        }
    }

    last_err = None
    timeout = aiohttp.ClientTimeout(total=120)

    for attempt in range(retries + 1):
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    raw = await resp.text()
                    if resp.status != 200:
                        raise RuntimeError(f"Gemini HTTP {resp.status}: {raw[:500]}")
                    data = json.loads(raw)

            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError(f"استجابة فارغة من Gemini: {str(data)[:300]}")

            content_parts = candidates[0].get("content", {}).get("parts", [])
            text_parts = [p.get("text", "") for p in content_parts if "text" in p]
            text = "\n".join(text_parts).strip()

            text = re.sub(r"^```(?:json)?\s*", "", text)
            text = re.sub(r"\s*```$", "", text)

            parsed = json.loads(text)
            if isinstance(parsed, dict) and "questions" in parsed:
                return parsed["questions"]
            if isinstance(parsed, list):
                return parsed
            raise RuntimeError("صيغة JSON غير متوقعة من Gemini")

        except Exception as e:
            last_err = e
            if attempt < retries:
                await asyncio.sleep(2 * (attempt + 1))

    raise RuntimeError(f"فشل توليد الأسئلة: {last_err}")


async def generate_questions_batch(
    text: str,
    difficulty: str,
    count: int,
    pdf_bytes: bytes = None
):
    diff_ar = {
        "easy": "سهلة",
        "medium": "متوسطة",
        "hard": "صعبة"
    }.get(difficulty, "متوسطة")

    use_pdf = pdf_bytes is not None and not is_text_usable(text)

    if use_pdf:
        source_block = (
            "اعتمد على ملف PDF المرفق بالكامل (اقرأ الصور والنصوص الموجودة فيه)."
        )
        call_pdf = pdf_bytes
    else:
        source_block = f'المحتوى:\n"""\n{clean_text(text)}\n"""'
        call_pdf = None

    prompt = f"""
أنت خبير في إعداد اختبارات جامعية متعددة الخيارات (MCQ).

{source_block}

أنشئ {count} سؤال اختيار من متعدد بمستوى صعوبة ({diff_ar}).
شروط صارمة:
- كل سؤال له 4 خيارات فقط.
- خيار واحد صحيح.
- الأسئلة بنفس لغة المحتوى الأصلي (عربية أو إنجليزية).
- أضف تلميحاً قصيراً (hint) لا يكشف الإجابة مباشرة.
- أضف شرحاً مختصراً للإجابة الصحيحة (explanation).
- أعِد النتيجة بصيغة JSON فقط بهذا الشكل:
{{
  "questions": [
    {{
      "question": "نص السؤال",
      "options": ["A", "B", "C", "D"],
      "correct_index": 0,
      "hint": "تلميح قصير",
      "explanation": "شرح مختصر"
    }}
  ]
}}
"""
    questions = await call_gemini_json(prompt, pdf_bytes=call_pdf)

    cleaned = []
    for q in questions[:count]:
        opts = q.get("options", [])
        if len(opts) != 4:
            continue
        idx = int(q.get("correct_index", 0))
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
