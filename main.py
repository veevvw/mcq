import os
import json
import logging
import asyncio
import random

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

import db
from ai_service import (
    extract_pdf_text,
    is_text_usable,
    generate_questions_batch
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
PORT = int(os.getenv("PORT", "10000"))

admin_pending = {}
_health_runner = None


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def main_menu_keyboard(is_admin_user=False):
    kb = [
        [InlineKeyboardButton("📚 المواد المتاحة", callback_data="subjects_menu")],
        [InlineKeyboardButton("💬 الدعم", callback_data="support"),
         InlineKeyboardButton("🏠 الرئيسية", callback_data="home")],
    ]
    if is_admin_user:
        kb.append([InlineKeyboardButton("🛠 لوحة المطور", callback_data="admin_panel")])
    return InlineKeyboardMarkup(kb)


def difficulty_keyboard(subject_id):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🟢 سهل", callback_data=f"diff:{subject_id}:easy"),
            InlineKeyboardButton("🟡 متوسط", callback_data=f"diff:{subject_id}:medium"),
            InlineKeyboardButton("🔴 صعب", callback_data=f"diff:{subject_id}:hard"),
        ],
        [InlineKeyboardButton("🎲 عشوائي / شامل", callback_data=f"diff:{subject_id}:mixed")],
        [InlineKeyboardButton("☰ القائمة", callback_data="home")]
    ])


def build_question_view(session_row, questions):
    idx = session_row["current_idx"]
    q = questions[idx]
    options = json.loads(q["options"])
    answers = json.loads(session_row["answers"])
    saved_marks = json.loads(session_row["saved_marks"])

    selected = answers.get(str(idx), None)
    is_saved = str(idx) in saved_marks

    total = len(questions)
    header = f"📝 السؤال {idx + 1} من {total}:\n\n{q['question']}\n\n"

    kb = []
    letters = ["A", "B", "C", "D"]
    for i, opt in enumerate(options):
        prefix = "✅ " if selected == i else f"{letters[i]}. "
        kb.append([
            InlineKeyboardButton(f"{prefix}{opt}", callback_data=f"ans:{i}")
        ])

    kb.append([InlineKeyboardButton("💡 طلب تلميح", callback_data="hint")])

    save_label = "💾 محفوظ ✓" if is_saved else "💾 حفظ"
    kb.append([
        InlineKeyboardButton(save_label, callback_data="save_q"),
        InlineKeyboardButton("🔗 مشاركة", callback_data="share_q"),
        InlineKeyboardButton("🚫 إنهاء", callback_data="finish_quiz"),
    ])
    kb.append([InlineKeyboardButton("➡️ التالي", callback_data="next_q")])
    kb.append([InlineKeyboardButton("☰ القائمة", callback_data="home")])

    return header, InlineKeyboardMarkup(kb)


async def send_or_edit_question(context, chat_id, user_id, edit_message_id=None):
    session_row = db.get_session(user_id)
    if not session_row:
        await context.bot.send_message(
            chat_id,
            "لا توجد جلسة اختبار حالية.",
            reply_markup=main_menu_keyboard(is_admin(user_id))
        )
        return

    q_ids = json.loads(session_row["question_ids"])
    questions = db.get_questions_by_ids(q_ids)
    if not questions:
        db.delete_session(user_id)
        await context.bot.send_message(
            chat_id,
            "انتهت الأسئلة أو حُذفت.",
            reply_markup=main_menu_keyboard(is_admin(user_id))
        )
        return

    idx = session_row["current_idx"]
    if idx >= len(questions):
        await finish_quiz(context, chat_id, user_id)
        return

    text, kb = build_question_view(session_row, questions)
    if edit_message_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=edit_message_id,
                text=text,
                reply_markup=kb
            )
            return
        except Exception:
            pass

    await context.bot.send_message(chat_id=chat_id, text=text, reply_markup=kb)


