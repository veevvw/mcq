import os
import re
import json
import time
import logging
import asyncio
import random
from io import BytesIO
from datetime import datetime, timezone, time as dtime

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, InputFile
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

import db
import keyboards as kbd
from translations import t
from ai_service import (
    extract_pdf_text, is_text_usable,
    generate_questions_batch, generate_questions_from_media,
    transcribe_audio
)

try:
    from docx import Document
    DOCX_AVAILABLE = True
except Exception:
    DOCX_AVAILABLE = False

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
PORT = int(os.getenv("PORT", "10000"))

user_pending = {}
admin_pending = {}
restore_pending = {}
_health_runner = None
_BG_TASKS = set()


# ---------------- Helpers ----------------

def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def get_lang(user_id: int) -> str:
    u = db.get_or_create_user(user_id)
    return u["language"] if u["language"] in ("ar", "en") else "ar"


def _set_pending(store, uid, data):
    data["ts"] = time.time()
    store[uid] = data


def _fresh_pending(store, uid, max_age=3600):
    p = store.get(uid)
    if not p:
        return None
    if time.time() - p.get("ts", 0) > max_age:
        store.pop(uid, None)
        return None
    return p


def progress_bar(cur, total, width=10):
    if total <= 0:
        return ""
    filled = int(width * cur / total)
    return "■" * filled + "□" * (width - filled)


async def qa(query, text=None, alert=False):
    try:
        await query.answer(text=text or "", show_alert=alert)
    except Exception:
        pass


async def safe_edit(query, text, markup=None):
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except Exception:
        try:
            await query.message.reply_text(text, reply_markup=markup)
        except Exception:
            pass


def main_menu_view(user_id):
    lang = get_lang(user_id)
    total = db.get_total_points(user_id)
    text = (
        f"{t(lang, 'welcome_back')}\n\n"
        f"{t(lang, 'menu_intro')}\n\n"
        f"{t(lang, 'balance_available', points=total)}\n"
        f"{t(lang, 'balance_details')}"
    )
    return text, kbd.main_menu_kb(lang, is_admin(user_id))


def build_settings_view(user_id, lang=None):
    u = db.get_or_create_user(user_id)
    lang = lang or (u["language"] if u["language"] in ("ar", "en") else "ar")
    idx = u["quiz_mode"] if u["quiz_mode"] in ("0", "1", "2") else "0"
    notif_txt = t(lang, "settings_notif_on") if u["notifications"] else t(lang, "settings_notif_off")
    mode_txt = t(lang, f"mode_{idx}")
    lang_name = "English 🇬🇧" if lang == "en" else "العربية 🇸🇦"
    text = (
        f"{t(lang, 'settings_title')}\n\n"
        f"{t(lang, 'settings_reset')}\n"
        f"{t(lang, 'settings_notif_line', status=notif_txt)}\n"
        f"{t(lang, 'settings_lang_line', lang=lang_name)}\n"
        f"{t(lang, 'settings_mode_line', mode=mode_txt)}\n\n"
        f"{t(lang, 'settings_notif_note')}"
    )
    markup = kbd.settings_kb(lang, bool(u["notifications"]), lang_name, mode_txt)
    return text, markup, lang


def build_wallet_view(user_id):
    u = db.get_or_create_user(user_id)
    lang = u["language"] if u["language"] in ("ar", "en") else "ar"
    total = float(u["free_points"]) + float(u["gift_points"]) + float(u["paid_points"])
    text = (
        f"{t(lang, 'wallet_title', total=total)}\n\n"
        f"{t(lang, 'wallet_free', v=float(u['free_points']))}\n"
        f"{t(lang, 'wallet_gift', v=float(u['gift_points']))}\n"
        f"{t(lang, 'wallet_paid', v=float(u['paid_points']))}\n\n"
        f"{t(lang, 'wallet_order_note')}"
    )
    return text, kbd.wallet_kb(lang), lang


def build_saved_view(user_id, lang):
    rows = db.get_saved_quizzes(user_id)
    items = []
    for r in rows:
        n = len(json.loads(r["question_ids"])) if r["question_ids"] else 0
        items.append((r["id"], t(lang, "saved_item", title=r["title"], n=n)))
    text = f"{t(lang, 'saved_title')}\n\n{t(lang, 'saved_desc')}"
    return text, kbd.saved_menu_kb(lang, items)


async def show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.get_or_create_user(user.id, user.full_name, user.username or "")
    lang = get_lang(user.id)
    text, markup = main_menu_view(user.id)

    if update.callback_query:
        await qa(update.callback_query)
        await safe_edit(update.callback_query, text, markup)
    else:
        await update.message.reply_text(text, reply_markup=kbd.persistent_menu_kb(lang))
        await update.message.reply_text(t(lang, "choose_from_menu"), reply_markup=markup)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.get_or_create_user(user.id, user.full_name, user.username or "")
    if context.args and context.args[0].startswith("ref_"):
        try:
            inviter = int(context.args[0].replace("ref_", ""))
            if inviter != user.id and db.get_or_create_user(inviter)["referred_by"] == 0:
                db.register_referral(user.id, inviter)
        except Exception:
            pass
    lang = get_lang(user.id)
    text, markup = main_menu_view(user.id)
    await update.message.reply_text(text, reply_markup=kbd.persistent_menu_kb(lang))
    await update.message.reply_text(t(lang, "choose_from_menu"), reply_markup=markup)


async def menu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_main_menu(update, context)


# ---------------- Quiz display ----------------

async def send_or_edit_question(context, chat_id, user_id, edit_message_id=None):
    lang = get_lang(user_id)
    session_row = db.get_session(user_id)
    if not session_row:
        await context.bot.send_message(chat_id, t(lang, "no_active_session"),
                                       reply_markup=kbd.main_menu_kb(lang, is_admin(user_id)))
        return
    q_ids = json.loads(session_row["question_ids"])
    questions = db.get_questions_by_ids(q_ids)
    if not questions:
        db.delete_session(user_id)
        await context.bot.send_message(chat_id, t(lang, "questions_gone"),
                                       reply_markup=kbd.main_menu_kb(lang, is_admin(user_id)))
        return
    idx = session_row["current_idx"]
    if idx >= len(questions):
        await finish_quiz(context, chat_id, user_id)
        return
    q = questions[idx]
    options = json.loads(q["options"])
    answers = json.loads(session_row["answers"])
    saved_marks = json.loads(session_row["saved_marks"])
    selected = answers.get(str(idx))
    total = len(questions)
    text = t(lang, "q_header", i=idx + 1, total=total,
             bar=progress_bar(idx + 1, total), question=q["question"])
    markup = kbd.question_kb(lang, options, selected, str(idx) in saved_marks, idx, total)

    if edit_message_id:
        try:
            await context.bot.edit_message_text(chat_id=chat_id, message_id=edit_message_id,
                                                text=text, reply_markup=markup)
            return
        except Exception:
            pass
    await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=markup)


