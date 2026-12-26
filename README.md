# AI Buddy

A voice-controlled robot assistant. **1st Best Overall** at the Louisiana Tech campus expo.

## Features
- Wake word ("hey buddy") and spoken replies
- Drive by voice, keyboard or on-screen buttons over Bluetooth Low Energy
- Follow mode
- Timers, reminders, notes, shopping and to-do lists (SQLite)
- Weather, jokes, Wikipedia lookups, and open questions answered by the Claude API

## How it works
Speech or typed text → pattern-matched command router → local action, robot command over BLE, or Claude.

## Run it
```bash
python3 -m venv .venv
source .venv/bin/activate
brew install portaudio   # macOS, needed for PyAudio
pip install -r requirements.txt
cp .env.example .env     # then add your own values
python robot.py
```
Without a robot connected, it runs in "fake robot" mode and logs the movements.
