# AI Buddy - robot.py
# Voice-controlled robot using BLE Bluetooth
# Run: python robot.py

import asyncio
import datetime
import os
import random
import re
import sqlite3
import threading
import time
import logging
import requests
import speech_recognition as sr
import anthropic
from bleak import BleakClient
from dotenv import load_dotenv

load_dotenv()

try:
    import openmeteo_requests
    import pandas as pd
    import requests_cache
    from retry_requests import retry
    OPENMETEO_AVAILABLE = True
except ImportError:
    OPENMETEO_AVAILABLE = False

try:
    import wikipedia
    WIKI_AVAILABLE = True
except ImportError:
    WIKI_AVAILABLE = False

try:
    import tkinter as tk
    from tkinter import font as tkfont
    GUI_AVAILABLE = True
except ImportError:
    GUI_AVAILABLE = False

try:
    import pyttsx3
    TTS_AVAILABLE = True
except ImportError:
    TTS_AVAILABLE = False

logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
log = logging.getLogger("ai_buddy")

# --- Config ---
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
ROBOT_ADDRESS     = os.getenv("ROBOT_ADDRESS", "")
CHAR_UUID         = "0000ffe1-0000-1000-8000-00805f9b34fb"
WAKE_WORD         = "hey buddy"
OWNER_NAME        = "Sam"
LATITUDE          = 32.5232
LONGITUDE         = -92.6379


# --- Robot (BLE) ---
class Robot:
    def __init__(self):
        self._loop = asyncio.new_event_loop()
        self._client = None
        self._lock = threading.Lock()
        self._connected = False
        self._following = False
        threading.Thread(target=self._run_loop, daemon=True).start()

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._connect())
        self._loop.run_forever()

    async def _connect(self):
        try:
            self._client = BleakClient(ROBOT_ADDRESS)
            await self._client.connect()
            self._connected = True
            log.info("Robot connected via BLE")
            asyncio.ensure_future(self._keepalive())
        except Exception as e:
            log.warning(f"BLE failed: {e} - running in fake mode")

    async def _reconnect(self):
        self._connected = False
        for attempt in range(5):
            try:
                log.info(f"Reconnecting BLE attempt {attempt + 1}")
                self._client = BleakClient(ROBOT_ADDRESS)
                await self._client.connect()
                self._connected = True
                log.info("BLE reconnected!")
                return
            except Exception as e:
                log.warning(f"Reconnect failed: {e}")
                await asyncio.sleep(2)
        log.warning("Could not reconnect after 5 attempts")

    async def _keepalive(self):
        while self._connected:
            try:
                await asyncio.sleep(3)
                if self._client and self._client.is_connected:
                    await self._client.read_gatt_char(CHAR_UUID)
                else:
                    log.warning("BLE dropped - reconnecting")
                    await self._reconnect()
                    return
            except Exception:
                log.warning("Keepalive failed - reconnecting")
                await self._reconnect()
                return

    def send(self, cmd: str):
        cmd_names = {
            "F": "moving forward",
            "B": "moving backward",
            "L": "turning left",
            "R": "turning right",
            "S": "stopping",
            "H": "honking",
            "1": "lights on",
            "0": "lights off",
            "X": "follow mode on",
            "Q": "follow mode off",
            "D": "checking distance",
        }
        if not self._connected or not self._client:
            name = cmd_names.get(cmd, cmd)
            log.info(f"[FAKE ROBOT] {name}")
            return
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._client.write_gatt_char(CHAR_UUID, cmd.encode(), response=False),
                self._loop
            )
            future.result(timeout=2)
        except Exception as e:
            log.warning(f"BLE send error: {e} - reconnecting")
            asyncio.run_coroutine_threadsafe(self._reconnect(), self._loop)

    def display_text(self, text: str):
        clean = re.sub(r'[^A-Za-z0-9 !?.]', '', text)[:50].upper()
        if not self._connected or not self._client:
            log.info(f"[FAKE LED] {clean}")
            return
        msg = f"T{clean}\n"
        try:
            encoded = msg.encode()
            for i in range(0, len(encoded), 20):
                chunk = encoded[i:i+20]
                future = asyncio.run_coroutine_threadsafe(
                    self._client.write_gatt_char(CHAR_UUID, chunk, response=False),
                    self._loop
                )
                future.result(timeout=3)
                time.sleep(0.05)
        except Exception as e:
            log.warning(f"LED text error: {e}")
            asyncio.run_coroutine_threadsafe(self._reconnect(), self._loop)

    def move(self, direction: str, duration: float = 1.5):
        mapping = {"forward": "F", "backward": "B", "left": "L", "right": "R"}
        code = mapping.get(direction)
        if not code:
            return
        if not self._connected or not self._client:
            log.info(f"[FAKE ROBOT] moving {direction} for {duration}s")
            time.sleep(duration)
            log.info(f"[FAKE ROBOT] stopping")
            return
        self.send(code)
        time.sleep(duration)
        self.send("S")

    def stop(self):
        self._following = False
        if not self._connected or not self._client:
            log.info("[FAKE ROBOT] stopping")
            return
        self.send("Q")
        self.send("S")

    def honk(self):
        self.send("H")

    def light_on(self):
        self.send("1")

    def light_off(self):
        self.send("0")

    def start_follow(self):
        self._following = True
        if not self._connected or not self._client:
            log.info("[FAKE ROBOT] follow mode on - would follow person")
            return
        self.send("X")

    def stop_follow(self):
        self._following = False
        if not self._connected or not self._client:
            log.info("[FAKE ROBOT] follow mode off")
            return
        self.send("Q")

    def distance_cm(self):
        return None


