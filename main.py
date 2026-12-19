import os
import json
import logging
import asyncio
import random

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup
)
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
user_pending = {}
_health_runner = None


def is_admin(user_id: int) -> bool:
    return user_id == ADMIN_ID


def persistent_menu_kb():
    return ReplyKeyboardMarkup(
        [["☰ القائمة"]],
        resize_keyboard=True,
        is_persistent=True
    )


def main_menu_text(user_id: int) -> str:
    total = db.get_total_points(user_id)
    return (
        "👋 أهلاً بعودتك\n\n"
        "أرسل محتواك مباشرة، أو اختر «كيف أستخدم البوت؟» لتعرف خطوات إنشاء الكويز\n\n"
        f"💰 رصيدك المتاح: {total:.0f} نقطة\n"
        "تفاصيل الرصيد موجودة في «رصيدي وهداياي».\n"
        "تظهر تكلفة كل طلب قبل بدء التوليد."
    )


def main_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⭐ اختباراتي المحفوظة", callback_data="saved_menu")],
        [
            InlineKeyboardButton("🎯 اختبار من موضوع", callback_data="topic_quiz"),
            InlineKeyboardButton("📤 رفع ملف كبير", callback_data="upload_big"),
        ],
        [InlineKeyboardButton("🎮 ألعاب وتحديات أبيض", callback_data="games")],
        [
            InlineKeyboardButton("💰 رصيدي وهداياي", callback_data="wallet"),
            InlineKeyboardButton("🎁 دعوة صديق (+25)", callback_data="invite"),
        ],
        [
            InlineKeyboardButton("⚙️ الإعدادات واللغة", callback_data="settings"),
            InlineKeyboardButton("❓ دليل الاستخدام", callback_data="guide"),
        ],
        [
            InlineKeyboardButton("📢 قناة الأخبار", callback_data="news_channel"),
            InlineKeyboardButton("💬 الدعم الفني", callback_data="support"),
        ],
    ])


def saved_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🆕 إنشاء أول كويز", callback_data="create_first")],
        [
            InlineKeyboardButton("🔍 بحث عن اختبار", callback_data="search_saved"),
            InlineKeyboardButton("📁 الأقسام", callback_data="categories"),
        ],
        [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")],
    ])


def wallet_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 شحن الرصيد", callback_data="topup")],
        [InlineKeyboardButton("🎁 هداياي وصلاحيتها", callback_data="my_gifts")],
        [InlineKeyboardButton("🎟️ شحن كود هدية", callback_data="redeem_gift")],
        [InlineKeyboardButton("📢 اشترك بالقناة · 25 نقطة", callback_data="channel_bonus")],
        [InlineKeyboardButton("🔙 رجوع للقائمة الرئيسية", callback_data="home")],
    ])


def settings_keyboard(user_row):
    notif_btn = (
        "🔕 إيقاف إشعارات التجديد"
        if user_row["notifications"]
        else "🔔 تفعيل إشعارات التجديد"
    )
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(notif_btn, callback_data="toggle_notif")],
        [InlineKeyboardButton(
            f"🌐 اللغة / Language ({user_row['language']})",
            callback_data="toggle_lang"
        )],
        [InlineKeyboardButton(
            f"🚀 طريقة بدء الاختبارات ({user_row['quiz_mode']})",
            callback_data="toggle_mode"
        )],
        [InlineKeyboardButton("🏠 الرئيسية", callback_data="home")],
    ])


def guide_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📄 لدي ملف أو صور أو نص", callback_data="guide_file")],
        [InlineKeyboardButton("🎙️ تفريغ أو اختبار محاضرة صوتية", callback_data="guide_audio")],
        [InlineKeyboardButton("🎯 ليس لدي ملف (اسم درس أو موضوع)", callback_data="topic_quiz")],
        [InlineKeyboardButton("🎬 فيديو شرح", callback_data="guide_video")],
        [
            InlineKeyboardButton("🏠 الرئيسية", callback_data="home"),
            InlineKeyboardButton("💬 الدعم", callback_data="support"),
        ],
    ])