async def finish_quiz(context, chat_id, user_id):
    lang = get_lang(user_id)
    session_row = db.get_session(user_id)
    if not session_row:
        await context.bot.send_message(chat_id, t(lang, "no_active_session"))
        return
    q_ids = json.loads(session_row["question_ids"])
    questions = db.get_questions_by_ids(q_ids)
    answers = json.loads(session_row["answers"])
    saved_marks = json.loads(session_row["saved_marks"])

    score = 0
    details = []
    for i, q in enumerate(questions):
        selected = answers.get(str(i))
        correct = q["correct_index"]
        is_correct = (selected == correct)
        if is_correct:
            score += 1
        details.append({
            "index": i + 1, "question": q["question"],
            "selected": selected, "correct": correct,
            "is_correct": is_correct, "saved": str(i) in saved_marks
        })
    total = len(questions)
    percent = round((score / total) * 100, 1) if total else 0

    try:
        chat = await context.bot.get_chat(user_id)
        full_name = chat.full_name or "بدون اسم"
        username = chat.username or "بدون معرف"
    except Exception:
        full_name = "مستخدم"
        username = "غير معروف"

    db.save_result(user_id, username, full_name, session_row["subject_name"],
                   session_row["difficulty"], score, total, details)

    quiz_id = db.save_favorite_quiz(
        user_id=user_id,
        title=session_row["subject_name"],
        subject_name=session_row["subject_name"],
        difficulty=session_row["difficulty"],
        q_ids=q_ids, answers=answers, current_idx=len(questions)
    )

    diff_key = session_row["difficulty"]
    diff_txt = t(lang, f"diff_{diff_key}") if diff_key in ("easy", "medium", "hard", "mixed") else diff_key
    summary = t(lang, "summary", name=session_row["subject_name"], diff=diff_txt,
                score=score, total=total, percent=percent)
    await context.bot.send_message(chat_id, summary, reply_markup=kbd.result_kb(lang, quiz_id))

    if ADMIN_ID:
        lines = [
            "📊 نتيجة اختبار جديد",
            f"👤 المستخدم: {full_name} (@{username})",
            f"🆔 الآيدي: {user_id}",
            f"📚 المادة: {session_row['subject_name']}",
            f"🎯 الصعوبة: {session_row['difficulty']}",
            f"🏆 الدرجة: {score}/{total} ({percent}%)",
            "━━━━━━━━━━━━",
        ]
        for d in details:
            mark = "✅" if d["is_correct"] else "❌"
            lines.append(f"{mark} س{d['index']}: {d['question'][:90]}...")
        report = "\n".join(lines)
        try:
            if len(report) > 4000:
                report = report[:4000] + "\n..."
            await context.bot.send_message(ADMIN_ID, report)
        except Exception as e:
            logger.warning(f"تعذر إرسال التقرير للمطور: {e}")

    db.delete_session(user_id)


# ---------------- Generation ----------------

async def generate_questions_into_subject(context, chat_id, lang, subject_name, count,
                                          source_text, pdf_bytes, owner_id,
                                          charge_user_id=None, media_items=None):
    cost_per_q = float(db.get_setting("point_cost_per_question", "1.0"))
    total_cost = count * cost_per_q if charge_user_id else 0.0

    if charge_user_id:
        total_points = db.get_total_points(charge_user_id)
        if total_points + 1e-9 < total_cost:
            await context.bot.send_message(
                chat_id, t(lang, "insufficient", cost=total_cost, total=total_points),
                reply_markup=kbd.wallet_kb(lang)
            )
            return None
        if not db.consume_points(charge_user_id, total_cost):
            await context.bot.send_message(
                chat_id,
                t(lang, "insufficient", cost=total_cost, total=db.get_total_points(charge_user_id))
            )
            return None

    if charge_user_id:
        start_text = t(lang, "start_generating", count=count, name=subject_name, cost=total_cost)
    else:
        start_text = f"⏳ بدء توليد {count} سؤال للقسم العام: {subject_name}"
    status = await context.bot.send_message(chat_id, start_text)

    subject_row = db.add_subject(subject_name, "", owner_id=owner_id)
    subject_id = subject_row["id"]

    easy_n = max(1, round(count * 0.4))
    hard_n = max(1, round(count * 0.2)) if count >= 5 else 0
    med_n = max(0, count - easy_n - hard_n)
    plan = [("easy", easy_n), ("medium", med_n), ("hard", hard_n)]
    added = 0
    new_ids = []
    usable_text = is_text_usable(source_text)

    try:
        for diff, needed in plan:
            remaining = needed
            while remaining > 0:
                batch_size = min(3, remaining)
                try:
                    await context.bot.edit_message_text(
                        chat_id=chat_id, message_id=status.message_id,
                        text=t(lang, "generating_progress", diff=t(lang, f"diff_{diff}"),
                               added=added, count=count)
                    )
                except Exception:
                    pass

                if usable_text or (pdf_bytes is None and not media_items):
                    qs = await generate_questions_batch(source_text, diff, batch_size)
                elif pdf_bytes is not None:
                    qs = await generate_questions_batch(source_text, diff, batch_size, pdf_bytes=pdf_bytes)
                else:
                    qs = await generate_questions_from_media(media_items, diff, batch_size)

                if not qs:
                    break
                for q in qs:
                    qid = db.add_question(subject_id, diff, q["question"], q["options"],
                                          q["correct_index"], q.get("hint", ""),
                                          q.get("explanation", ""))
                    new_ids.append(qid)
                    added += 1
                remaining -= len(qs)
                await asyncio.sleep(1)

        if not new_ids:
            if charge_user_id:
                db.add_points(charge_user_id, total_cost, bucket="free")
            try:
                await context.bot.edit_message_text(chat_id=chat_id, message_id=status.message_id,
                                                    text=t(lang, "no_questions"))
            except Exception:
                pass
            return None

        try:
            await context.bot.edit_message_text(chat_id=chat_id, message_id=status.message_id,
                                                text=t(lang, "generated_ok", n=len(new_ids)))
        except Exception:
            pass
        return subject_id, new_ids

    except Exception as e:
        logger.exception(e)
        if added == 0 and charge_user_id:
            db.add_points(charge_user_id, total_cost, bucket="free")
        try:
            await context.bot.edit_message_text(chat_id=chat_id, message_id=status.message_id,
                                                text=t(lang, "generation_failed", err=str(e)[:200]))
        except Exception:
            pass
        return None