# --- Text to Speech ---
class TTSEngine:
    def __init__(self):
        self._lock = threading.Lock()

    def speak(self, text: str):
        log.info(f"AI Buddy: {text}")
        print(f"\n🤖 AI Buddy: {text}\n")
        if not TTS_AVAILABLE:
            return
        with self._lock:
            try:
                engine = pyttsx3.init()
                engine.setProperty("rate", 165)
                engine.setProperty("volume", 1.0)
                engine.say(text)
                engine.runAndWait()
                engine.stop()
            except Exception as e:
                log.warning(f"TTS error: {e}")


# --- Speech Recognition ---
class STTEngine:
    def __init__(self):
        self.recognizer = sr.Recognizer()
        self.recognizer.energy_threshold = 300
        self.recognizer.dynamic_energy_threshold = True

    def listen(self, timeout=8) -> str:
        try:
            with sr.Microphone() as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.3)
                log.info("Listening...")
                audio = self.recognizer.listen(source, timeout=timeout, phrase_time_limit=8)
                text = self.recognizer.recognize_google(audio).lower()
                log.info(f"Heard: {text}")
                return text
        except sr.WaitTimeoutError:
            return ""
        except sr.UnknownValueError:
            return ""
        except Exception as e:
            log.warning(f"STT error: {e}")
            return ""


# --- Claude AI ---
def ask_claude(question: str) -> str:
    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        msg = client.messages.create(
            model="claude-sonnet-4-6",
            max_tokens=120,
            system=(
                "You are AI Buddy, a friendly robot assistant. "
                "Keep answers to 1-2 short sentences. "
                "No markdown, no bullet points, no asterisks."
            ),
            messages=[{"role": "user", "content": question}]
        )
        return msg.content[0].text.strip()
    except Exception as e:
        log.warning(f"Claude error: {e}")
        return "I'm having trouble thinking right now. Try again!"