async def finish_quiz(context, chat_id, user_id):
    session_row = db.get_session(user_id)
    if not session_row:
        await context.bot.send_message(
            chat_id,
            "لا توجد جلسة نشطة.",
            reply_markup=main_menu_keyboard(is_admin(user_id))
        )
        return

    q_ids = json.loads(session_row["question_ids"])
    questions = db.get_questions_by_ids(q_ids)
    answers = json.loads(session_row["answers"])
    saved_marks = json.loads(session_row["saved_marks"])

    score = 0
    details = []
    for i, q in enumerate(questions):
        selected = answers.get(str(i), None)
        correct = q["correct_index"]
        is_correct = (selected == correct)
        if is_correct:
            score += 1
        details.append({
            "index": i + 1,
            "question": q["question"],
            "selected": selected,
            "correct": correct,
            "is_correct": is_correct,
            "saved": str(i) in saved_marks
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

    db.save_result(
        user_id, username, full_name,
        session_row["subject_name"], session_row["difficulty"],
        score, total, details
    )

    summary = (
        f"✅ انتهى الاختبار!\n\n"
        f"📚 المادة: {session_row['subject_name']}\n"
        f"🎯 الصعوبة: {session_row['difficulty']}\n"
        f"🏆 النتيجة: {score} / {total} ({percent}%)\n"
    )
    await context.bot.send_message(
        chat_id, summary,
        reply_markup=main_menu_keyboard(is_admin(user_id))
    )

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
            q_short = d["question"][:90]
            lines.append(f"{mark} س{d['index']}: {q_short}...")
        report = "\n".join(lines)

        try:
            if len(report) > 4000:
                report = report[:4000] + "\n..."
            await context.bot.send_message(ADMIN_ID, report)
        except Exception as e:
            logger.warning(f"تعذر إرسال التقرير للمطور: {e}")

    db.delete_session(user_id)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = (
        "👋 أهلاً بك في بوت الجامعة المطور!\n\n"
        "اختر إحدى المواد المتاحة لتبدأ اختبارك، أو تواصل مع الدعم."
    )
    await update.message.reply_text(
        text,
        reply_markup=main_menu_keyboard(is_admin(user.id))
    )


async def support_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = (
        "💬 للدعم والاستفسار:\n"
        f"تواصل مع المطور: {ADMIN_ID}"
    )
    await update.message.reply_text(msg)


async def subjects_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    subjects = db.get_subjects()
    if not subjects:
        await query.edit_message_text(
            "📭 لا توجد مواد متاحة حالياً.\nانتظر حتى يرفع المطور ملفات جديدة.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("☰ القائمة", callback_data="home")]
            ])
        )
        return

    kb = []
    for s in subjects:
        c_easy = db.count_questions(s["id"], "easy")
        c_med = db.count_questions(s["id"], "medium")
        c_hard = db.count_questions(s["id"], "hard")
        label = f"📘 {s['name']}  (س:{c_easy} | م:{c_med} | ص:{c_hard})"
        kb.append([InlineKeyboardButton(label, callback_data=f"sub:{s['id']}")])
    kb.append([InlineKeyboardButton("☰ القائمة", callback_data="home")])

    await query.edit_message_text(
        "📚 اختر المادة التي تريد الاختبار فيها:",
        reply_markup=InlineKeyboardMarkup(kb)
    )


async def subject_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    subject_id = int(query.data.split(":")[1])
    await query.edit_message_text(
        "🎯 اختر مستوى الصعوبة:",
        reply_markup=difficulty_keyboard(subject_id)
    )