def sanitize_filename(name):
    name = re.sub(r'[\\/:*?"<>|]+', "_", name or "quiz").strip() or "quiz"
    return name[:50].replace(" ", "_")


def build_quiz_docx(subject_name, questions, answers, include_answers):
    doc = Document()
    doc.add_heading(subject_name, level=1)
    for i, q in enumerate(questions):
        opts = json.loads(q["options"])
        doc.add_paragraph(f"{i+1}. {q['question']}")
        for j, opt in enumerate(opts):
            doc.add_paragraph(f"    {chr(65+j)}. {opt}")
        if include_answers:
            doc.add_paragraph(f"Correct: {chr(65 + int(q['correct_index']))}")
            if q["explanation"]:
                doc.add_paragraph(f"Explanation: {q['explanation']}")
            sel = answers.get(str(i))
            if sel is not None:
                doc.add_paragraph(f"Student answer: {chr(65+int(sel))}")
        doc.add_paragraph("")
    bio = BytesIO()
    doc.save(bio)
    bio.seek(0)
    return bio


def build_review_page(lang, quiz_row, page, page_size=4):
    q_ids = json.loads(quiz_row["question_ids"])
    questions = db.get_questions_by_ids(q_ids)
    answers = json.loads(quiz_row["answers"]) if quiz_row["answers"] else {}
    total = len(questions)
    pages = max(1, (total + page_size - 1) // page_size)
    page = max(1, min(page, pages))
    start = (page - 1) * page_size
    items = []
    for i in range(start, min(start + page_size, total)):
        q = questions[i]
        opts = json.loads(q["options"])
        sel = answers.get(str(i))
        try:
            sel_txt = opts[int(sel)] if sel is not None else t(lang, "not_answered")
        except Exception:
            sel_txt = t(lang, "not_answered")
        cor_txt = opts[q["correct_index"]]
        exp = q["explanation"] or ""
        exp_part = t(lang, "review_exp", e=exp[:200]) if exp else ""
        items.append(t(lang, "review_item", i=i + 1, q=q["question"][:200],
                       sel=sel_txt[:120], cor=cor_txt[:120], exp=exp_part))
    header = t(lang, "review_title", name=quiz_row["title"], page=page, pages=pages)
    return header + "\n\n" + "\n".join(items), page, pages


# ---------------- Jobs ----------------

async def daily_reset_job(context):
    try:
        ids = db.reset_all_users_daily()
    except Exception as e:
        logger.exception(e)
        return
    for uid in ids:
        try:
            lang = get_lang(uid)
            pts = db.get_total_points(uid)
            await context.bot.send_message(uid, t(lang, "daily_reset_notif", points=pts))
        except Exception:
            pass
        await asyncio.sleep(0.05)


async def do_broadcast(context, text):
    ids = db.get_all_user_ids()
    sent = 0
    for uid in ids:
        try:
            await context.bot.send_message(uid, text)
            sent += 1
        except Exception:
            pass
        await asyncio.sleep(0.05)
    try:
        await context.bot.send_message(ADMIN_ID, f"📢 اكتملت الإذاعة: {sent}/{len(ids)}")
    except Exception:
        pass


def schedule_bg(coro):
    task = asyncio.create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


# ---------------- User content handlers ----------------

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.get_or_create_user(user.id, user.full_name, user.username or "")
    lang = get_lang(user.id)
    doc = update.message.document
    if not doc:
        return
    fname = doc.file_name or ""

    if is_admin(user.id) and fname.lower().endswith(".db"):
        status = await update.message.reply_text("⏳ جارٍ استلام النسخة...")
        try:
            tg_file = await doc.get_file()
            data = bytes(await tg_file.download_as_bytearray())
            tmp = "restore_tmp.db"
            with open(tmp, "wb") as f:
                f.write(data)
            restore_pending[user.id] = tmp
            await status.edit_text(
                t(lang, "admin_restore_prompt"),
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✅", callback_data="restore_yes"),
                    InlineKeyboardButton("❌", callback_data="restore_no"),
                ]])
            )
        except Exception as e:
            await status.edit_text(f"❌ {e}")
        return

    pending_admin = _fresh_pending(admin_pending, user.id)
    public_mode = is_admin(user.id) and pending_admin and pending_admin.get("stage") == "wait_public_pdf"

    if not fname.lower().endswith(".pdf"):
        await update.message.reply_text(t(lang, "only_pdf"))
        return

    status = await update.message.reply_text(t(lang, "downloading"))
    try:
        tg_file = await doc.get_file()
        pdf_bytes = bytes(await tg_file.download_as_bytearray())
        if len(pdf_bytes) > 10 * 1024 * 1024:
            await status.edit_text(t(lang, "file_too_big", mb=10))
            return
        text = extract_pdf_text(pdf_bytes)
        usable = is_text_usable(text)

        if public_mode:
            _set_pending(admin_pending, user.id, {
                "stage": "public_subject",
                "text": text,
                "pdf_bytes": pdf_bytes,
                "file_name": fname
            })
            await status.edit_text(t(lang, "admin_upload_subject_prompt"))
            return

        _set_pending(user_pending, user.id, {
            "stage": "choose_count",
            "source_type": "file",
            "text": text,
            "pdf_bytes": pdf_bytes,
            "media_parts": None,
            "file_name": fname,
            "subject_name": os.path.splitext(fname)[0]
        })
        info = t(lang, "extracted_chars", n=len(text)) if usable else t(lang, "smart_pdf_mode")
        cost = float(db.get_setting("point_cost_per_question", "1.0"))
        total = db.get_total_points(user.id)
        await status.edit_text(
            f"{info}\n\n{t(lang, 'choose_count_title')}\n"
            f"{t(lang, 'cost_per_q_line', cost=cost)}\n"
            f"{t(lang, 'balance_line', total=total)}",
            reply_markup=kbd.count_selection_kb(lang, "file", cost)
        )
    except Exception as e:
        logger.exception(e)
        await status.edit_text(t(lang, "media_error", err=str(e)[:150]))


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.get_or_create_user(user.id, user.full_name, user.username or "")
    lang = get_lang(user.id)
    photos = update.message.photo
    if not photos:
        return
    photo = photos[-1]
    status = await update.message.reply_text(t(lang, "downloading"))
    try:
        tg_file = await photo.get_file()
        data = bytes(await tg_file.download_as_bytearray())
        if len(data) > 10 * 1024 * 1024:
            await status.edit_text(t(lang, "file_too_big", mb=10))
            return
        _set_pending(user_pending, user.id, {
            "stage": "choose_count",
            "source_type": "photo",
            "text": "",
            "pdf_bytes": None,
            "media_parts": [{"mimeType": "image/jpeg", "data": data}],
            "file_name": "photo",
            "subject_name": f"صورة {datetime.utcnow().strftime('%H:%M')}"
        })
        cost = float(db.get_setting("point_cost_per_question", "1.0"))
        total = db.get_total_points(user.id)
        await status.edit_text(
            f"{t(lang, 'image_received')}\n\n{t(lang, 'choose_count_title')}\n"
            f"{t(lang, 'cost_per_q_line', cost=cost)}\n"
            f"{t(lang, 'balance_line', total=total)}",
            reply_markup=kbd.count_selection_kb(lang, "photo", cost)
        )
    except Exception as e:
        logger.exception(e)
        await status.edit_text(t(lang, "media_error", err=str(e)[:150]))