def count_selection_keyboard(source_type="file"):
    cost_per_q = float(db.get_setting("point_cost_per_question", "1.0"))
    kb = []
    for n in (5, 10, 15):
        cost = n * cost_per_q
        kb.append([InlineKeyboardButton(
            f"{n} أسئلة · {cost:.0f} نقطة",
            callback_data=f"gen_count:{source_type}:{n}"
        )])
    kb.append([InlineKeyboardButton("🚫 إلغاء", callback_data="home")])
    return InlineKeyboardMarkup(kb)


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
    for i, opt in enumerate(options):
        prefix = "✅ " if selected == i else "⚪ "
        kb.append([
            InlineKeyboardButton(f"{prefix}{opt}", callback_data=f"ans:{i}")
        ])

    kb.append([InlineKeyboardButton("💡 طلب تلميح", callback_data="hint")])

    save_label = "💾 محفوظ ✓" if is_saved else "💾 حفظ"
    kb.append([
        InlineKeyboardButton("🚫 إنهاء", callback_data="finish_quiz"),
        InlineKeyboardButton("🔗 مشاركة", callback_data="share_q"),
        InlineKeyboardButton(save_label, callback_data="save_q"),
    ])
    kb.append([InlineKeyboardButton("➡️ التالي", callback_data="next_q")])

    return header, InlineKeyboardMarkup(kb)


async def show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.get_or_create_user(user.id, user.full_name, user.username or "")
    text = main_menu_text(user.id)

    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(
            text,
            reply_markup=main_menu_keyboard()
        )
    elif update.message:
        await update.message.reply_text(
            text,
            reply_markup=persistent_menu_kb()
        )
        await update.message.reply_text(
            "اختر من القائمة:",
            reply_markup=main_menu_keyboard()
        )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.get_or_create_user(user.id, user.full_name, user.username or "")

    # معالجة الإحالة
    if context.args and context.args[0].startswith("ref_"):
        try:
            inviter = int(context.args[0].replace("ref_", ""))
            if inviter != user.id:
                db.register_referral(user.id, inviter)
        except Exception:
            pass

    await update.message.reply_text(
        main_menu_text(user.id),
        reply_markup=persistent_menu_kb()
    )
    await update.message.reply_text(
        "اختر من القائمة:",
        reply_markup=main_menu_keyboard()
    )