# --- Weather ---
def get_weather() -> str:
    if not OPENMETEO_AVAILABLE:
        return "I can't get the weather right now."
    try:
        cache_session = requests_cache.CachedSession('.cache', expire_after=3600)
        retry_session = retry(cache_session, retries=5, backoff_factor=0.2)
        openmeteo = openmeteo_requests.Client(session=retry_session)
        url = "https://api.open-meteo.com/v1/forecast"
        params = {
            "latitude": LATITUDE,
            "longitude": LONGITUDE,
            "current": ["temperature_2m", "precipitation", "is_day"],
            "daily": ["precipitation_probability_max"],
            "timezone": "auto",
            "temperature_unit": "fahrenheit",
            "wind_speed_unit": "mph",
            "precipitation_unit": "inch",
        }
        responses = openmeteo.weather_api(url, params=params)
        response = responses[0]
        current = response.Current()
        temp = round(current.Variables(0).Value())
        precip = round(current.Variables(1).Value(), 2)
        is_day = current.Variables(2).Value()
        daily = response.Daily()
        rain_chance = round(daily.Variables(0).ValuesAsNumpy()[0])
        time_of_day = "daytime" if is_day else "nighttime"
        if precip > 0:
            return f"It's {temp} degrees in Ruston with active precipitation. Rain chance is {rain_chance} percent."
        return f"It's {temp} degrees in Ruston. Rain chance is {rain_chance} percent. Currently {time_of_day}."
    except Exception as e:
        log.warning(f"Weather error: {e}")
        return "I can't get the weather right now."


# --- Database ---
class Store:
    DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "buddy.db")

    def __init__(self):
        self._con = sqlite3.connect(self.DB_PATH, check_same_thread=False)
        self._lock = threading.Lock()
        with self._con:
            self._con.executescript("""
                CREATE TABLE IF NOT EXISTS shopping (item TEXT UNIQUE);
                CREATE TABLE IF NOT EXISTS todo (item TEXT, done INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, note TEXT, ts TEXT);
                CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, msg TEXT, fire_ts REAL, done INTEGER DEFAULT 0);
            """)

    def add_shopping(self, item):
        with self._lock, self._con:
            self._con.execute("INSERT OR IGNORE INTO shopping VALUES (?)", (item,))

    def get_shopping(self):
        with self._lock:
            return [r[0] for r in self._con.execute("SELECT item FROM shopping ORDER BY item")]

    def clear_shopping(self):
        with self._lock, self._con:
            self._con.execute("DELETE FROM shopping")

    def add_todo(self, item):
        with self._lock, self._con:
            self._con.execute("INSERT INTO todo(item) VALUES (?)", (item,))

    def get_todo(self):
        with self._lock:
            return [r[0] for r in self._con.execute("SELECT item FROM todo WHERE done=0")]

    def add_note(self, note):
        ts = datetime.datetime.now().isoformat()
        with self._lock, self._con:
            self._con.execute("INSERT INTO notes(note,ts) VALUES (?,?)", (note, ts))

    def get_notes(self):
        with self._lock:
            return [r[0] for r in self._con.execute("SELECT note FROM notes ORDER BY id DESC LIMIT 5")]

    def add_reminder(self, msg, fire_ts):
        with self._lock, self._con:
            self._con.execute("INSERT INTO reminders(msg,fire_ts) VALUES (?,?)", (msg, fire_ts))

    def due_reminders(self):
        now = time.time()
        with self._lock:
            rows = self._con.execute(
                "SELECT id, msg FROM reminders WHERE fire_ts<=? AND done=0", (now,)
            ).fetchall()
        if rows:
            ids = [r[0] for r in rows]
            with self._lock, self._con:
                self._con.execute(
                    f"UPDATE reminders SET done=1 WHERE id IN ({','.join('?'*len(ids))})", ids
                )
        return rows


# --- Timers ---
class TimerManager:
    def __init__(self, speak_fn):
        self._speak = speak_fn
        self._timers = {}

    def start(self, seconds, label="timer"):
        def _ring():
            self._speak(f"Your {label} is done!")
            self._timers.pop(label, None)
        if label in self._timers:
            self._timers[label].cancel()
        t = threading.Timer(seconds, _ring)
        t.daemon = True
        t.start()
        self._timers[label] = t

    def cancel(self, label="timer"):
        t = self._timers.pop(label, None)
        if t:
            t.cancel()
            return True
        return False