async def handle_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.get_or_create_user(user.id, user.full_name, user.username or "")
    lang = get_lang(user.id)
    msg = update.message
    audio_obj = msg.voice or msg.audio
    if not audio_obj:
        return
    mime = getattr(audio_obj, "mime_type", None) or "audio/ogg"
    status = await update.message.reply_text(t(lang, "transcribing"))
    try:
        tg_file = await audio_obj.get_file()
        data = bytes(await tg_file.download_as_bytearray())
        if len(data) > 10 * 1024 * 1024:
            await status.edit_text(t(lang, "file_too_big", mb=10))
            return
        transcript = (await transcribe_audio(data, mime) or "").strip()
        if len(transcript) < 40:
            await status.edit_text(t(lang, "transcribe_failed", err="نص قصير جداً"))
            return
        _set_pending(user_pending, user.id, {
            "stage": "choose_count",
            "source_type": "audio",
            "text": transcript,
            "pdf_bytes": None,
            "media_parts": None,
            "file_name": "audio",
            "subject_name": f"محاضرة صوتية {datetime.utcnow().strftime('%H:%M')}"
        })
        cost = float(db.get_setting("point_cost_per_question", "1.0"))
        total = db.get_total_points(user.id)
        await status.edit_text(
            f"{t(lang, 'transcribed', n=len(transcript))}\n\n{t(lang, 'choose_count_title')}\n"
            f"{t(lang, 'cost_per_q_line', cost=cost)}\n"
            f"{t(lang, 'balance_line', total=total)}",
            reply_markup=kbd.count_selection_kb(lang, "audio", cost)
        )
    except Exception as e:
        logger.exception(e)
        await status.edit_text(t(lang, "transcribe_failed", err=str(e)[:150]))


async def handle_admin_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    pending = _fresh_pending(admin_pending, user.id)
    if not pending:
        return False
    lang = get_lang(user.id)
    text = update.message.text.strip()
    stage = pending.get("stage")

    if stage == "wait_broadcast_text":
        admin_pending.pop(user.id, None)
        schedule_bg(do_broadcast(context, text))
        await update.message.reply_text(
            t(lang, "admin_broadcast_done", n=len(db.get_all_user_ids()))
        )
        return True

    if stage == "public_subject":
        pending["subject_name"] = text
        pending["stage"] = "public_count"
        admin_pending[user.id] = pending
        await update.message.reply_text(t(lang, "admin_upload_count_prompt"))
        return True

    if stage == "public_count":
        if not text.isdigit():
            await update.message.reply_text(t(lang, "admin_need_number"))
            return True
        count = int(text)
        admin_pending.pop(user.id, None)
        res = await generate_questions_into_subject(
            context, update.effective_chat.id, lang,
            pending.get("subject_name", "قسم"), count,
            pending.get("text", ""), pending.get("pdf_bytes"),
            owner_id=0, charge_user_id=None, media_items=None
        )
        if res:
            _, ids = res
            await update.message.reply_text(
                t(lang, "admin_upload_done", name=pending.get("subject_name", "قسم"), n=len(ids))
            )
        else:
            await update.message.reply_text(t(lang, "admin_upload_failed"))
        return True
    return False


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text.strip()
    db.get_or_create_user(user.id, user.full_name, user.username or "")
    lang = get_lang(user.id)

    if text in (t("ar", "menu_btn"), t("en", "menu_btn"), "/menu"):
        await show_main_menu(update, context)
        return

    if is_admin(user.id) and _fresh_pending(admin_pending, user.id):
        if await handle_admin_text(update, context):
            return

    pending = _fresh_pending(user_pending, user.id)
    if pending:
        stage = pending.get("stage")
        if stage == "search_saved":
            user_pending.pop(user.id, None)
            rows = db.get_saved_quizzes(user.id, search=text)
            if not rows:
                await update.message.reply_text(t(lang, "saved_empty_search"),
                                                reply_markup=kbd.saved_menu_kb(lang))
                return
            items = []
            for r in rows:
                n = len(json.loads(r["question_ids"])) if r["question_ids"] else 0
                items.append((r["id"], t(lang, "saved_item", title=r["title"], n=n)))
            markup = InlineKeyboardMarkup(
                [[InlineKeyboardButton(lbl, callback_data=f"open_saved:{qid}")] for qid, lbl in items] +
                [[InlineKeyboardButton(t(lang, "back_btn"), callback_data="saved_menu")]]
            )
            await update.message.reply_text(t(lang, "search_results", q=text), reply_markup=markup)
            return

        if stage == "redeem_gift":
            user_pending.pop(user.id, None)
            ok, reason, pts = db.redeem_gift_code(user.id, text)
            if ok:
                await update.message.reply_text(
                    t(lang, "redeem_ok", points=pts), reply_markup=kbd.wallet_kb(lang)
                )
            else:
                key = {"invalid": "redeem_invalid", "used": "redeem_used",
                       "expired": "redeem_expired", "exhausted": "redeem_exhausted"}.get(reason, "redeem_invalid")
                await update.message.reply_text(t(lang, key), reply_markup=kbd.wallet_kb(lang))
            return

        if stage == "ask_topic":
            user_pending.pop(user.id, None)
            topic = text
            _set_pending(user_pending, user.id, {
                "stage": "choose_count",
                "source_type": "topic",
                "text": f"موضوع الدرس: {topic}. أعد أسئلة أكاديمية دقيقة حول هذا الموضوع.",
                "pdf_bytes": None,
                "media_parts": None,
                "file_name": topic,
                "subject_name": topic
            })
            cost = float(db.get_setting("point_cost_per_question", "1.0"))
            total = db.get_total_points(user.id)
            await update.message.reply_text(
                f"{t(lang, 'topic_label', name=topic)}\n\n"
                f"{t(lang, 'choose_count_title')}\n"
                f"{t(lang, 'cost_per_q_line', cost=cost)}\n"
                f"{t(lang, 'balance_line', total=total)}",
                reply_markup=kbd.count_selection_kb(lang, "topic", cost)
            )
            return

    if len(text) > 30:
        _set_pending(user_pending, user.id, {
            "stage": "choose_count",
            "source_type": "text",
            "text": text,
            "pdf_bytes": None,
            "media_parts": None,
            "file_name": "text",
            "subject_name": text[:40]
        })
        cost = float(db.get_setting("point_cost_per_question", "1.0"))
        total = db.get_total_points(user.id)
        await update.message.reply_text(
            f"{t(lang, 'text_received')}\n\n"
            f"{t(lang, 'choose_count_title')}\n"
            f"{t(lang, 'cost_per_q_line', cost=cost)}\n"
            f"{t(lang, 'balance_line', total=total)}",
            reply_markup=kbd.count_selection_kb(lang, "text", cost)
        )
        return

    await update.message.reply_text(t(lang, "send_file_now"),
                                    reply_markup=kbd.main_menu_kb(lang, is_admin(user.id)))