async def send_or_edit_question(context, chat_id, user_id, edit_message_id=None):
    session_row = db.get_session(user_id)
    if not session_row:
        await context.bot.send_message(
            chat_id,
            "لا توجد جلسة اختبار حالية.",
            reply_markup=main_menu_keyboard()
        )
        return

    q_ids = json.loads(session_row["question_ids"])
    questions = db.get_questions_by_ids(q_ids)
    if not questions:
        db.delete_session(user_id)
        await context.bot.send_message(
            chat_id,
            "انتهت الأسئلة أو حُذفت.",
            reply_markup=main_menu_keyboard()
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
        await context.bot.send_message(chat_id, "لا توجد جلسة نشطة.")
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

    # حفظ تلقائي في المفضلة عند الإنهاء
    db.save_favorite_quiz(
        user_id=user_id,
        title=session_row["subject_name"],
        subject_name=session_row["subject_name"],
        difficulty=session_row["difficulty"],
        q_ids=q_ids,
        answers=answers,
        current_idx=len(questions)
    )

    summary = (
        f"✅ انتهى الاختبار!\n\n"
        f"📚 المادة: {session_row['subject_name']}\n"
        f"🎯 الصعوبة: {session_row['difficulty']}\n"
        f"🏆 النتيجة: {score} / {total} ({percent}%)\n\n"
        "تم حفظ الاختبار في «⭐ اختباراتي المحفوظة»."
    )
    await context.bot.send_message(
        chat_id, summary,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⭐ اختباراتي المحفوظة", callback_data="saved_menu")],
            [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")]
        ])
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
            lines.append(f"{mark} س{d['index']}: {d['question'][:90]}...")
        report = "\n".join(lines)
        try:
            if len(report) > 4000:
                report = report[:4000] + "\n..."
            await context.bot.send_message(ADMIN_ID, report)
        except Exception as e:
            logger.warning(f"تعذر إرسال التقرير للمطور: {e}")

    db.delete_session(user_id)


async def generate_and_start_quiz(
    context, chat_id, user_id,
    subject_name, difficulty, count, source_text, pdf_bytes, file_name
):
    cost_per_q = float(db.get_setting("point_cost_per_question", "1.0"))
    total_cost = count * cost_per_q
    total_points = db.get_total_points(user_id)

    if total_points + 1e-9 < total_cost:
        await context.bot.send_message(
            chat_id,
            f"⚠️ رصيدك غير كافٍ.\n"
            f"💰 التكلفة المطلوبة: {total_cost:.2f} نقطة\n"
            f"💳 رصيدك المتاح: {total_points:.2f} نقطة",
            reply_markup=wallet_keyboard()
        )
        return

    if not db.consume_points(user_id, total_cost):
        await context.bot.send_message(chat_id, "⚠️ تعذر خصم النقاط.")
        return

    status = await context.bot.send_message(
        chat_id,
        f"⏳ بدء توليد {count} سؤال لمادة: {subject_name}\n"
        f"💰 تم خصم {total_cost:.2f} نقطة من رصيدك."
    )

    subject_row = db.add_subject(subject_name, file_name, owner_id=user_id)
    subject_id = subject_row["id"]

    # توزيع الأسئلة: 40% سهل، 40% متوسط، 20% صعب
    easy_n = max(1, round(count * 0.4))
    hard_n = max(1, round(count * 0.2)) if count >= 5 else 0
    med_n = max(0, count - easy_n - hard_n)

    plan = [("easy", easy_n), ("medium", med_n), ("hard", hard_n)]
    total_added = 0
    question_ids = []

    try:
        for diff, needed in plan:
            remaining = needed
            while remaining > 0:
                batch_size = min(3, remaining)
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=status.message_id,
                    text=(
                        f"⏳ جارٍ توليد الأسئلة ({diff})...\n"
                        f"تمت إضافة {total_added} من {count} سؤال."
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

        # جلب الأسئلة المضافة حديثاً لهذه المادة
        if difficulty == "mixed":
            all_q = (
                db.get_random_questions(subject_id, "easy", count) +
                db.get_random_questions(subject_id, "medium", count) +
                db.get_random_questions(subject_id, "hard", count)
            )
            random.shuffle(all_q)
            questions = all_q[:count]
        else:
            questions = db.get_random_questions(subject_id, difficulty, count)
            if not questions:
                questions = (
                    db.get_random_questions(subject_id, "easy", count) +
                    db.get_random_questions(subject_id, "medium", count) +
                    db.get_random_questions(subject_id, "hard", count)
                )[:count]

        question_ids = [q["id"] for q in questions]

        if not question_ids:
            # استرجاع النقاط عند الفشل
            db.add_points(user_id, total_cost, bucket="free")
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=status.message_id,
                text="⚠️ لم يتم توليد أسئلة صالحة. تم إرجاع النقاط إلى رصيدك."
            )
            return

        db.save_session(
            user_id=user_id,
            subject_id=subject_id,
            subject_name=subject_name,
            difficulty=difficulty,
            q_ids=question_ids,
            current_idx=0,
            answers={},
            saved_marks=[]
        )

        await context.bot.edit_message_text(
            chat_id=chat_id,
            message_id=status.message_id,
            text=f"✅ تم توليد {len(question_ids)} سؤال بنجاح! جارٍ بدء الاختبار..."
        )
        await send_or_edit_question(context, chat_id, user_id)

    except Exception as e:
        logger.exception(e)
        if total_added == 0:
            db.add_points(user_id, total_cost, bucket="free")
        await context.bot.edit_message_text(
            chat_id=chat_id,
            message_id=status.message_id,
            text=f"⚠️ توقف التوليد جزئياً: {e}"
        )


# ---------------- معالجة المحتوى والرسائل ----------------

async def handle_user_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    db.get_or_create_user(user.id, user.full_name, user.username or "")
    doc = update.message.document
    if not doc:
        return

    file_name = doc.file_name or "ملف"
    if not file_name.lower().endswith(".pdf"):
        await update.message.reply_text("⚠️ حالياً ندعم ملفات PDF فقط.")
        return

    status = await update.message.reply_text("⏳ جارٍ تحميل الملف وفحص محتواه...")
    try:
        tg_file = await doc.get_file()
        pdf_bytes = bytes(await tg_file.download_as_bytearray())

        if len(pdf_bytes) > 14 * 1024 * 1024:
            await status.edit_text("⚠️ حجم الملف أكبر من 14 ميجابايت.")
            return

        text = extract_pdf_text(pdf_bytes)
        usable = is_text_usable(text)

        user_pending[user.id] = {
            "stage": "choose_count",
            "source_type": "file",
            "text": text,
            "pdf_bytes": pdf_bytes,
            "file_name": file_name,
            "subject_name": os.path.splitext(file_name)[0]
        }

        info = (
            f"✅ تم استخراج {len(text)} حرف."
            if usable
            else "🖼️ تم تفعيل القراءة الذكية لملف PDF (Gemini Vision) ✅"
        )
        cost_per_q = float(db.get_setting("point_cost_per_question", "1.0"))
        total = db.get_total_points(user.id)

        await status.edit_text(
            f"{info}\n\n"
            "📊 اختر عدد الأسئلة المطلوب توليدها:\n"
            f"💰 تكلفة السؤال: {cost_per_q:.1f} نقطة\n"
            f"💳 رصيدك المتاح: {total:.2f} نقطة",
            reply_markup=count_selection_keyboard("file")
        )
    except Exception as e:
        logger.exception(e)
        await status.edit_text(f"❌ حدث خطأ أثناء قراءة الملف: {e}")


async def handle_user_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text.strip()

    # زر القائمة المستمر
    if text in ("☰ القائمة", "/menu"):
        await show_main_menu(update, context)
        return

    db.get_or_create_user(user.id, user.full_name, user.username or "")
    pending = user_pending.get(user.id)

    # بحث في المحفوظات
    if pending and pending["stage"] == "search_saved":
        user_pending.pop(user.id, None)
        rows = db.get_saved_quizzes(user.id, search=text)
        if not rows:
            await update.message.reply_text(
                "🔍 لا توجد نتائج مطابقة.",
                reply_markup=saved_menu_keyboard()
            )
            return
        kb = []
        for r in rows:
            q_count = len(json.loads(r["question_ids"]))
            kb.append([InlineKeyboardButton(
                f"📝 {r['title']} ({q_count} أسئلة)",
                callback_data=f"open_saved:{r['id']}"
            )])
        kb.append([InlineKeyboardButton("🔙 رجوع", callback_data="saved_menu")])
        await update.message.reply_text(
            f"🔍 نتائج البحث عن «{text}»:",
            reply_markup=InlineKeyboardMarkup(kb)
        )
        return

    # شحن كود هدية
    if pending and pending["stage"] == "redeem_gift":
        user_pending.pop(user.id, None)
        if text.upper() in ("ABIAD25", "GIFT25", "WELCOME25"):
            db.add_points(user.id, 25.0, bucket="gift")
            await update.message.reply_text(
                "✅ تم شحن 25 نقطة هدية إلى رصيدك!",
                reply_markup=wallet_keyboard()
            )
        else:
            await update.message.reply_text(
                "❌ كود الهدية غير صالح أو منتهي.",
                reply_markup=wallet_keyboard()
            )
        return

    # إدخال موضوع / درس
    if pending and pending["stage"] == "ask_topic":
        user_pending.pop(user.id, None)
        topic_name = text
        user_pending[user.id] = {
            "stage": "choose_count",
            "source_type": "topic",
            "text": f"موضوع الدرس: {topic_name}. قم بإعداد أسئلة أكاديمية دقيقة حول هذا الموضوع.",
            "pdf_bytes": None,
            "file_name": topic_name,
            "subject_name": topic_name
        }
        cost_per_q = float(db.get_setting("point_cost_per_question", "1.0"))
        total = db.get_total_points(user.id)
        await update.message.reply_text(
            f"🎯 الموضوع: {topic_name}\n\n"
            "📊 اختر عدد الأسئلة:\n"
            f"💰 تكلفة السؤال: {cost_per_q:.1f} نقطة\n"
            f"💳 رصيدك المتاح: {total:.2f} نقطة",
            reply_markup=count_selection_keyboard("topic")
        )
        return

    # إذا أرسل المستخدم نصاً مباشراً كمحتوى لإنشاء اختبار
    if not pending and len(text) > 30:
        user_pending[user.id] = {
            "stage": "choose_count",
            "source_type": "text",
            "text": text,
            "pdf_bytes": None,
            "file_name": "نص مباشر",
            "subject_name": text[:40]
        }
        cost_per_q = float(db.get_setting("point_cost_per_question", "1.0"))
        total = db.get_total_points(user.id)
        await update.message.reply_text(
            "📄 تم استلام النص.\n\n"
            "📊 اختر عدد الأسئلة:\n"
            f"💰 تكلفة السؤال: {cost_per_q:.1f} نقطة\n"
            f"💳 رصيدك المتاح: {total:.2f} نقطة",
            reply_markup=count_selection_keyboard("text")
        )
        return

    # للمطور: استكمال رفع المواد للقائمة العامة
    if is_admin(user.id) and user.id in admin_pending:
        await handle_admin_message(update, context)
        return


# ---------------- معالجة أزرار القائمة ----------------

async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data
    user = query.from_user
    user_id = user.id
    db.get_or_create_user(user_id, user.full_name, user.username or "")

    # القائمة الرئيسية
    if data == "home":
        await show_main_menu(update, context)
        return

    # الاختبارات المحفوظة
    if data == "saved_menu":
        await query.answer()
        rows = db.get_saved_quizzes(user_id)
        text = (
            "⭐ اختباراتي المحفوظة\n"
            "اختباراتك المفضلة بانتظارك هون ⭐\n"
            "بعد إنهاء أي اختبار اضغط «حفظ بالمفضلة» لتعود إليه وقت المراجعة."
        )
        await query.edit_message_text(text, reply_markup=saved_menu_keyboard())
        if rows:
            kb = []
            for r in rows[:8]:
                q_count = len(json.loads(r["question_ids"]))
                kb.append([InlineKeyboardButton(
                    f"📝 {r['title']} ({q_count} أسئلة)",
                    callback_data=f"open_saved:{r['id']}"
                )])
            kb.append([InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")])
            await context.bot.send_message(
                query.message.chat_id,
                "📚 محفوظاتك السابقة:",
                reply_markup=InlineKeyboardMarkup(kb)
            )
        return

    if data == "create_first":
        await query.answer()
        await query.edit_message_text(
            "📤 أرسل الآن ملف PDF أو نصاً مباشراً لبدء إنشاء الكويز.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")]
            ])
        )
        return

    if data == "search_saved":
        await query.answer()
        user_pending[user_id] = {"stage": "search_saved"}
        await query.edit_message_text(
            "🔍 اكتب كلمة من اسم الاختبار للبحث:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 رجوع", callback_data="saved_menu")]
            ])
        )
        return

    if data == "categories":
        await query.answer()
        subjects = db.get_subjects(owner_id=user_id)
        if not subjects:
            await query.edit_message_text(
                "📁 لا توجد أقسام متاحة حالياً.",
                reply_markup=saved_menu_keyboard()
            )
            return
        kb = []
        for s in subjects:
            cnt = db.count_questions(s["id"])
            kb.append([InlineKeyboardButton(
                f"📘 {s['name']} ({cnt} سؤال)",
                callback_data=f"start_sub:{s['id']}"
            )])
        kb.append([InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")])
        await query.edit_message_text("📁 الأقسام المتاحة:", reply_markup=InlineKeyboardMarkup(kb))
        return

    if data.startswith("open_saved:"):
        await query.answer()
        quiz_id = int(data.split(":")[1])
        row = db.get_saved_quiz(quiz_id, user_id)
        if not row:
            await query.edit_message_text("الاختبار غير موجود.", reply_markup=saved_menu_keyboard())
            return
        db.save_session(
            user_id=user_id,
            subject_id=0,
            subject_name=row["subject_name"],
            difficulty=row["difficulty"],
            q_ids=json.loads(row["question_ids"]),
            current_idx=min(row["current_idx"], len(json.loads(row["question_ids"])) - 1),
            answers=json.loads(row["answers"]) if row["answers"] else {},
            saved_marks=[]
        )
        await send_or_edit_question(context, query.message.chat_id, user_id, edit_message_id=query.message.message_id)
        return

    if data.startswith("start_sub:"):
        await query.answer()
        sid = int(data.split(":")[1])
        count = int(db.get_setting("questions_per_quiz", "10"))
        questions = (
            db.get_random_questions(sid, "easy", count) +
            db.get_random_questions(sid, "medium", count) +
            db.get_random_questions(sid, "hard", count)
        )[:count]
        if not questions:
            await query.edit_message_text("⚠️ لا توجد أسئلة في هذا القسم.", reply_markup=saved_menu_keyboard())
            return
        subjects = db.get_subjects()
        sub = next((s for s in subjects if s["id"] == sid), None)
        q_ids = [q["id"] for q in questions]
        db.save_session(user_id, sid, sub["name"] if sub else "قسم", "mixed", q_ids, 0, {}, [])
        await send_or_edit_question(context, query.message.chat_id, user_id, edit_message_id=query.message.message_id)
        return

    # الرصيد والهدايا
    if data == "wallet":
        await query.answer()
        u = db.get_or_create_user(user_id)
        total = float(u["free_points"]) + float(u["gift_points"]) + float(u["paid_points"])
        text = (
            f"💰 رصيدك: {total:.2f} نقطة\n\n"
            f"🔄 مجانية: {float(u['free_points']):.2f}\n"
            f"🎁 هدايا: {float(u['gift_points']):.2f}\n"
            f"💳 مدفوعة: {float(u['paid_points']):.2f}\n\n"
            "تُستهلك المجانية أولاً، ثم الهدايا الأقرب انتهاءً، ثم المدفوعة.\n"
            "الهدايا المنتهية أو الملغاة لا تدخل في الرصيد المتاح"
        )
        await query.edit_message_text(text, reply_markup=wallet_keyboard())
        return

    if data == "redeem_gift":
        await query.answer()
        user_pending[user_id] = {"stage": "redeem_gift"}
        await query.edit_message_text(
            "🎟️ أرسل كود الهدية الآن:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 رجوع", callback_data="wallet")]
            ])
        )
        return

    if data == "channel_bonus":
        await query.answer("تم تفعيل مكافأة الاشتراك +25 نقطة!", show_alert=True)
        u = db.get_or_create_user(user_id)
        if not u["channel_bonus_claimed"]:
            db.add_points(user_id, 25.0, bucket="gift")
            conn = db.get_conn()
            conn.execute("UPDATE users SET channel_bonus_claimed=1 WHERE user_id=?", (user_id,))
            conn.commit()
            conn.close()
        await query.edit_message_text(
            "✅ تم إضافة 25 نقطة هدية إلى رصيدك!",
            reply_markup=wallet_keyboard()
        )
        return

    if data in ("topup", "my_gifts"):
        await query.answer("قريباً!", show_alert=True)
        return

    # الإعدادات
    if data == "settings":
        await query.answer()
        u = db.get_or_create_user(user_id)
        notif_txt = "مفعّلة" if u["notifications"] else "متوقفة"
        text = (
            "⚙️ الإعدادات\n\n"
            "🔄 النقاط المجانية تتجدد يومياً عند الساعة 8 مساءً بتوقيت دمشق.\n"
            f"🔔 إشعارات التجديد: {notif_txt}\n"
            f"🌐 لغة البوت: {u['language']}\n"
            f"🚀 طريقة بدء الاختبارات: {u['quiz_mode']}\n\n"
            "إيقاف الإشعار لا يؤثر على تجدد نقاطك."
        )
        await query.edit_message_text(text, reply_markup=settings_keyboard(u))
        return

    if data == "toggle_notif":
        await query.answer("تم التبديل ✅")
        db.toggle_notifications(user_id)
        u = db.get_or_create_user(user_id)
        notif_txt = "مفعّلة" if u["notifications"] else "متوقفة"
        text = (
            "⚙️ الإعدادات\n\n"
            "🔄 النقاط المجانية تتجدد يومياً عند الساعة 8 مساءً بتوقيت دمشق.\n"
            f"🔔 إشعارات التجديد: {notif_txt}\n"
            f"🌐 لغة البوت: {u['language']}\n"
            f"🚀 طريقة بدء الاختبارات: {u['quiz_mode']}\n\n"
            "إيقاف الإشعار لا يؤثر على تجدد نقاطك."
        )
        await query.edit_message_text(text, reply_markup=settings_keyboard(u))
        return

    if data == "toggle_lang":
        await query.answer("Language switched")
        db.toggle_language(user_id)
        u = db.get_or_create_user(user_id)
        await query.edit_message_text(
            "⚙️ الإعدادات\n\nتم تغيير اللغة بنجاح.",
            reply_markup=settings_keyboard(u)
        )
        return

    if data == "toggle_mode":
        await query.answer("Mode updated")
        db.toggle_quiz_mode(user_id)
        u = db.get_or_create_user(user_id)
        await query.edit_message_text(
            f"⚙️ الإعدادات\n\n🚀 طريقة بدء الاختبارات: {u['quiz_mode']}",
            reply_markup=settings_keyboard(u)
        )
        return

    # دليل الاستخدام
    if data == "guide":
        await query.answer()
        text = (
            "❓ كيف أبدأ؟ اختر ما لديك الآن:\n\n"
            "سأوجهك مباشرة للخطوة الأنسب دون إطالة."
        )
        await query.edit_message_text(text, reply_markup=guide_keyboard())
        return

    if data == "guide_file":
        await query.answer()
        await query.edit_message_text(
            "📄 أرسل الآن ملف PDF أو صورة أو نصاً مباشراً وسنبدأ التوليد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 الرئيسية", callback_data="home")]
            ])
        )
        return

    if data in ("guide_audio", "guide_video"):
        await query.answer()
        await query.edit_message_text(
            "🎙️/🎬 هذه الميزة ستتوفر قريباً! حالياً يمكنك إرسال ملف PDF أو نص.",
            reply_markup=guide_keyboard()
        )
        return

    if data == "topic_quiz":
        await query.answer()
        user_pending[user_id] = {"stage": "ask_topic"}
        await query.edit_message_text(
            "🎯 أرسل الآن اسم الدرس أو الموضوع الذي تريد اختباراً حوله:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 الرئيسية", callback_data="home")]
            ])
        )
        return

    if data == "upload_big":
        await query.answer()
        await query.edit_message_text(
            "📤 أرسل الآن ملف PDF الكبير الخاص بك:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 الرئيسية", callback_data="home")]
            ])
        )
        return

    if data == "invite":
        await query.answer()
        me = await context.bot.get_me()
        u = db.get_or_create_user(user_id)
        link = f"https://t.me/{me.username}?start=ref_{user_id}"
        text = (
            "🎁 دعوة صديق (+25)\n\n"
            f"🔗 رابط الدعوة الخاص بك:\n{link}\n\n"
            f"👥 عدد أصدقائك المدعوين: {u['referral_count']}\n"
            "عند دخول صديق عبر رابطك تحصلان معاً على 25 نقطة هدية!"
        )
        await query.edit_message_text(
            text,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")]
            ])
        )
        return

    if data == "games":
        await query.answer()
        await query.edit_message_text(
            "🎮 ألعاب وتحديات أبيض\n\nقريباً جداً!",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")]
            ])
        )
        return

    if data == "support":
        await query.answer()
        await query.edit_message_text(
            f"💬 الدعم الفني\n\nراسل المطور: {ADMIN_ID}",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")]
            ])
        )
        return

    if data == "news_channel":
        await query.answer()
        ch = db.get_setting("channel_url", "https://t.me/telegram")
        await query.edit_message_text(
            f"📢 قناة الأخبار:\n{ch}",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")]
            ])
        )
        return

    # تأكيد عدد الأسئلة وبدء التوليد
    if data.startswith("gen_count:"):
        await query.answer()
        _, source_type, count_str = data.split(":")
        count = int(count_str)
        pending = user_pending.pop(user_id, None)
        if not pending:
            await query.edit_message_text("انتهت الجلسة، أعد إرسال الملف أو الموضوع.", reply_markup=main_menu_keyboard())
            return

        await generate_and_start_quiz(
            context=context,
            chat_id=query.message.chat_id,
            user_id=user_id,
            subject_name=pending.get("subject_name", "اختبار جديد"),
            difficulty="mixed",
            count=count,
            source_text=pending.get("text", ""),
            pdf_bytes=pending.get("pdf_bytes"),
            file_name=pending.get("file_name", "")
        )
        return

    # ---------------- داخل الاختبار ----------------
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
        db.save_favorite_quiz(
            user_id, session_row["subject_name"], session_row["subject_name"],
            session_row["difficulty"], q_ids, answers, idx
        )
        await query.answer("تم حفظ السؤال والاختبار في المفضلة 💾")
        await send_or_edit_question(
            context, query.message.chat_id, user_id,
            edit_message_id=query.message.message_id
        )
        return

    if data == "share_q":
        q = questions[idx]
        share_text = f"📝 سؤال من بوت الجامعة:\n{q['question']}\nجرّب الاختبار!"
        await query.answer("تم تجهيز المشاركة 🔗")
        await context.bot.send_message(chat_id=query.message.chat_id, text=share_text)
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