async def start_quiz(update: Update, context: ContextTypes.DEFAULT_TYPE,
                     subject_id: int, difficulty: str):
    query = update.callback_query
    user_id = query.from_user.id

    subjects = db.get_subjects()
    subject_row = next((s for s in subjects if s["id"] == subject_id), None)
    if not subject_row:
        await query.edit_message_text(
            "المادة غير موجودة.",
            reply_markup=main_menu_keyboard(is_admin(user_id))
        )
        return

    try:
        limit = int(db.get_setting("questions_per_quiz", "10"))
    except ValueError:
        limit = 10

    if difficulty == "mixed":
        q_easy = db.get_random_questions(subject_id, "easy", limit)
        q_med = db.get_random_questions(subject_id, "medium", limit)
        q_hard = db.get_random_questions(subject_id, "hard", limit)
        all_q = list(q_easy) + list(q_med) + list(q_hard)
        random.shuffle(all_q)
        questions = all_q[:limit]
    else:
        questions = db.get_random_questions(subject_id, difficulty, limit)

    if not questions:
        await query.edit_message_text(
            f"⚠️ لا توجد أسئلة كافية لهذه الصعوبة في مادة {subject_row['name']}.",
            reply_markup=difficulty_keyboard(subject_id)
        )
        return

    q_ids = [q["id"] for q in questions]
    db.save_session(
        user_id=user_id,
        subject_id=subject_id,
        subject_name=subject_row["name"],
        difficulty=difficulty,
        q_ids=q_ids,
        current_idx=0,
        answers={},
        saved_marks=[]
    )

    await send_or_edit_question(
        context, query.message.chat_id, user_id,
        edit_message_id=query.message.message_id
    )


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        if update.callback_query:
            await update.callback_query.answer("⛔ للمطور فقط", show_alert=True)
        elif update.message:
            await update.message.reply_text("⛔ هذا الأمر للمطور فقط.")
        return

    text = (
        "🛠 لوحة المطور:\n\n"
        "• أرسل ملف PDF لتوليد أسئلة تلقائياً.\n"
        "• أو استخدم زر صفحة الرفع.\n\n"
        f"عدد الأسئلة للاختبار الواحد حالياً: {db.get_setting('questions_per_quiz', '10')}\n"
        "لتغييره أرسل: /set_questions 15"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📤 فتح صفحة الرفع", callback_data="upload_page")],
        [InlineKeyboardButton("📚 إدارة المواد", callback_data="admin_subjects")],
        [InlineKeyboardButton("☰ القائمة", callback_data="home")]
    ])

    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(text, reply_markup=kb)
    elif update.message:
        await update.message.reply_text(text, reply_markup=kb)


async def upload_page(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return
    await query.edit_message_text(
        "📤 أرسل الآن ملف PDF يحتوي المحتوى العلمي للمادة.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("☰ القائمة", callback_data="home")]
        ])
    )


async def admin_subjects_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return

    subjects = db.get_subjects()
    if not subjects:
        await query.edit_message_text(
            "📭 لا توجد مواد مضافة.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("☰ القائمة", callback_data="home")]
            ])
        )
        return

    kb = []
    for s in subjects:
        total_q = db.count_questions(s["id"])
        kb.append([
            InlineKeyboardButton(
                f"📘 {s['name']} ({total_q} سؤال)",
                callback_data=f"sub:{s['id']}"
            ),
            InlineKeyboardButton("🗑 حذف", callback_data=f"del_sub:{s['id']}")
        ])
    kb.append([InlineKeyboardButton("☰ القائمة", callback_data="home")])

    await query.edit_message_text(
        "📚 إدارة المواد:",
        reply_markup=InlineKeyboardMarkup(kb)
    )


async def delete_subject_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if not is_admin(query.from_user.id):
        return

    subject_id = int(query.data.split(":")[1])
    db.delete_subject(subject_id)
    await query.edit_message_text(
        "✅ تم حذف المادة وأسئلتها.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📚 إدارة المواد", callback_data="admin_subjects")],
            [InlineKeyboardButton("☰ القائمة", callback_data="home")]
        ])
    )


async def handle_admin_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        return

    doc = update.message.document
    if not doc:
        return

    file_name = doc.file_name or "ملف"
    if not file_name.lower().endswith(".pdf"):
        await update.message.reply_text("⚠️ حالياً ندعم ملفات PDF فقط.")
        return

    status_msg = await update.message.reply_text(
        "⏳ جارٍ تحميل الملف وفحص محتواه..."
    )

    try:
        tg_file = await doc.get_file()
        pdf_bytes = bytes(await tg_file.download_as_bytearray())

        if len(pdf_bytes) > 14 * 1024 * 1024:
            await status_msg.edit_text(
                "⚠️ حجم الملف أكبر من 14 ميجابايت، وهذا يتجاوز حد القراءة المباشرة."
            )
            return

        text = extract_pdf_text(pdf_bytes)
        usable = is_text_usable(text)

        admin_pending[user.id] = {
            "stage": "ask_subject",
            "text": text,
            "pdf_bytes": pdf_bytes,
            "file_name": file_name
        }

        if usable:
            info = f"✅ تم استخراج {len(text)} حرف من الملف."
        else:
            info = (
                "🖼️ الملف يبدو صوراً ممسوحة أو بترميز خطوط خاص "
                "(نص مستخرج: "
                f"{len(text)} حرف فقط).\n"
                "تم تفعيل القراءة الذكية عبر Gemini Vision ✅"
            )

        await status_msg.edit_text(
            f"{info}\n\n"
            "الآن أرسل اسم المادة (مثلاً: عناية عملي 3)."
        )
    except Exception as e:
        logger.exception(e)
        await status_msg.edit_text(f"❌ حدث خطأ أثناء قراءة الملف: {e}")