# ---------------- Callback router ----------------

async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user = query.from_user
    user_id = user.id
    db.get_or_create_user(user_id, user.full_name, user.username or "")
    lang = get_lang(user_id)
    chat_id = query.message.chat_id

    if data == "home":
        await show_main_menu(update, context)
        return

    if data == "saved_menu":
        await qa(query)
        text, markup = build_saved_view(user_id, lang)
        await safe_edit(query, text, markup)
        return

    if data == "create_first":
        await qa(query)
        await safe_edit(query, t(lang, "send_file_now"),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    if data == "search_saved":
        await qa(query)
        _set_pending(user_pending, user_id, {"stage": "search_saved"})
        await safe_edit(query, t(lang, "search_prompt"),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "back_btn"), callback_data="saved_menu")]]))
        return

    if data == "categories":
        await qa(query)
        rows = db.get_subjects(public_only=True)
        if not rows:
            await safe_edit(query, t(lang, "categories_empty"),
                            InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
            return
        btns = []
        for s in rows:
            cnt = db.count_questions(s["id"])
            btns.append([InlineKeyboardButton(f"📘 {s['name']} ({cnt})", callback_data=f"start_sub:{s['id']}")])
        btns.append([InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")])
        await safe_edit(query, t(lang, "categories_title"), InlineKeyboardMarkup(btns))
        return

    if data.startswith("open_saved:"):
        await qa(query)
        qid = int(data.split(":")[1])
        row = db.get_saved_quiz(qid, user_id)
        if not row:
            await safe_edit(query, t(lang, "saved_not_found"), kbd.saved_menu_kb(lang))
            return
        await safe_edit(query, t(lang, "saved_actions_title", title=row["title"]),
                        kbd.saved_actions_kb(lang, qid))
        return

    if data.startswith("resume_saved:") or data.startswith("retry_saved:"):
        is_resume = data.startswith("resume_saved:")
        qid = int(data.split(":")[1])
        row = db.get_saved_quiz(qid, user_id)
        if not row:
            await qa(query)
            await safe_edit(query, t(lang, "saved_not_found"), kbd.saved_menu_kb(lang))
            return
        q_ids = json.loads(row["question_ids"])
        questions = db.get_questions_by_ids(q_ids)
        if not questions:
            await qa(query, t(lang, "questions_gone"), True)
            return
        idx = 0
        answers = {}
        if is_resume:
            idx = min(row["current_idx"] or 0, len(questions) - 1)
            answers = json.loads(row["answers"]) if row["answers"] else {}
        db.save_session(user_id, 0, row["subject_name"], row["difficulty"] or "mixed",
                        q_ids, idx, answers, [])
        await qa(query)
        await send_or_edit_question(context, chat_id, user_id, edit_message_id=query.message.message_id)
        return

    if data.startswith("review_page:"):
        await qa(query)
        _, qid_s, page_s = data.split(":")
        qid = int(qid_s)
        page = int(page_s)
        row = db.get_saved_quiz(qid, user_id)
        if not row:
            await safe_edit(query, t(lang, "saved_not_found"), kbd.saved_menu_kb(lang))
            return
        text, page, pages = build_review_page(lang, row, page)
        await safe_edit(query, text, kbd.review_kb(lang, qid, page, pages))
        return

    if data.startswith("export_word:"):
        await qa(query)
        if not DOCX_AVAILABLE:
            await qa(query, "python-docx غير متاح", True)
            return
        _, kind, qid_s = data.split(":")
        qid = int(qid_s)
        row = db.get_saved_quiz(qid, user_id)
        if not row:
            await qa(query, t(lang, "saved_not_found"), True)
            return
        try:
            q_ids = json.loads(row["question_ids"])
            questions = db.get_questions_by_ids(q_ids)
            answers = json.loads(row["answers"]) if row["answers"] else {}
            include = (kind == "teacher")
            bio = build_quiz_docx(row["subject_name"] or row["title"], questions, answers, include)
            fname = f"{sanitize_filename(row['subject_name'] or row['title'])}_{kind}.docx"
            await context.bot.send_document(chat_id, document=InputFile(bio, filename=fname))
        except Exception as e:
            logger.exception(e)
            await qa(query, t(lang, "export_failed", err=str(e)[:120]), True)
        return

    if data.startswith("delete_saved:"):
        qid = int(data.split(":")[1])
        db.delete_saved_quiz(qid, user_id)
        await qa(query, t(lang, "saved_deleted"))
        text, markup = build_saved_view(user_id, lang)
        await safe_edit(query, text, markup)
        return

    if data.startswith("start_sub:"):
        await qa(query)
        sid = int(data.split(":")[1])
        count = int(db.get_setting("questions_per_quiz", "10"))
        questions = (
            db.get_random_questions(sid, "easy", count) +
            db.get_random_questions(sid, "medium", count) +
            db.get_random_questions(sid, "hard", count)
        )[:count]
        if not questions:
            await safe_edit(query, t(lang, "no_questions_subject"), kbd.saved_menu_kb(lang))
            return
        subjects = db.get_subjects(public_only=True)
        sub = next((s for s in subjects if s["id"] == sid), None)
        q_ids = [q["id"] for q in questions]
        db.save_session(user_id, sid, sub["name"] if sub else "قسم", "mixed", q_ids, 0, {}, [])
        await send_or_edit_question(context, chat_id, user_id, edit_message_id=query.message.message_id)
        return

    if data.startswith("gen_count:"):
        await qa(query)
        _, source_type, count_s = data.split(":")
        count = int(count_s)
        pending = _fresh_pending(user_pending, user_id)
        user_pending.pop(user_id, None)
        if not pending:
            await context.bot.send_message(chat_id, t(lang, "session_expired"),
                                           reply_markup=kbd.main_menu_kb(lang, is_admin(user_id)))
            return
        res = await generate_questions_into_subject(
            context, chat_id, lang,
            pending.get("subject_name", "اختبار"),
            count, pending.get("text", ""), pending.get("pdf_bytes"),
            owner_id=user_id, charge_user_id=user_id,
            media_items=pending.get("media_parts")
        )
        if not res:
            return
        subject_id, q_ids = res
        db.save_session(user_id, subject_id, pending.get("subject_name", "اختبار"),
                        "mixed", q_ids, 0, {}, [])
        await send_or_edit_question(context, chat_id, user_id)
        return

    # Wallet & settings & guide & misc
    if data == "wallet":
        await qa(query)
        text, markup, _ = build_wallet_view(user_id)
        await safe_edit(query, text, markup)
        return

    if data == "topup":
        await qa(query)
        await safe_edit(query, t(lang, "topup_info", admin=ADMIN_ID), kbd.wallet_kb(lang))
        return

    if data == "my_gifts":
        await qa(query)
        u = db.get_or_create_user(user_id)
        await safe_edit(query, t(lang, "my_gifts_info", v=float(u["gift_points"])), kbd.wallet_kb(lang))
        return

    if data == "redeem_gift":
        await qa(query)
        _set_pending(user_pending, user_id, {"stage": "redeem_gift"})
        await safe_edit(query, t(lang, "redeem_prompt"),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "back_btn"), callback_data="wallet")]]))
        return

    if data == "channel_bonus":
        u = db.get_or_create_user(user_id)
        if not u["channel_bonus_claimed"]:
            db.add_points(user_id, 25.0, bucket="gift")
            conn = db.get_conn()
            conn.execute("UPDATE users SET channel_bonus_claimed=1 WHERE user_id=?", (user_id,))
            conn.commit()
            conn.close()
            await qa(query, t(lang, "channel_bonus_done"))
        else:
            await qa(query, t(lang, "channel_bonus_already"))
        text, markup, _ = build_wallet_view(user_id)
        await safe_edit(query, text, markup)
        return

    if data == "settings":
        await qa(query)
        text, markup, _ = build_settings_view(user_id)
        await safe_edit(query, text, markup)
        return

    if data == "toggle_notif":
        db.toggle_notifications(user_id)
        await qa(query)
        text, markup, _ = build_settings_view(user_id)
        await safe_edit(query, text, markup)
        return

    if data == "toggle_lang":
        new_lang = db.toggle_language(user_id)
        await qa(query, t(new_lang, "lang_switched"))
        text, markup, _ = build_settings_view(user_id, new_lang)
        await safe_edit(query, text, markup)
        return

    if data == "toggle_mode":
        db.toggle_quiz_mode(user_id)
        await qa(query)
        text, markup, _ = build_settings_view(user_id)
        await safe_edit(query, text, markup)
        return

    if data == "guide":
        await qa(query)
        await safe_edit(query, t(lang, "guide_title"), kbd.guide_kb(lang))
        return

    if data == "guide_file":
        await qa(query)
        await safe_edit(query, t(lang, "guide_file_reply"),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    if data == "guide_audio":
        await qa(query)
        await safe_edit(query, t(lang, "guide_audio_reply"),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    if data == "guide_video":
        await qa(query)
        await safe_edit(query, t(lang, "guide_video_soon"), kbd.guide_kb(lang))
        return

    if data == "topic_quiz":
        await qa(query)
        _set_pending(user_pending, user_id, {"stage": "ask_topic"})
        await safe_edit(query, t(lang, "send_topic_prompt"),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    if data == "upload_big":
        await qa(query)
        await safe_edit(query, t(lang, "send_file_now"),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    if data == "games":
        await qa(query)
        await safe_edit(query, t(lang, "games_soon"),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    if data == "support":
        await qa(query)
        await safe_edit(query, t(lang, "support_reply", admin=ADMIN_ID),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    if data == "news_channel":
        await qa(query)
        ch = db.get_setting("channel_url", "https://t.me/telegram")
        await safe_edit(query, t(lang, "channel_reply", link=ch),
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    if data == "invite":
        await qa(query)
        me = await context.bot.get_me()
        u = db.get_or_create_user(user_id)
        link = f"https://t.me/{me.username}?start=ref_{user_id}"
        text = (
            f"{t(lang, 'invite_title')}\n\n"
            f"{t(lang, 'invite_link', link=link)}\n\n"
            f"{t(lang, 'invite_count', n=u['referral_count'])}\n"
            f"{t(lang, 'invite_note')}"
        )
        await safe_edit(query, text,
                        InlineKeyboardMarkup([[InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")]]))
        return

    # ---------------- Admin callbacks ----------------
    if data.startswith("admin") or data in ("restore_yes", "restore_no"):
        if not is_admin(user_id):
            await qa(query, t(lang, "admin_only"), True)
            return

        if data == "admin_panel":
            await qa(query)
            text = f"{t('ar', 'admin_title')}\n\n{t('ar', 'admin_help')}"
            await safe_edit(query, text, kbd.admin_kb("ar"))
            return

        if data == "admin_stats":
            await qa(query)
            st = db.get_stats()
            text = t("ar", "admin_stats_text", **st)
            await safe_edit(query, text, InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔙", callback_data="admin_panel")]]))
            return

        if data == "admin_broadcast":
            await qa(query)
            _set_pending(admin_pending, user_id, {"stage": "wait_broadcast_text"})
            await safe_edit(query, t("ar", "admin_broadcast_prompt"),
                            InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="admin_panel")]]))
            return

        if data == "admin_subjects":
            await qa(query)
            rows = db.get_subjects(public_only=True)
            if not rows:
                await safe_edit(query, t("ar", "admin_subjects_empty"),
                                InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="admin_panel")]]))
                return
            btns = []
            for s in rows:
                cnt = db.count_questions(s["id"])
                btns.append([InlineKeyboardButton(f"🗑 {s['name']} ({cnt})",
                                                  callback_data=f"admin_del_sub:{s['id']}")])
            btns.append([InlineKeyboardButton("🔙", callback_data="admin_panel")])
            await safe_edit(query, t("ar", "admin_subjects_title"), InlineKeyboardMarkup(btns))
            return

        if data.startswith("admin_del_sub:"):
            await qa(query)
            sid = int(data.split(":")[1])
            db.delete_subject(sid)
            rows = db.get_subjects(public_only=True)
            btns = [[InlineKeyboardButton(f"🗑 {s['name']} ({db.count_questions(s['id'])})",
                                          callback_data=f"admin_del_sub:{s['id']}")] for s in rows]
            btns.append([InlineKeyboardButton("🔙", callback_data="admin_panel")])
            text = t("ar", "admin_subjects_title") if rows else t("ar", "admin_subjects_empty")
            await safe_edit(query, text, InlineKeyboardMarkup(btns))
            return

        if data == "admin_gift_list":
            await qa(query)
            rows = db.list_gift_codes()
            if not rows:
                await safe_edit(query, t("ar", "admin_gift_list_empty"),
                                InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="admin_panel")]]))
                return
            btns = []
            for r in rows:
                btns.append([InlineKeyboardButton(
                    f"🗑 {r['code']} ({r['uses']}/{r['max_uses']}) · {r['points']} pts",
                    callback_data=f"admin_gift_del:{r['code']}"
                )])
            btns.append([InlineKeyboardButton("🔙", callback_data="admin_panel")])
            await safe_edit(query, t("ar", "admin_gift_list_title"), InlineKeyboardMarkup(btns))
            return

        if data.startswith("admin_gift_del:"):
            code = data.split(":")[1]
            db.delete_gift_code(code)
            await qa(query, t("ar", "admin_gift_deleted", code=code))
            rows = db.list_gift_codes()
            btns = [[InlineKeyboardButton(
                f"🗑 {r['code']} ({r['uses']}/{r['max_uses']}) · {r['points']} pts",
                callback_data=f"admin_gift_del:{r['code']}")] for r in rows]
            btns.append([InlineKeyboardButton("🔙", callback_data="admin_panel")])
            text = t("ar", "admin_gift_list_title") if rows else t("ar", "admin_gift_list_empty")
            await safe_edit(query, text, InlineKeyboardMarkup(btns))
            return

        if data == "admin_upload":
            await qa(query)
            _set_pending(admin_pending, user_id, {"stage": "wait_public_pdf"})
            await safe_edit(query, t("ar", "admin_upload_prompt"),
                            InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="admin_panel")]]))
            return

        if data == "admin_backup":
            await qa(query, t("ar", "admin_backup_done"))
            try:
                path = "backup_tmp.db"
                db.backup_db_to(path)
                with open(path, "rb") as f:
                    data_bytes = f.read()
                os.remove(path)
                await context.bot.send_document(
                    user_id, document=InputFile(BytesIO(data_bytes), filename="bot_data_backup.db")
                )
            except Exception as e:
                await context.bot.send_message(user_id, f"❌ {e}")
            return

        if data == "restore_yes":
            await qa(query)
            path = restore_pending.pop(user_id, None)
            if path and os.path.exists(path):
                try:
                    db.restore_db_from(path)
                    os.remove(path)
                    await safe_edit(query, t("ar", "admin_restore_yes"),
                                    InlineKeyboardMarkup([[InlineKeyboardButton("🔙", callback_data="admin_panel")]]))
                except Exception as e:
                    await safe_edit(query, f"❌ {e}")
            else:
                await safe_edit(query, t("ar", "admin_restore_no"))
            return

        if data == "restore_no":
            await qa(query)
            path = restore_pending.pop(user_id, None)
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except Exception:
                    pass
            await safe_edit(query, t("ar", "admin_restore_no"))
            return

    # ---------------- Quiz callbacks ----------------
    session_row = db.get_session(user_id)
    if not session_row:
        await qa(query, t(lang, "no_session_alert"), True)
        return

    q_ids = json.loads(session_row["question_ids"])
    questions = db.get_questions_by_ids(q_ids)
    if not questions:
        db.delete_session(user_id)
        await qa(query, t(lang, "questions_gone"), True)
        return
    idx = session_row["current_idx"]
    if idx >= len(questions):
        idx = len(questions) - 1
    answers = json.loads(session_row["answers"])
    saved_marks = json.loads(session_row["saved_marks"])

    if data.startswith("ans:"):
        choice = int(data.split(":")[1])
        answers[str(idx)] = choice
        db.save_session(user_id, session_row["subject_id"], session_row["subject_name"],
                        session_row["difficulty"], q_ids, idx, answers, saved_marks)
        await qa(query, t(lang, "answer_selected"))
        await send_or_edit_question(context, chat_id, user_id, edit_message_id=query.message.message_id)
        return

    if data == "hint":
        await qa(query)
        q = questions[idx]
        hint = q["hint"] or t(lang, "default_hint")
        await context.bot.send_message(chat_id, t(lang, "hint_msg", i=idx + 1, hint=hint))
        return

    if data == "save_q":
        if str(idx) not in saved_marks:
            saved_marks.append(str(idx))
        db.save_session(user_id, session_row["subject_id"], session_row["subject_name"],
                        session_row["difficulty"], q_ids, idx, answers, saved_marks)
        db.save_favorite_quiz(user_id, session_row["subject_name"], session_row["subject_name"],
                              session_row["difficulty"], q_ids, answers, idx)
        await qa(query, t(lang, "saved_toast"))
        await send_or_edit_question(context, chat_id, user_id, edit_message_id=query.message.message_id)
        return

    if data == "share_q":
        q = questions[idx]
        await qa(query, t(lang, "share_toast"))
        await context.bot.send_message(chat_id, t(lang, "share_text", q=q["question"]))
        return

    if data == "next_q":
        await qa(query)
        next_idx = idx + 1
        db.save_session(user_id, session_row["subject_id"], session_row["subject_name"],
                        session_row["difficulty"], q_ids, next_idx, answers, saved_marks)
        if next_idx >= len(questions):
            await finish_quiz(context, chat_id, user_id)
        else:
            await send_or_edit_question(context, chat_id, user_id, edit_message_id=query.message.message_id)
        return

    if data == "prev_q":
        await qa(query)
        prev_idx = max(0, idx - 1)
        db.save_session(user_id, session_row["subject_id"], session_row["subject_name"],
                        session_row["difficulty"], q_ids, prev_idx, answers, saved_marks)
        await send_or_edit_question(context, chat_id, user_id, edit_message_id=query.message.message_id)
        return

    if data == "finish_quiz":
        await qa(query)
        await finish_quiz(context, chat_id, user_id)
        return