# ---------------- لوحة المطور ----------------

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        if update.message:
            await update.message.reply_text("⛔ للمطور فقط.")
        return
    await update.message.reply_text(
        "🛠 لوحة المطور:\nأرسل ملف PDF لإضافته كقسم عام لجميع المستخدمين.\n"
        "أو استخدم /set_questions لتحديد عدد الأسئلة."
    )


async def handle_admin_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id):
        await handle_user_document(update, context)
        return

    # إذا كان المطور يرفع ملفاً، نعرض له خيار القسم العام أو اختبار شخصي
    doc = update.message.document
    if not doc:
        return
    file_name = doc.file_name or "ملف"
    if not file_name.lower().endswith(".pdf"):
        await update.message.reply_text("⚠️ ندعم PDF فقط.")
        return

    status = await update.message.reply_text("⏳ جارٍ تحميل الملف...")
    tg_file = await doc.get_file()
    pdf_bytes = bytes(await tg_file.download_as_bytearray())
    text = extract_pdf_text(pdf_bytes)

    admin_pending[user.id] = {
        "stage": "ask_subject",
        "text": text,
        "pdf_bytes": pdf_bytes,
        "file_name": file_name
    }
    await status.edit_text(
        "✅ تم استلام ملف المطور.\nأرسل اسم القسم العام (مثلاً: عناية عملي 3)."
    )


