from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup
from translations import t


def persistent_menu_kb(lang):
    return ReplyKeyboardMarkup([[t(lang, "menu_btn")]], resize_keyboard=True, is_persistent=True)


def main_menu_kb(lang, admin=False):
    rows = [
        [InlineKeyboardButton(t(lang, "btn_saved"), callback_data="saved_menu")],
        [InlineKeyboardButton(t(lang, "btn_topic"), callback_data="topic_quiz"),
         InlineKeyboardButton(t(lang, "btn_upload"), callback_data="upload_big")],
        [InlineKeyboardButton(t(lang, "btn_games"), callback_data="games")],
        [InlineKeyboardButton(t(lang, "btn_wallet"), callback_data="wallet"),
         InlineKeyboardButton(t(lang, "btn_invite"), callback_data="invite")],
        [InlineKeyboardButton(t(lang, "btn_settings"), callback_data="settings"),
         InlineKeyboardButton(t(lang, "btn_guide"), callback_data="guide")],
        [InlineKeyboardButton(t(lang, "btn_channel"), callback_data="news_channel"),
         InlineKeyboardButton(t(lang, "btn_support"), callback_data="support")],
    ]
    if admin:
        rows.append([InlineKeyboardButton(t(lang, "btn_admin"), callback_data="admin_panel")])
    return InlineKeyboardMarkup(rows)


def saved_menu_kb(lang, items=None):
    rows = []
    for qid, label in (items or []):
        rows.append([InlineKeyboardButton(label, callback_data=f"open_saved:{qid}")])
    rows.append([InlineKeyboardButton(t(lang, "btn_new_quiz"), callback_data="create_first")])
    rows.append([
        InlineKeyboardButton(t(lang, "btn_search"), callback_data="search_saved"),
        InlineKeyboardButton(t(lang, "btn_categories"), callback_data="categories"),
    ])
    rows.append([InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")])
    return InlineKeyboardMarkup(rows)


def saved_actions_kb(lang, quiz_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t(lang, "btn_resume"), callback_data=f"resume_saved:{quiz_id}")],
        [InlineKeyboardButton(t(lang, "btn_review"), callback_data=f"review_page:{quiz_id}:1"),
         InlineKeyboardButton(t(lang, "btn_retry"), callback_data=f"retry_saved:{quiz_id}")],
        [InlineKeyboardButton(t(lang, "btn_export_student"), callback_data=f"export_word:student:{quiz_id}"),
         InlineKeyboardButton(t(lang, "btn_export_teacher"), callback_data=f"export_word:teacher:{quiz_id}")],
        [InlineKeyboardButton(t(lang, "btn_delete_saved"), callback_data=f"delete_saved:{quiz_id}")],
        [InlineKeyboardButton(t(lang, "back_btn"), callback_data="saved_menu")],
    ])


def result_kb(lang, quiz_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t(lang, "btn_export_student"), callback_data=f"export_word:student:{quiz_id}"),
         InlineKeyboardButton(t(lang, "btn_export_teacher"), callback_data=f"export_word:teacher:{quiz_id}")],
        [InlineKeyboardButton(t(lang, "btn_review"), callback_data=f"review_page:{quiz_id}:1"),
         InlineKeyboardButton(t(lang, "btn_retry"), callback_data=f"retry_saved:{quiz_id}")],
        [InlineKeyboardButton(t(lang, "btn_saved"), callback_data="saved_menu"),
         InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")],
    ])


def review_kb(lang, quiz_id, page, pages):
    rows = []
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("⬅️", callback_data=f"review_page:{quiz_id}:{page-1}"))
    if page < pages:
        nav.append(InlineKeyboardButton("➡️", callback_data=f"review_page:{quiz_id}:{page+1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(t(lang, "back_btn"), callback_data=f"open_saved:{quiz_id}")])
    return InlineKeyboardMarkup(rows)


def guide_kb(lang):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t(lang, "guide_file"), callback_data="guide_file")],
        [InlineKeyboardButton(t(lang, "guide_audio"), callback_data="guide_audio")],
        [InlineKeyboardButton(t(lang, "guide_topic"), callback_data="topic_quiz")],
        [InlineKeyboardButton(t(lang, "guide_video"), callback_data="guide_video")],
        [InlineKeyboardButton(t(lang, "home_btn"), callback_data="home"),
         InlineKeyboardButton(t(lang, "btn_support"), callback_data="support")],
    ])


def wallet_kb(lang):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t(lang, "btn_topup"), callback_data="topup")],
        [InlineKeyboardButton(t(lang, "btn_my_gifts"), callback_data="my_gifts")],
        [InlineKeyboardButton(t(lang, "btn_redeem"), callback_data="redeem_gift")],
        [InlineKeyboardButton(t(lang, "btn_channel_bonus"), callback_data="channel_bonus")],
        [InlineKeyboardButton(t(lang, "btn_back_main"), callback_data="home")],
    ])


def settings_kb(lang, notif_on: bool, lang_name: str, mode_txt: str):
    notif_btn = t(lang, "btn_notif_off") if notif_on else t(lang, "btn_notif_on")
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(notif_btn, callback_data="toggle_notif")],
        [InlineKeyboardButton(t(lang, "btn_lang", lang=lang_name), callback_data="toggle_lang")],
        [InlineKeyboardButton(t(lang, "btn_mode", mode=mode_txt), callback_data="toggle_mode")],
        [InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")],
    ])


def count_selection_kb(lang, source_type, cost_per_q):
    rows = []
    for n in (5, 10, 15):
        rows.append([InlineKeyboardButton(
            t(lang, "count_btn", n=n, cost=n * cost_per_q),
            callback_data=f"gen_count:{source_type}:{n}"
        )])
    rows.append([InlineKeyboardButton(t(lang, "cancel_btn"), callback_data="home")])
    return InlineKeyboardMarkup(rows)


def question_kb(lang, options, selected, is_saved, idx, total):
    rows = []
    for i, opt in enumerate(options):
        prefix = "✅ " if selected == i else "⚪ "
        rows.append([InlineKeyboardButton(f"{prefix}{opt}", callback_data=f"ans:{i}")])
    rows.append([InlineKeyboardButton(t(lang, "btn_hint"), callback_data="hint")])
    save_label = t(lang, "btn_saved") if is_saved else t(lang, "btn_save")
    rows.append([
        InlineKeyboardButton(t(lang, "btn_finish"), callback_data="finish_quiz"),
        InlineKeyboardButton(t(lang, "btn_share"), callback_data="share_q"),
        InlineKeyboardButton(save_label, callback_data="save_q"),
    ])
    nav = []
    if idx > 0:
        nav.append(InlineKeyboardButton(t(lang, "btn_prev"), callback_data="prev_q"))
    nav.append(InlineKeyboardButton(t(lang, "btn_next"), callback_data="next_q"))
    rows.append(nav)
    return InlineKeyboardMarkup(rows)


def admin_kb(lang):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t(lang, "admin_stats_btn"), callback_data="admin_stats"),
         InlineKeyboardButton(t(lang, "admin_broadcast_btn"), callback_data="admin_broadcast")],
        [InlineKeyboardButton(t(lang, "admin_subjects_btn"), callback_data="admin_subjects"),
         InlineKeyboardButton(t(lang, "admin_gifts_btn"), callback_data="admin_gift_list")],
        [InlineKeyboardButton(t(lang, "admin_upload_btn"), callback_data="admin_upload"),
         InlineKeyboardButton(t(lang, "admin_backup_btn"), callback_data="admin_backup")],
        [InlineKeyboardButton(t(lang, "home_btn"), callback_data="home")],
    ])