# ---------------- Admin commands ----------------

async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(t(get_lang(update.effective_user.id), "admin_only"))
        return
    await update.message.reply_text(
        f"{t('ar', 'admin_title')}\n\n{t('ar', 'admin_help')}",
        reply_markup=kbd.admin_kb("ar")
    )


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    st = db.get_stats()
    await update.message.reply_text(t("ar", "admin_stats_text", **st))


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    text = " ".join(context.args or []).strip()
    if not text:
        await update.message.reply_text(t("ar", "admin_broadcast_usage"))
        return
    schedule_bg(do_broadcast(context, text))
    await update.message.reply_text(t("ar", "admin_broadcast_done", n=len(db.get_all_user_ids())))


async def cmd_gift_create(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    args = context.args or []
    try:
        code = args[0].upper()
        points = float(args[1])
        max_uses = int(args[2])
        days = int(args[3])
    except Exception:
        await update.message.reply_text(t("ar", "admin_gift_usage"))
        return
    db.create_gift_code(code, points, max_uses, days)
    await update.message.reply_text(
        t("ar", "admin_gift_created", code=code, points=points, max_uses=max_uses, days=days)
    )


async def cmd_gift_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    rows = db.list_gift_codes()
    if not rows:
        await update.message.reply_text(t("ar", "admin_gift_list_empty"))
        return
    lines = [t("ar", "admin_gift_list_title")]
    for r in rows:
        lines.append(f"• {r['code']} — {r['points']} pts — {r['uses']}/{r['max_uses']} — exp {r['expires_at'][:10]}")
    await update.message.reply_text("\n".join(lines))


async def cmd_gift_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("الاستخدام: /gift_delete CODE")
        return
    code = context.args[0].upper()
    db.delete_gift_code(code)
    await update.message.reply_text(t("ar", "admin_gift_deleted", code=code))


async def cmd_set_questions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("الاستخدام: /set_questions 10")
        return
    db.set_setting("questions_per_quiz", int(context.args[0]))
    await update.message.reply_text(f"✅ {context.args[0]}")


async def cmd_set_cost(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    try:
        val = float(context.args[0])
    except Exception:
        await update.message.reply_text("الاستخدام: /set_cost 1.0")
        return
    db.set_setting("point_cost_per_question", val)
    await update.message.reply_text(f"✅ {val}")


async def cmd_set_channel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text("الاستخدام: /set_channel https://t.me/...")
        return
    db.set_setting("channel_url", context.args[0])
    await update.message.reply_text("✅")


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    try:
        path = "backup_tmp.db"
        db.backup_db_to(path)
        with open(path, "rb") as f:
            data = f.read()
        os.remove(path)
        await context.bot.send_document(
            update.effective_chat.id,
            document=InputFile(BytesIO(data), filename="bot_data_backup.db")
        )
        await update.message.reply_text(t("ar", "admin_backup_done"))
    except Exception as e:
        await update.message.reply_text(f"❌ {e}")


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = get_lang(update.effective_user.id)
    if is_admin(update.effective_user.id):
        await update.message.reply_text(f"{t('ar', 'admin_title')}\n\n{t('ar', 'admin_help')}")
    else:
        await update.message.reply_text(t(lang, "guide_title"), reply_markup=kbd.guide_kb(lang))


# ---------------- Health server ----------------

async def start_health_server():
    global _health_runner
    from aiohttp import web

    async def health(request):
        return web.Response(text="Bot is running ✅")

    app_web = web.Application()
    app_web.router.add_get("/", health)
    app_web.router.add_get("/health", health)

    _health_runner = web.AppRunner(app_web)
    await _health_runner.setup()
    site = web.TCPSite(_health_runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"Health server listening on port {PORT}")


def main():
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError("Event loop is closed")
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    db.init_db()

    async def post_init(application: Application):
        await start_health_server()
        try:
            if application.job_queue:
                application.job_queue.run_daily(
                    daily_reset_job,
                    time=dtime(hour=17, minute=0, tzinfo=timezone.utc),
                    name="daily_reset"
                )
                logger.info("Daily reset job scheduled")
        except Exception as e:
            logger.warning(f"JobQueue scheduling failed: {e}")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .concurrent_updates(True)
        .post_init(post_init)
        .build()
    )

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("menu", menu_cmd))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("gift_create", cmd_gift_create))
    app.add_handler(CommandHandler("gift_list", cmd_gift_list))
    app.add_handler(CommandHandler("gift_delete", cmd_gift_delete))
    app.add_handler(CommandHandler("set_questions", cmd_set_questions))
    app.add_handler(CommandHandler("set_cost", cmd_set_cost))
    app.add_handler(CommandHandler("set_channel", cmd_set_channel))
    app.add_handler(CommandHandler("backup", cmd_backup))

    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handle_audio))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    logger.info("Bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