# --- Jokes ---
JOKES = [
    "Why do programmers prefer dark mode? Because light attracts bugs!",
    "Why don't scientists trust atoms? Because they make up everything!",
    "I told my robot a joke about recursion. He laughed, and laughed, and laughed.",
    "What do you call a fish without eyes? A fsh!",
    "Why did the math book look so sad? It had too many problems!",
    "Why did the Arduino blush? It saw the Raspberry Pi's processor.",
    "What do you call cheese that isn't yours? Nacho cheese!",
    "Why can't a bicycle stand on its own? Because it's two-tired!",
]


# --- Duration parser ---
def parse_duration_seconds(text):
    text = text.lower()
    seconds = 0
    m = re.search(r"(\d+)\s*hour", text)
    if m: seconds += int(m.group(1)) * 3600
    m = re.search(r"(\d+)\s*min", text)
    if m: seconds += int(m.group(1)) * 60
    m = re.search(r"(\d+)\s*sec", text)
    if m: seconds += int(m.group(1))
    return seconds


# --- Command Handler ---
class CommandHandler:
    def __init__(self, robot: Robot, tts: TTSEngine, events_queue=None):
        self.robot     = robot
        self.tts       = tts
        self.events    = events_queue
        self.store     = Store()
        self.timers    = TimerManager(speak_fn=self._speak)
        self._joke_idx = 0
        threading.Thread(target=self._reminder_loop, daemon=True).start()
        self._routes   = self._build_routes()

    def _speak(self, text):
        if self.events:
            self.events.put({"kind": "reply", "text": text})
        threading.Thread(target=self.robot.display_text, args=(text,), daemon=True).start()
        self.tts.speak(text)

    def _build_routes(self):
        R = re.compile
        F = re.IGNORECASE
        return [
            (R(r"who are you|what('s| is) your name|what are you", F), self._cmd_identity),
            (R(r"what can you do|help|commands",                    F), self._cmd_help),
            (R(r"^(hi|hey|hello|howdy)\b",                         F), self._cmd_greet),
            (R(r"(bye|goodbye|see you|later)\b",                   F), self._cmd_goodbye),
            (R(r"what (time|day|date) is it|what'?s the (time|date)", F), self._cmd_datetime),
            (R(r"set (a )?timer for (.+)",                         F), self._cmd_set_timer),
            (R(r"(cancel|stop) (the )?timer",                      F), self._cmd_cancel_timer),
            (R(r"remind me to (.+?) in (.+)",                      F), self._cmd_set_reminder),
            (R(r"(weather|temperature|forecast|how hot|how cold|is it raining|will it rain)", F), self._cmd_weather),
            (R(r"(tell me a joke|joke|make me laugh)",             F), self._cmd_joke),
            (R(r"add (.+?) to (my )?(shopping|grocery) list",      F), self._cmd_shopping_add),
            (R(r"(what'?s on|read|show) (my )?(shopping|grocery) list", F), self._cmd_shopping_read),
            (R(r"clear (my )?(shopping|grocery) list",             F), self._cmd_shopping_clear),
            (R(r"add (.+?) to (my )?(to.?do|task) list",           F), self._cmd_todo_add),
            (R(r"(what'?s on|read|show) (my )?(to.?do|task) list", F), self._cmd_todo_read),
            (R(r"(take a note|note|write down|remember) (.+)",     F), self._cmd_note_add),
            (R(r"(read|what are|show) (my )?notes",                F), self._cmd_note_read),
            (R(r"follow me|start following",                       F), self._cmd_follow),
            (R(r"stop following|stop follow",                      F), self._cmd_stop_follow),
            (R(r"(move|go|drive) forward",                         F), self._cmd_forward),
            (R(r"(move|go|drive) (backward|back|reverse)",         F), self._cmd_backward),
            (R(r"turn left",                                       F), self._cmd_left),
            (R(r"turn right",                                      F), self._cmd_right),
            (R(r"(stop|halt|freeze)\b(?!.*music|.*follow)",        F), self._cmd_stop),
            (R(r"(honk|beep)",                                     F), self._cmd_honk),
            (R(r"lights? on",                                      F), self._cmd_lights_on),
            (R(r"lights? off",                                     F), self._cmd_lights_off),
            (R(r"dance|show off",                                  F), self._cmd_dance),
            (R(r"how are you|you okay|you good",                   F), self._cmd_status),
            (R(r"(what is|who is|tell me about) (.+)",             F), self._cmd_wiki),
            (R(r".+",                                              F), self._cmd_general_qa),
        ]

    def handle(self, text: str):
        text = text.strip().lower()
        if not text:
            return
        if self.events:
            self.events.put({"kind": "heard", "text": text})
        for pattern, handler in self._routes:
            m = pattern.search(text)
            if m:
                try:
                    response = handler(text, m)
                    if response:
                        self._speak(response)
                    return
                except Exception as e:
                    log.exception(f"Handler error: {e}")
                    self._speak("I ran into a problem. Try again!")
                    return
        self._speak("I'm not sure how to help with that.")

    def _reminder_loop(self):
        while True:
            try:
                for _, msg in self.store.due_reminders():
                    self._speak(f"Reminder: {msg}")
            except Exception:
                pass
            time.sleep(15)

    def _cmd_identity(self, t, m):
        return "I'm AI Buddy! I can move, follow you, avoid obstacles, answer questions, set timers, and more."

    def _cmd_help(self, t, m):
        return ("I can move, follow you while avoiding obstacles, set timers, "
                "check the weather, tell jokes, manage lists, take notes, and answer questions.")

    def _cmd_greet(self, t, m):
        hour = datetime.datetime.now().hour
        part = "morning" if hour < 12 else "afternoon" if hour < 18 else "evening"
        return f"Hey {OWNER_NAME}! Good {part}. What do you need?"

    def _cmd_goodbye(self, t, m):
        return f"Goodbye {OWNER_NAME}!"

    def _cmd_datetime(self, t, m):
        now = datetime.datetime.now()
        if "time" in t:
            return f"It's {now.strftime('%I:%M %p')}."
        return f"Today is {now.strftime('%A, %B %d, %Y')}."

    def _cmd_set_timer(self, t, m):
        duration_str = m.group(2)
        seconds = parse_duration_seconds(duration_str)
        if seconds <= 0:
            return "I couldn't understand that. Try 'set a timer for 5 minutes'."
        self.timers.start(seconds, "timer")
        mins, secs = divmod(seconds, 60)
        if mins and secs:
            return f"Timer set for {mins} minute{'s' if mins > 1 else ''} and {secs} seconds!"
        elif mins:
            return f"Timer set for {mins} minute{'s' if mins > 1 else ''}!"
        return f"Timer set for {secs} seconds!"

    def _cmd_cancel_timer(self, t, m):
        return "Timer cancelled." if self.timers.cancel() else "No active timer."

    def _cmd_set_reminder(self, t, m):
        task = m.group(1).strip()
        duration_str = m.group(2).strip()
        seconds = parse_duration_seconds(duration_str)
        if seconds <= 0:
            return "I didn't understand the time."
        self.store.add_reminder(task, time.time() + seconds)
        return f"Got it. I'll remind you to {task} in {duration_str}."

    def _cmd_weather(self, t, m):
        return get_weather()

    def _cmd_joke(self, t, m):
        joke = JOKES[self._joke_idx % len(JOKES)]
        self._joke_idx += 1
        return joke

    def _cmd_shopping_add(self, t, m):
        item = m.group(1).strip()
        self.store.add_shopping(item)
        return f"Added {item} to your shopping list."

    def _cmd_shopping_read(self, t, m):
        items = self.store.get_shopping()
        if not items:
            return "Your shopping list is empty."
        return f"Shopping list: {', '.join(items)}."

    def _cmd_shopping_clear(self, t, m):
        self.store.clear_shopping()
        return "Shopping list cleared."

    def _cmd_todo_add(self, t, m):
        item = m.group(1).strip()
        self.store.add_todo(item)
        return f"Added '{item}' to your to-do list."

    def _cmd_todo_read(self, t, m):
        items = self.store.get_todo()
        if not items:
            return "Your to-do list is empty!"
        return f"You have {len(items)} task{'s' if len(items) > 1 else ''}: {', '.join(items)}."

    def _cmd_note_add(self, t, m):
        note = m.group(2).strip()
        self.store.add_note(note)
        return "Note saved."

    def _cmd_note_read(self, t, m):
        notes = self.store.get_notes()
        if not notes:
            return "No notes saved."
        return f"Your notes: {'. '.join(notes[:3])}."

    def _cmd_follow(self, t, m):
        self.robot.start_follow()
        return "Follow mode on! I'll follow you and avoid obstacles."

    def _cmd_stop_follow(self, t, m):
        self.robot.stop_follow()
        return "Stopped following."

    def _cmd_forward(self, t, m):
        threading.Thread(target=self.robot.move, args=("forward", 1.5), daemon=True).start()
        return "Moving forward!"

    def _cmd_backward(self, t, m):
        threading.Thread(target=self.robot.move, args=("backward", 1.5), daemon=True).start()
        return "Moving backward!"

    def _cmd_left(self, t, m):
        threading.Thread(target=self.robot.move, args=("left", 0.6), daemon=True).start()
        return "Turning left!"

    def _cmd_right(self, t, m):
        threading.Thread(target=self.robot.move, args=("right", 0.6), daemon=True).start()
        return "Turning right!"

    def _cmd_stop(self, t, m):
        self.robot.stop()
        return "Stopping!"

    def _cmd_honk(self, t, m):
        self.robot.honk()
        return "Beep beep!"

    def _cmd_lights_on(self, t, m):
        self.robot.light_on()
        return "Lights on!"

    def _cmd_lights_off(self, t, m):
        self.robot.light_off()
        return "Lights off!"

    def _cmd_dance(self, t, m):
        def _dance():
            self._speak("Watch this!")
            for direction in ("left", "right", "left", "right"):
                self.robot.move(direction, 0.4)
            self.robot.move("forward", 0.5)
            self.robot.move("backward", 0.5)
            self.robot.stop()
        threading.Thread(target=_dance, daemon=True).start()
        return None

    def _cmd_status(self, t, m):
        return random.choice([
            "Doing great and ready to help!",
            "All systems go!",
            "Running perfectly!",
        ])

    def _cmd_wiki(self, t, m):
        query = m.group(2).strip() if m.lastindex and m.lastindex >= 2 else t
        if WIKI_AVAILABLE:
            try:
                wikipedia.set_lang("en")
                summary = wikipedia.summary(query, sentences=2, auto_suggest=True)
                sentences = summary.split(". ")
                return ". ".join(sentences[:2]).strip() + "."
            except Exception:
                pass
        return ask_claude(t)

    def _cmd_general_qa(self, t, m):
        return ask_claude(t)