async def handle_admin_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        return

    pending = admin_pending.get(user.id)
    if not pending:
        return

    text_msg = update.message.text.strip()

    if pending["stage"] == "ask_subject":
        pending["subject_name"] = text_msg
        pending["stage"] = "ask_counts"
        await update.message.reply_text(
            "📊 كم سؤالاً تريد توليده لكل مستوى صعوبة؟\n"
            "أرسل 3 أرقام مفصولة بمسافات: `سهل متوسط صعب`\n"
            "مثال: `5 5 5`"
        )
        return

    if pending["stage"] == "ask_counts":
        parts = text_msg.split()
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            await update.message.reply_text(
                "⚠️ أرسل 3 أرقام مفصولة بمسافات مثل: 5 5 5"
            )
            return

        easy_n, med_n, hard_n = [int(p) for p in parts]
        subject_name = pending["subject_name"]
        file_name = pending["file_name"]
        source_text = pending["text"]
        pdf_bytes = pending.get("pdf_bytes")

        subject_row = db.add_subject(subject_name, file_name)
        subject_id = subject_row["id"]

        mode_note = (
            "📖 الوضع: قراءة نصية سريعة"
            if is_text_usable(source_text)
            else "🖼️ الوضع: قراءة ذكية PDF/صور عبر Gemini"
        )

        status = await update.message.reply_text(
            f"⏳ بدء توليد الأسئلة لمادة: {subject_name}\n"
            f"(سهل: {easy_n} | متوسط: {med_n} | صعب: {hard_n})\n"
            f"{mode_note}"
        )

        total_added = 0
        plan = [("easy", easy_n), ("medium", med_n), ("hard", hard_n)]

        try:
            for diff, count in plan:
                remaining = count
                while remaining > 0:
                    batch_size = min(3, remaining)
                    await context.bot.edit_message_text(
                        chat_id=update.effective_chat.id,
                        message_id=status.message_id,
                        text=(
                            f"⏳ جارٍ توليد أسئلة ({diff})...\n"
                            f"تمت إضافة {total_added} سؤال حتى الآن.\n"
                            f"{mode_note}"
                        )
                    )
                    qs = await generate_questions_batch(
                        source_text, diff, batch_size, pdf_bytes=pdf_bytes
                    )
                    if not qs:
                        break
                    for q in qs:
                        db.add_question(
                            subject_id, diff,
                            q["question"], q["options"],
                            q["correct_index"], q.get("hint", ""),
                            q.get("explanation", "")
                        )
                        total_added += 1
                    remaining -= len(qs)
                    await asyncio.sleep(1)

            await context.bot.edit_message_text(
                chat_id=update.effective_chat.id,
                message_id=status.message_id,
                text=(
                    f"✅ تم إضافة المادة `{subject_name}` بنجاح!\n"
                    f"إجمالي الأسئلة المولدة: {total_added}"
                )
            )
        except Exception as e:
            logger.exception(e)
            await context.bot.edit_message_text(
                chat_id=update.effective_chat.id,
                message_id=status.message_id,
                text=(
                    f"⚠️ توقف التوليد جزئياً: {e}\n"
                    f"تم حفظ {total_added} سؤال."
                )
            )

        admin_pending.pop(user.id, None)