async def handle_admin_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id) or user.id not in admin_pending:
        return
    pending = admin_pending[user.id]
    text_msg = update.message.text.strip()

    if pending["stage"] == "ask_subject":
        pending["subject_name"] = text_msg
        pending["stage"] = "ask_counts"
        await update.message.reply_text("أرسل عدد الأسئلة (مثلاً 10):")
        return

    if pending["stage"] == "ask_counts":
        if not text_msg.isdigit():
            await update.message.reply_text("أرسل رقماً صحيحاً.")
            return
        count = int(text_msg)
        admin_pending.pop(user.id, None)
        await generate_and_start_quiz(
            context=context,
            chat_id=update.effective_chat.id,
            user_id=user.id,
            subject_name=pending["subject_name"],
            difficulty="mixed",
            count=count,
            source_text=pending["text"],
            pdf_bytes=pending["pdf_bytes"],
            file_name=pending["file_name"]
        )


async def set_questions_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("الاستخدام: /set_questions 10")
        return
    db.set_setting("questions_per_quiz", int(context.args[0]))
    await update.message.reply_text("✅ تم التحديث.")


# ---------------- سيرفر الصحة و Python 3.14 ----------------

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
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("set_questions", set_questions_cmd))

    app.add_handler(CallbackQueryHandler(callback_router))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_admin_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_user_text))

    logger.info("Bot starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
