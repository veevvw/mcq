import os
import json
import asyncio
import re
import aiohttp
from pypdf import PdfReader
from io import BytesIO

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

def extract_pdf_text(pdf_bytes: bytes) -> str:
    reader = PdfReader(BytesIO(pdf_bytes))
    texts = []
    for page in reader.pages:
        t = page.extract_text() or ""
        if t.strip():
            texts.append(t)
    return "\n".join(texts).strip()

def clean_text(text: str, max_chars: int = 25000) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_chars]

async def call_gemini_json(prompt: str, retries: int = 2):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY غير مضبوط")

    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )

    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.4,
            "maxOutputTokens": 4096
        }
    }

    last_err = None
    timeout = aiohttp.ClientTimeout(total=90)

    for attempt in range(retries + 1):
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=payload) as resp:
                    raw = await resp.text()
                    if resp.status != 200:
                        raise RuntimeError(f"Gemini HTTP {resp.status}: {raw[:300]}")
                    data = json.loads(raw)
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            text = text.strip()
            # إزالة أي markdown fences إن وجدت
            text = re.sub(r"^```json\s*", "", text)
            text = re.sub(r"\s*```$", "", text)
            parsed = json.loads(text)
            if isinstance(parsed, dict) and "questions" in parsed:
                return parsed["questions"]
            if isinstance(parsed, list):
                return parsed
            raise RuntimeError("صيغة JSON غير متوقعة من Gemini")
        except Exception as e:
            last_err = e
            await asyncio.sleep(2 * (attempt + 1))

    raise RuntimeError(f"فشل توليد الأسئلة: {last_err}")

async def generate_questions_batch(text: str, difficulty: str, count: int):
    diff_ar = {
        "easy": "سهلة",
        "medium": "متوسطة",
        "hard": "صعبة"
    }.get(difficulty, "متوسطة")

    prompt = f"""
أنت خبير في إعداد اختبارات جامعية متعددة الخيارات (MCQ).

اعتماداً على المحتوى التالي، أنشئ {count} سؤال اختيار من متعدد بمستوى صعوبة ({diff_ar}).
شروط صارمة:
- كل سؤال له 4 خيارات فقط.
- خيار واحد صحيح.
- الأسئلة باللغة الإنجليزية إذا كان المحتوى إنجليزياً، أو العربية إذا كان عربياً.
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

المحتوى:
\"\"\"
{clean_text(text)}
\"\"\"
"""
    questions = await call_gemini_json(prompt)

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