async def set_questions_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("الاستخدام: /set_questions 15")
        return
    val = int(context.args[0])
    db.set_setting("questions_per_quiz", val)
    await update.message.reply_text(f"✅ تم ضبط عدد أسئلة الاختبار على {val}.")


async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user_id = query.from_user.id

    if data == "home":
        await query.answer()
        await query.edit_message_text(
            "🏠 القائمة الرئيسية:\nاختر ما تريد:",
            reply_markup=main_menu_keyboard(is_admin(user_id))
        )
        return

    if data == "support":
        await query.answer()
        await query.edit_message_text(
            f"💬 الدعم الفني:\nراسل المطور: {ADMIN_ID}",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("☰ القائمة", callback_data="home")]
            ])
        )
        return

    if data == "subjects_menu":
        await subjects_callback(update, context)
        return

    if data.startswith("sub:"):
        await subject_selected(update, context)
        return

    if data.startswith("diff:"):
        await query.answer()
        _, sid, diff = data.split(":")
        await start_quiz(update, context, int(sid), diff)
        return

    if data == "admin_panel":
        await admin_panel(update, context)
        return

    if data == "upload_page":
        await upload_page(update, context)
        return

    if data == "admin_subjects":
        await admin_subjects_callback(update, context)
        return

    if data.startswith("del_sub:"):
        await delete_subject_callback(update, context)
        return

    # ------ داخل الاختبار ------
    session_row = db.get_session(user_id)
    if not session_row:
        await query.answer("لا توجد جلسة اختبار نشطة.", show_alert=True)
        return

    q_ids = json.loads(session_row["question_ids"])
    questions = db.get_questions_by_ids(q_ids)
    idx = session_row["current_idx"]
    answers = json.loads(session_row["answers"])
    saved_marks = json.loads(session_row["saved_marks"])

    if data.startswith("ans:"):
        choice = int(data.split(":")[1])
        answers[str(idx)] = choice
        db.save_session(
            user_id, session_row["subject_id"], session_row["subject_name"],
            session_row["difficulty"], q_ids, idx, answers, saved_marks
        )
        await query.answer("تم اختيار الإجابة ✅")
        await send_or_edit_question(
            context, query.message.chat_id, user_id,
            edit_message_id=query.message.message_id
        )
        return

    if data == "hint":
        await query.answer()
        q = questions[idx]
        hint = q["hint"] or "راجع المفاهيم الأساسية المتعلقة بالسؤال."
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"💡 تلميح للسؤال {idx + 1}:\n{hint}"
        )
        return

    if data == "save_q":
        if str(idx) not in saved_marks:
            saved_marks.append(str(idx))
        db.save_session(
            user_id, session_row["subject_id"], session_row["subject_name"],
            session_row["difficulty"], q_ids, idx, answers, saved_marks
        )
        await query.answer("تم حفظ السؤال والجلسة 💾")
        await send_or_edit_question(
            context, query.message.chat_id, user_id,
            edit_message_id=query.message.message_id
        )
        return

    if data == "share_q":
        q = questions[idx]
        share_text = f"📝 سؤال من بوت الجامعة:\n{q['question']}\nجرّب الاختبار!"
        await query.answer("تم تجهيز المشاركة 🔗")
        await context.bot.send_message(
            chat_id=query.message.chat_id, text=share_text
        )
        return

    if data == "next_q":
        await query.answer()
        next_idx = idx + 1
        db.save_session(
            user_id, session_row["subject_id"], session_row["subject_name"],
            session_row["difficulty"], q_ids, next_idx, answers, saved_marks
        )
        if next_idx >= len(questions):
            await finish_quiz(context, query.message.chat_id, user_id)
        else:
            await send_or_edit_question(
                context, query.message.chat_id, user_id,
                edit_message_id=query.message.message_id
            )
        return

    if data == "finish_quiz":
        await query.answer()
        await finish_quiz(context, query.message.chat_id, user_id)
        return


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

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("support", support_cmd))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("set_questions", set_questions_cmd))

    app.add_handler(CallbackQueryHandler(callback_router))

    app.add_handler(MessageHandler(filters.Document.ALL, handle_admin_document))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_admin_message)
    )

    logger.info("Bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
