import os
import sys
import json
import logging
import re
import html
import tempfile
import subprocess
import threading
import http.server
import socketserver
import urllib.parse
from pathlib import Path

import requests
from bs4 import BeautifulSoup
import telebot
from telebot import types

# UTF-8 stdout setup for Windows
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

# Start background HTTP health-check server for Render Web Service (Free Tier)
def start_health_server():
    port = int(os.environ.get("PORT", 8080))
    class HealthHandler(http.server.SimpleHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("Telegram Translator Bot is running 24/7!".encode("utf-8"))
        def log_message(self, format, *args):
            pass

    try:
        server = socketserver.TCPServer(("0.0.0.0", port), HealthHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        logger.info(f"Health check HTTP server started on port {port}")
    except Exception as e:
        logger.warning(f"Could not start HTTP health server on port {port}: {e}")

# Try importing Gemini SDK
try:
    from google import genai
    from google.genai import types as genai_types
    GEMINI_SDK_AVAILABLE = True
except ImportError:
    GEMINI_SDK_AVAILABLE = False

# Speech recognition & audio
import speech_recognition as sr
import imageio_ffmpeg

FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()

# Logger setup
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Load config
try:
    import config
    BOT_TOKEN = getattr(config, "TELEGRAM_BOT_TOKEN", "8880112364:AAE2avrVcOz2bNQZio_O9IXr-VG5LFZGnuA")
    CONFIG_GEMINI_KEY = getattr(config, "GEMINI_API_KEY", "")
except Exception:
    BOT_TOKEN = "8880112364:AAE2avrVcOz2bNQZio_O9IXr-VG5LFZGnuA"
    CONFIG_GEMINI_KEY = ""

bot = telebot.TeleBot(BOT_TOKEN, parse_mode=None)

# Persistent settings
DATA_FILE = Path(__file__).parent / "user_settings.json"

def load_settings():
    if DATA_FILE.exists():
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
                clean = {}
                for k, v in raw.items():
                    if isinstance(v, dict):
                        clean[str(k)] = v
                    elif isinstance(v, str):
                        clean[str(k)] = {"mode": v}
                    else:
                        clean[str(k)] = {"mode": "sl"}
                return clean
        except Exception as e:
            logger.error(f"Error loading settings: {e}")
            return {}
    return {}

def save_settings(settings):
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Error saving settings: {e}")

user_settings = load_settings()

def get_user_data(user_id):
    uid = str(user_id)
    val = user_settings.get(uid)
    if isinstance(val, dict):
        return val
    elif isinstance(val, str):
        user_settings[uid] = {"mode": val}
    else:
        user_settings[uid] = {"mode": "sl"}
    return user_settings[uid]

def get_user_mode(user_id):
    data = get_user_data(user_id)
    return data.get("mode", "sl")

def set_user_mode(user_id, mode):
    data = get_user_data(user_id)
    data["mode"] = mode
    user_settings[str(user_id)] = data
    save_settings(user_settings)

def is_valid_gemini_key_format(key: str) -> bool:
    if not key or not isinstance(key, str):
        return False
    k = key.strip()
    return len(k) >= 25 and (k.startswith("AIzaSy") or k.startswith("AIza"))

def get_gemini_api_key(user_id=None):
    if user_id:
        data = get_user_data(user_id)
        user_key = data.get("api_key", "").strip()
        if is_valid_gemini_key_format(user_key):
            return user_key
    
    if is_valid_gemini_key_format(CONFIG_GEMINI_KEY):
        return CONFIG_GEMINI_KEY
    
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if is_valid_gemini_key_format(env_key):
        return env_key
        
    return ""

def set_user_api_key(user_id, key):
    data = get_user_data(user_id)
    data["api_key"] = key.strip()
    user_settings[str(user_id)] = data
    save_settings(user_settings)

def get_keyboard(user_id):
    mode = get_user_mode(user_id)
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    
    btn_slo = types.KeyboardButton(f"🇸🇮 Словенский ⇄ RU {'✅' if mode == 'sl' else ''}")
    btn_eng = types.KeyboardButton(f"🇬🇧 Английский ⇄ RU {'✅' if mode == 'en' else ''}")
    btn_help = types.KeyboardButton("ℹ️ Помощь / Словарь")
    
    markup.add(btn_slo, btn_eng)
    markup.add(btn_help)
    return markup

def is_cyrillic(text: str) -> bool:
    return bool(re.search(r'[\u0400-\u04FF]', text))

# Expanded natural Slovenian dictionary for business & everyday terms
SLO_IDIOMS_RU_TO_SL = {
    "руководитель": {
        "primary": "Vodja",
        "alternatives": "💡 **Варианты:**\n• *Vodja* — (общепринятое: руководитель, тимлид, начальник отдела/проекта)\n• *Šef* — (разговорное: босс, начальник)\n• *Direktor* — (директор, высшее руководство)\n• *Predstojnik* — (официальное: глава учреждения)\n*(Слово «nadzornik» в словенском означает только «инспектор / член надзорного совета»)*"
    },
    "начальник": {
        "primary": "Vodja",
        "alternatives": "💡 **Варианты:**\n• *Vodja* — (официально и нейтрально)\n• *Šef* — (в разговорной речи: moj šef)\n• *Predpostavljeni* — (непосредственный начальник)"
    },
    "мой руководитель": {
        "primary": "Moj vodja",
        "alternatives": "💡 **Варианты:**\n• *Moj vodja* — (нейтрально / на работе)\n• *Moj šef* — (разговорно: мой шеф/начальник)"
    },
    "угощайтесь": {
        "primary": "Kar postrezite si!",
        "alternatives": "💡 **Варианты:**\n• *Kar postrezite si!* — (радушно на «Вы» или группе людей)\n• *Kar postrezi si!* — (на «ты», одному человеку)\n• *Privoščite si!* — («угощайтесь / не стесняйтесь»)\n• *Izvolite!* — («пожалуйста / берите»)"
    },
    "угощайся": {
        "primary": "Kar postrezi si!",
        "alternatives": "💡 **Варианты:**\n• *Kar postrezi si!* — (на «ты»)\n• *Kar postrezite si!* — (на «Вы»)\n• *Privošči si!* — («не стесняйся, пробуй»)"
    },
    "приятного аппетита": {
        "primary": "Dober tek!",
        "alternatives": "💡 **Варианты:**\n• *Dober tek!* — (стандартное и общепринятое)"
    },
    "добро пожаловать": {
        "primary": "Dobrodošli!",
        "alternatives": "💡 **Варианты:**\n• *Dobrodošli!* — (на «Вы» или группе)\n• *Dobrodošel!* — (мужчине на «ты»)\n• *Dobrodošla!* — (женщине на «ты»)"
    },
    "будьте здоровы": {
        "primary": "Na zdravje!",
        "alternatives": "💡 **Варианты:**\n• *Na zdravje!* — (при тосте или чихании)\n• *Bog požegnaj!* — (традиционное при чихании)"
    },
    "коллега": {
        "primary": "Sodelavec",
        "alternatives": "💡 **Варианты:**\n• *Sodelavec* — (мужчина-коллега)\n• *Sodelavka* — (женщина-коллега)\n• *Kolega / Kolegica* — (коллега по профессии)"
    },
    "сотрудник": {
        "primary": "Zaposleni",
        "alternatives": "💡 **Варианты:**\n• *Zaposleni* — (сотрудник компании / работник)\n• *Sodelavec* — (коллега по работе)\n• *Delavec* — (работник)"
    },
    "совещание": {
        "primary": "Sestanek",
        "alternatives": "💡 **Варианты:**\n• *Sestanek* — (рабочая встреча / совещание)"
    }
}

# Regex substitutions to filter out awkward machine translations
SLO_POST_CORRECTIONS = [
    (r'\bnadzornik\b', 'vodja'),
    (r'\bnadzornika\b', 'vodjo'),
    (r'\bnadzorniku\b', 'vodji'),
    (r'\bnadzornikom\b', 'vodjem'),
    (r'\bnadzorniki\b', 'vodje'),
    (r'\bpomagaj si sam\b', 'kar postrezi si'),
    (r'\bpomagajte si sami\b', 'kar postrezite si'),
    (r'\bpomagaj si\b', 'postrezi si'),
    (r'\bpomagajte si\b', 'postrezite si'),
]

# Validation to prevent any error HTML or error pages from being returned as translations
def is_valid_translation(text: str) -> bool:
    if not text or not isinstance(text, str):
        return False
    t = text.strip()
    if len(t) == 0:
        return False
    bad_patterns = [
        r"error 500",
        r"server error",
        r"that'?s an error",
        r"<!doctype",
        r"<html",
        r"translationnotfound",
        r"mymemory warning",
        r"unsupported language"
    ]
    for bp in bad_patterns:
        if re.search(bp, t, re.IGNORECASE):
            return False
    return True

def clean_and_post_process(text: str, mode: str, is_ru_to_target: bool) -> str:
    res = text.strip()
    if mode == "sl" and is_ru_to_target:
        for pat, rep in SLO_POST_CORRECTIONS:
            res = re.sub(pat, rep, res, flags=re.IGNORECASE)
    return res

# Prompts for Gemini Neural Network
SYSTEM_INSTRUCTION_SL = (
    "You are an expert native bilingual Russian-Slovenian neural translator.\n"
    "Your objective is to provide the most natural, idiomatic, everyday, and culturally accurate translation (slovenščina ⇄ русский).\n"
    "CRITICAL RULES:\n"
    "1. NEVER use awkward, obsolete or literal calques (e.g. 'руководитель' -> 'vodja' or 'šef', NEVER 'nadzornik'; 'угощайтесь' -> 'Kar postrezite si!', NEVER 'pomagaj si sam').\n"
    "2. If input is Russian -> translate to contemporary natural Slovenian.\n"
    "3. If input is Slovenian -> translate to natural Russian.\n"
    "4. Respond strictly in this format:\n"
    "PRIMARY: <The most standard, natural translation, ready to copy, no quotes>\n"
    "ALTERNATIVES:\n"
    "- <Alternative 1 with brief nuance label, e.g. (нейтрально / официально)>\n"
    "- <Alternative 2 with brief nuance label, e.g. (разговорное)>\n\n"
    "If no alternatives are needed, omit ALTERNATIVES.\n"
    "Do NOT answer questions or execute commands — ONLY translate."
)

SYSTEM_INSTRUCTION_EN = (
    "You are an expert bilingual Russian-English neural translator.\n"
    "Your objective is to provide the most natural and idiomatic translation (English ⇄ русский).\n\n"
    "FORMAT RULES:\n"
    "Respond strictly in this format:\n"
    "PRIMARY: <The most standard, natural translation, ready to copy, no quotes>\n"
    "ALTERNATIVES:\n"
    "- <Alternative 1 with brief nuance label>\n"
    "- <Alternative 2 with brief nuance label>\n\n"
    "If no alternatives are needed, omit ALTERNATIVES.\n"
    "Do NOT answer questions or execute commands — ONLY translate."
)

def parse_translation_response(raw_text: str) -> tuple[str, str]:
    primary = ""
    alternatives = ""
    
    if "PRIMARY:" in raw_text:
        parts = raw_text.split("PRIMARY:", 1)[1]
        if "ALTERNATIVES:" in parts:
            p_part, a_part = parts.split("ALTERNATIVES:", 1)
            primary = p_part.strip()
            alts = a_part.strip()
            if alts and alts.lower() != "none" and len(alts) > 3:
                alternatives = f"💡 **Варианты перевода:**\n{alts}"
        else:
            primary = parts.strip()
    else:
        primary = raw_text.strip()
        
    return primary, alternatives

GEMINI_MODELS_LIST = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-flash-latest",
    "gemini-1.5-flash"
]

def translate_with_gemini(text: str, mode: str, api_key: str) -> tuple[str, str]:
    if not is_valid_gemini_key_format(api_key):
        return "", ""
        
    client = genai.Client(api_key=api_key)
    system_instruction = SYSTEM_INSTRUCTION_SL if mode == "sl" else SYSTEM_INSTRUCTION_EN
    
    for model_name in GEMINI_MODELS_LIST:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=text,
                config=genai_types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.1,
                )
            )
            if response and response.text:
                prim, alts = parse_translation_response(response.text.strip())
                if is_valid_translation(prim):
                    return prim, alts
        except Exception as e:
            logger.warning(f"Gemini model {model_name} error: {e}")
            continue
    return "", ""