# --- GUI ---
BG     = "#0f1115"
PANEL  = "#1a1d24"
ACCENT = "#00d4aa"
WARN   = "#ff4d4f"
TEXT   = "#e6e6e6"
MUTED  = "#6e7681"

STATE_COLORS = {
    "IDLE":      MUTED,
    "LISTENING": ACCENT,
    "THINKING":  "#ffb020",
    "SPEAKING":  "#4d9fff",
    "FOLLOWING": "#a855f7",
}

KEY_CMD_MAP = {
    "w": "F", "W": "F",
    "s": "B", "S": "B",
    "a": "L", "A": "L",
    "d": "R", "D": "R",
    "Up":    "F",
    "Down":  "B",
    "Left":  "L",
    "Right": "R",
}


class GUIApp:
    def __init__(self, root, robot, handler, events):
        self.root    = root
        self.robot   = robot
        self.handler = handler
        self.events  = events

        self._held_keys: set = set()

        self.root.title("AI Buddy")
        self.root.configure(bg=BG)
        self.root.geometry("900x620")

        f_state = tkfont.Font(family="Arial", size=24, weight="bold")
        f_label = tkfont.Font(family="Arial", size=13)
        f_big   = tkfont.Font(family="Arial", size=18, weight="bold")
        f_btn   = tkfont.Font(family="Arial", size=14, weight="bold")

        top = tk.Frame(self.root, bg=PANEL, height=60)
        top.pack(fill="x")
        top.pack_propagate(False)

        self.state_var = tk.StringVar(value="IDLE")
        self.state_lbl = tk.Label(top, textvariable=self.state_var,
                                  fg=STATE_COLORS["IDLE"], bg=PANEL, font=f_state)
        self.state_lbl.pack(side="left", padx=20)

        tk.Label(top, text="WASD / arrows to drive  |  hold = move, release = stop",
                 fg=MUTED, bg=PANEL, font=tkfont.Font(family="Arial", size=10)
                 ).pack(side="left", padx=20)

        tk.Label(top, text="AI Buddy", fg=MUTED, bg=PANEL,
                 font=f_label).pack(side="right", padx=20)

        mid = tk.Frame(self.root, bg=BG)
        mid.pack(fill="both", expand=True, padx=20, pady=10)

        tk.Label(mid, text="YOU SAID", fg=MUTED, bg=BG,
                 font=f_label, anchor="w").pack(fill="x")
        self.heard_var = tk.StringVar(value="—")
        tk.Label(mid, textvariable=self.heard_var, fg=TEXT, bg=BG,
                 font=f_big, anchor="w", wraplength=860,
                 justify="left").pack(fill="x", pady=(0, 10))

        tk.Label(mid, text="AI BUDDY", fg=MUTED, bg=BG,
                 font=f_label, anchor="w").pack(fill="x")
        self.reply_var = tk.StringVar(value='Say "hey buddy" to wake me!')
        tk.Label(mid, textvariable=self.reply_var, fg=ACCENT, bg=BG,
                 font=f_big, anchor="w", wraplength=860,
                 justify="left").pack(fill="x")

        bot = tk.Frame(self.root, bg=BG)
        bot.pack(fill="x", padx=20, pady=15)

        drive = tk.Frame(bot, bg=BG)
        drive.pack(side="left")

        def mk_btn(parent, text, r, c, cmd, bg=PANEL):
            b = tk.Button(parent, text=text, font=f_btn, bg=bg, fg=TEXT,
                          width=6, height=2, activebackground=ACCENT,
                          activeforeground=TEXT, relief="flat", command=cmd)
            b.grid(row=r, column=c, padx=3, pady=3)
            return b

        def mk_hold_btn(parent, text, r, c, ble_cmd, bg=PANEL):
            b = tk.Button(parent, text=text, font=f_btn, bg=bg, fg=TEXT,
                          width=6, height=2, activebackground=ACCENT,
                          activeforeground=TEXT, relief="flat")
            b.grid(row=r, column=c, padx=3, pady=3)

            def on_press(e):
                robot.send(ble_cmd)

            def on_release(e):
                robot.send("S")

            b.bind("<ButtonPress-1>",   on_press)
            b.bind("<ButtonRelease-1>", on_release)
            b.bind("<Leave>", lambda e: robot.send("S") if e.state & 0x0100 else None)
            return b

        mk_hold_btn(drive, "▲", 0, 1, "F")
        mk_hold_btn(drive, "◀", 1, 0, "L")
        mk_btn     (drive, "■", 1, 1, lambda: robot.stop(), bg=WARN)
        mk_hold_btn(drive, "▶", 1, 2, "R")
        mk_hold_btn(drive, "▼", 2, 1, "B")

        utils = tk.Frame(bot, bg=BG)
        utils.pack(side="right")
        mk_btn(utils, "HONK",         0, 0, lambda: robot.honk())
        mk_btn(utils, "LIGHT",        0, 1, lambda: robot.light_on())
        mk_btn(utils, "FOLLOW",       1, 0, lambda: robot.start_follow(), bg="#a855f7")
        mk_btn(utils, "DANCE",        1, 1, lambda: threading.Thread(
            target=handler._cmd_dance, args=("dance", None), daemon=True).start())
        mk_btn(utils, "STOP\nFOLLOW", 2, 0, lambda: robot.stop_follow(), bg=WARN)
        mk_btn(utils, "QUIT",         2, 1, self.root.destroy, bg=WARN)

        def _on_key_press(event):
            key = event.keysym
            if key in KEY_CMD_MAP and key not in self._held_keys:
                self._held_keys.add(key)
                robot.send(KEY_CMD_MAP[key])

        def _on_key_release(event):
            key = event.keysym
            self._held_keys.discard(key)
            if not any(k in self._held_keys for k in KEY_CMD_MAP):
                robot.send("S")

        self.root.bind("<KeyPress>",   _on_key_press)
        self.root.bind("<KeyRelease>", _on_key_release)
        self.root.focus_set()

        self.root.after(100, self._drain_events)

    def _drain_events(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev["kind"]
                if kind == "state":
                    state = ev["state"]
                    self.state_var.set(state)
                    self.state_lbl.configure(fg=STATE_COLORS.get(state, TEXT))
                elif kind == "heard":
                    self.heard_var.set(f'"{ev["text"]}"')
                elif kind == "reply":
                    self.reply_var.set(ev["text"])
        except Exception:
            pass
        self.root.after(100, self._drain_events)


# --- Keyboard input (terminal) ---
def keyboard_input_loop(handler, events, tts):
    while True:
        try:
            print("\n💬 Type a command: ", end="", flush=True)
            command = input().strip().lower()
            if not command:
                continue
            if any(w in command for w in ("exit", "quit", "shutdown")):
                tts.speak("Goodbye!")
                os._exit(0)
            events.put({"kind": "state", "state": "THINKING"})
            handler.handle(command)
        except Exception:
            pass


# --- Voice loop ---
def voice_loop(stt, handler, events, tts):
    tts.speak(f"Hello {OWNER_NAME}! AI Buddy is online. Say hey buddy or type a command.")

    while True:
        try:
            events.put({"kind": "state", "state": "LISTENING"})
            heard = stt.listen(timeout=10)
            if not heard:
                continue
            if WAKE_WORD not in heard:
                continue

            events.put({"kind": "state", "state": "SPEAKING"})
            tts.speak("Yeah?")

            events.put({"kind": "state", "state": "LISTENING"})
            command = stt.listen(timeout=6)

            if not command:
                tts.speak("I didn't catch that. Go ahead.")
                command = stt.listen(timeout=6)
                if not command:
                    continue

            if any(w in command for w in ("exit", "quit", "shut down", "shutdown")):
                tts.speak("Goodbye!")
                break

            events.put({"kind": "state", "state": "THINKING"})
            handler.handle(command)

        except KeyboardInterrupt:
            break
        except Exception as e:
            log.exception(f"Voice loop error: {e}")


# --- Main ---
def main():
    import queue

    robot   = Robot()
    time.sleep(2)
    tts     = TTSEngine()
    stt     = STTEngine()
    events  = queue.Queue()
    handler = CommandHandler(robot=robot, tts=tts, events_queue=events)

    threading.Thread(
        target=keyboard_input_loop,
        args=(handler, events, tts),
        daemon=True
    ).start()

    if GUI_AVAILABLE:
        root = tk.Tk()
        GUIApp(root, robot, handler, events)
        threading.Thread(
            target=voice_loop,
            args=(stt, handler, events, tts),
            daemon=True
        ).start()
        root.mainloop()
    else:
        voice_loop(stt, handler, events, tts)


if __name__ == "__main__":
    main()