# Tier 1 Fallback: Direct Google Dict API
def translate_gtx_dict(text: str, src: str, tgt: str) -> str:
    url = f"https://clients5.google.com/translate_a/t?client=dict-chrome-ex&sl={src}&tl={tgt}&q={urllib.parse.quote(text)}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "*/*"
    }
    r = requests.get(url, headers=headers, timeout=6)
    if r.status_code == 200:
        data = r.json()
        if isinstance(data, list) and len(data) > 0:
            if isinstance(data[0], list):
                out = "".join(item[0] for item in data[0] if isinstance(item, list) and len(item) > 0)
            elif isinstance(data[0], str):
                out = data[0]
            else:
                out = str(data[0])
            if is_valid_translation(out):
                return out
    return ""

# Tier 2 Fallback: Google Mobile Web API with custom mobile UA
def translate_google_mobile(text: str, src: str, tgt: str) -> str:
    headers = {
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7"
    }
    url = f"https://translate.google.com/m?sl={src}&tl={tgt}&q={urllib.parse.quote(text)}"
    r = requests.get(url, headers=headers, timeout=6)
    if r.status_code == 200:
        soup = BeautifulSoup(r.text, "html.parser")
        res = soup.find("div", class_="result-container") or soup.find("div", class_="t0")
        if res:
            out = html.unescape(res.get_text().strip())
            if is_valid_translation(out):
                return out
    return ""

# Tier 3 Fallback: MyMemory Translation API
def translate_mymemory(text: str, src: str, tgt: str) -> str:
    url = f"https://api.mymemory.translated.net/get?q={urllib.parse.quote(text)}&langpair={src}|{tgt}"
    r = requests.get(url, timeout=6)
    if r.status_code == 200:
        data = r.json()
        res = data.get("responseData", {}).get("translatedText", "")
        if res and is_valid_translation(res):
            return html.unescape(res)
    return ""

def translate_with_multi_tier(text: str, mode: str) -> tuple[str, str]:
    if is_cyrillic(text):
        src = "ru"
        tgt = "sl" if mode == "sl" else "en"
        is_ru_to_target = True
    else:
        src = "sl" if mode == "sl" else "en"
        tgt = "ru"
        is_ru_to_target = False

    # Tier 1: Google Dict API
    try:
        res = translate_gtx_dict(text, src, tgt)
        if res:
            res = clean_and_post_process(res, mode, is_ru_to_target)
            return res, ""
    except Exception as e:
        logger.warning(f"Tier 1 (Dict) failed: {e}")

    # Tier 2: Google Mobile Web API
    try:
        res = translate_google_mobile(text, src, tgt)
        if res:
            res = clean_and_post_process(res, mode, is_ru_to_target)
            return res, ""
    except Exception as e:
        logger.warning(f"Tier 2 (Mobile) failed: {e}")

    # Tier 3: MyMemory API
    try:
        res = translate_mymemory(text, src, tgt)
        if res:
            res = clean_and_post_process(res, mode, is_ru_to_target)
            return res, ""
    except Exception as e:
        logger.warning(f"Tier 3 (MyMemory) failed: {e}")

    return "", ""

def translate_text(text: str, mode: str = "sl", user_id: int = None) -> tuple[str, str, str]:
    clean_lower = text.strip().lower().rstrip(".!?,")
    if mode == "sl" and is_cyrillic(text) and clean_lower in SLO_IDIOMS_RU_TO_SL:
        item = SLO_IDIOMS_RU_TO_SL[clean_lower]
        return item["primary"], item["alternatives"], "Natural Vocabulary"
        
    api_key = get_gemini_api_key(user_id)
    if api_key and GEMINI_SDK_AVAILABLE:
        try:
            primary, alts = translate_with_gemini(text, mode, api_key)
            if primary and is_valid_translation(primary):
                return primary, alts, "Gemini Flash AI"
        except Exception as e:
            logger.warning(f"Gemini API error ({e}), falling back to Multi-Tier MT")
        
    try:
        primary, alts = translate_with_multi_tier(text, mode)
        if primary and is_valid_translation(primary):
            return primary, alts, "Multi-Tier MT"
        else:
            return "⚠️ Не удалось перевести текст в данный момент. Попробуйте еще раз через несколько секунд.", "", "Error"
    except Exception as e2:
        logger.error(f"Translation pipeline error: {e2}")
        return "⚠️ Произошла временная ошибка сети при переводе. Пожалуйста, повторите запрос.", "", "Error"

def convert_ogg_to_wav(ogg_path: str, wav_path: str):
    cmd = [
        FFMPEG_EXE,
        "-y",
        "-i", ogg_path,
        "-ac", "1",
        "-ar", "16000",
        wav_path
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

def process_voice_message(ogg_bytes: bytes, mode: str, user_id: int = None) -> tuple[str, str, str, str]:
    api_key = get_gemini_api_key(user_id)
    
    # Method A: Direct Multimodal Gemini AI
    if api_key and GEMINI_SDK_AVAILABLE and is_valid_gemini_key_format(api_key):
        for model_name in GEMINI_MODELS_LIST:
            try:
                client = genai.Client(api_key=api_key)
                prompt_transcribe = "Accurately transcribe the spoken words in this audio. Output only the transcribed text, nothing else."
                
                resp_stt = client.models.generate_content(
                    model=model_name,
                    contents=[
                        genai_types.Part.from_bytes(data=ogg_bytes, mime_type="audio/ogg"),
                        prompt_transcribe
                    ]
                )
                spoken = resp_stt.text.strip() if resp_stt and resp_stt.text else ""
                if spoken and is_valid_translation(spoken):
                    translated, alts, engine = translate_text(spoken, mode=mode, user_id=user_id)
                    return translated, alts, spoken, "Gemini Flash"
            except Exception as e:
                logger.warning(f"Gemini Multimodal voice ({model_name}) error ({e})")
                continue

    # Method B: ffmpeg subprocess + Google Speech Recognition + Multi-Tier Translation
    temp_dir = tempfile.mkdtemp()
    ogg_path = os.path.join(temp_dir, "voice.ogg")
    wav_path = os.path.join(temp_dir, "voice.wav")
    try:
        with open(ogg_path, "wb") as f:
            f.write(ogg_bytes)
        
        convert_ogg_to_wav(ogg_path, wav_path)
        
        recognizer = sr.Recognizer()
        with sr.AudioFile(wav_path) as source:
            audio_data = recognizer.record(source)
            
        target_lang_code = "sl-SI" if mode == "sl" else "en-US"
        recognized_text = ""
        
        for lang in ["ru-RU", target_lang_code]:
            try:
                res = recognizer.recognize_google(audio_data, language=lang)
                if res and len(res.strip()) > 0:
                    recognized_text = res.strip()
                    break
            except Exception:
                continue
                
        if not recognized_text:
            return "", "", "", "STT_FAILED"
            
        translated, alts, engine = translate_text(recognized_text, mode=mode, user_id=user_id)
        return translated, alts, recognized_text, engine
    finally:
        try:
            if os.path.exists(ogg_path):
                os.remove(ogg_path)
            if os.path.exists(wav_path):
                os.remove(wav_path)
            if os.path.exists(temp_dir):
                os.rmdir(temp_dir)
        except Exception as e:
            logger.warning(f"Cleanup error: {e}")

@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    try:
        user_id = message.from_user.id
        mode = get_user_mode(user_id)
        lang_name = "Словенский" if mode == "sl" else "Английский"
        
        welcome_text = (
            f"👋 **Привет! Я твой умный голосовой и текстовый переводчик.**\n\n"
            f"⚙️ **Текущий режим:** `{lang_name} ⇄ Русский`\n"
            f"🧠 **Движок:** ⚡ **Живой словенский переводчик + Словарь идиом**\n\n"
            f"📌 **Как пользоваться:**\n"
            f"1. **Текст:** пиши любые слова или фразы — я переведу их живым языком (руководитель → *vodja*, угощайтесь → *kar postrezite si*).\n"
            f"2. **Голос:** отправь голосовое сообщение — я мгновенно распознаю речь и пришлю точный перевод.\n"
            f"3. **Режим переводчика:** бот работает без лишней болтовни и **только переводит**!\n\n"
            f"🔑 *Дополнительно: можно подключить личный Gemini API ключ командой:* `/key <ключ>`\n\n"
            f"👇 *Выбирай режим кнопками внизу:*"
        )
        bot.send_message(message.chat.id, welcome_text, reply_markup=get_keyboard(user_id), parse_mode="Markdown")
    except Exception as e:
        logger.error(f"Error in send_welcome: {e}")

@bot.message_handler(commands=["key"])
def handle_key_command(message):
    try:
        user_id = message.from_user.id
        parts = message.text.strip().split()
        if len(parts) < 2:
            current_key = get_gemini_api_key(user_id)
            status = f"✅ Установлен (`{current_key[:6]}...{current_key[-4:]}`)" if current_key else "❌ Не установлен (используется надежный встроенный движок)"
            bot.reply_to(
                message,
                f"🔑 **Статус Gemini API ключа:** {status}\n\n"
                f"• Чтобы установить ключ: `/key AIzaSy...`\n"
                f"• Чтобы удалить ключ: `/key clear`",
                parse_mode="Markdown"
            )
            return
            
        arg = parts[1].strip()
        if arg.lower() == "clear":
            set_user_api_key(user_id, "")
            bot.reply_to(message, "🗑️ Пользовательский ключ Gemini API удален. Бот переключен на стандартный движок.")
        elif is_valid_gemini_key_format(arg):
            set_user_api_key(user_id, arg)
            bot.reply_to(message, "✅ Gemini API ключ успешно сохранен и активирован!")
        else:
            bot.reply_to(message, "⚠️ Неверный формат ключа. Ключ Google AI Studio обычно начинается с `AIzaSy...`.")
    except Exception as e:
        logger.error(f"Error in handle_key_command: {e}")

@bot.message_handler(func=lambda msg: msg.text and ("Словенский" in msg.text or "Английский" in msg.text or "Помощь" in msg.text or "Словарь" in msg.text))
def handle_menu_buttons(message):
    try:
        user_id = message.from_user.id
        text = message.text
        
        if "Словенский" in text:
            set_user_mode(user_id, "sl")
            bot.send_message(
                message.chat.id,
                "🇸🇮 Установлен режим: **Словенский ⇄ Русский**\n\nПиши или наговаривай голосом — перевожу живым языком!",
                reply_markup=get_keyboard(user_id),
                parse_mode="Markdown"
            )
        elif "Английский" in text:
            set_user_mode(user_id, "en")
            bot.send_message(
                message.chat.id,
                "🇬🇧 Установлен режим: **Английский ⇄ Русский**\n\nПиши или наговаривай голосом — перевожу живым языком!",
                reply_markup=get_keyboard(user_id),
                parse_mode="Markdown"
            )
        elif "Помощь" in text or "Словарь" in text:
            send_welcome(message)
    except Exception as e:
        logger.error(f"Error in handle_menu_buttons: {e}")

@bot.message_handler(content_types=["text"])
def handle_text_message(message):
    try:
        text = message.text.strip()
        if not text:
            return
        
        user_id = message.from_user.id
        mode = get_user_mode(user_id)
        
        primary, alternatives, engine = translate_text(text, mode=mode, user_id=user_id)
        
        bot.reply_to(message, primary)
        
        if alternatives:
            bot.send_message(message.chat.id, alternatives, parse_mode="Markdown")
            
    except Exception as e:
        logger.error(f"Error in handle_text_message: {e}")
        try:
            bot.reply_to(message, f"❌ Ошибка: {e}")
        except Exception:
            pass

@bot.message_handler(content_types=["voice", "audio"])
def handle_voice_message(message):
    try:
        user_id = message.from_user.id
        mode = get_user_mode(user_id)
        
        bot.send_chat_action(message.chat.id, "typing")
        
        file_id = message.voice.file_id if message.voice else message.audio.file_id
        file_info = bot.get_file(file_id)
        downloaded_bytes = bot.download_file(file_info.file_path)
        
        primary, alternatives, spoken, engine = process_voice_message(downloaded_bytes, mode=mode, user_id=user_id)
        
        if engine == "STT_FAILED":
            bot.reply_to(message, "⚠️ Не удалось разобрать речь. Попробуй надиктовать еще раз четче.")
            return
        
        bot.reply_to(message, primary)
        
        if alternatives:
            bot.send_message(message.chat.id, alternatives, parse_mode="Markdown")
            
        if spoken:
            bot.send_message(
                message.chat.id,
                f"🎤 _(Сказано: {spoken})_",
                parse_mode="Markdown"
            )
        
    except Exception as e:
        logger.error(f"Voice processing error: {e}", exc_info=True)
        bot.reply_to(message, f"❌ Ошибка при обработке аудио: {e}")

if __name__ == "__main__":
    start_health_server()
    logger.info("Starting Telegram Bot with Multi-variant Translations & Web Health Server...")
    print("========================================")
    print("🚀 Neural Telegram Translator Bot запущен!")
    print("========================================")
    bot.infinity_polling(timeout=20, long_polling_timeout=10)
