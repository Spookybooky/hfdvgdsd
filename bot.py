with open("bot_restored.py", "r", encoding="utf-8") as f:
    src = f.read()

# Найдём блок конфига и ask_ai_reply и обновим под бесплатные модели OpenRouter с автоперебором запасных
old_cfg = '''AI_API_KEY = os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.openai.com/v1")
AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")'''

new_cfg = '''AI_API_KEY = os.getenv("AI_API_KEY") or os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://openrouter.ai/api/v1")
AI_MODEL = os.getenv("AI_MODEL", "openrouter/free")
FREE_FALLBACK_MODELS = [
    "openrouter/free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
]'''

assert old_cfg in src, "old_cfg not found"
src = src.replace(old_cfg, new_cfg, 1)

old_ask = '''# --- Запрос к нейросети (OpenAI / OpenRouter / Moonshot Kimi / др.) ---
async def ask_ai_reply(owner_id: int, chat_id: int, user_name: str, user_text: str) -> str | None:
    if not AI_API_KEY:
        return None
    cfg = await get_user_settings(owner_id)
    persona_cfg = PERSONAS.get(cfg["ai_persona"], PERSONAS["default"])
    hist = ai_history.setdefault(chat_id, [])
    hist.append({"role": "user", "content": f"{user_name}: {user_text}"})
    if len(hist) > 10:
        hist[:] = hist[-10:]

    messages = [{"role": "system", "content": persona_cfg["prompt"]}] + hist
    url = f"{AI_BASE_URL.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}
    payload = {"model": AI_MODEL, "messages": messages, "max_tokens": 250, "temperature": 0.75}

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=15) as resp:
                if resp.status != 200:
                    err = await resp.text()
                    logging.error(f"AI API error {resp.status}: {err}")
                    return None
                data = await resp.json()
                reply = data["choices"][0]["message"]["content"].strip()
                hist.append({"role": "assistant", "content": reply})
                return reply
    except Exception as e:
        logging.error(f"Ошибка запроса к нейросети: {e}")
        return None'''

new_ask = '''# --- Запрос к нейросети (бесплатные модели OpenRouter с автоперебором запасных) ---
async def ask_ai_reply(owner_id: int, chat_id: int, user_name: str, user_text: str) -> str | None:
    if not AI_API_KEY:
        return None
    cfg = await get_user_settings(owner_id)
    persona_cfg = PERSONAS.get(cfg["ai_persona"], PERSONAS["default"])
    hist = ai_history.setdefault(chat_id, [])
    user_entry = {"role": "user", "content": f"{user_name}: {user_text}"}
    hist.append(user_entry)
    if len(hist) > 10:
        hist[:] = hist[-10:]

    messages = [{"role": "system", "content": persona_cfg["prompt"]}] + hist
    url = f"{AI_BASE_URL.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}

    candidates = [AI_MODEL] + [m for m in FREE_FALLBACK_MODELS if m != AI_MODEL]

    async with aiohttp.ClientSession() as session:
        for model_name in candidates:
            payload = {"model": model_name, "messages": messages, "max_tokens": 250, "temperature": 0.75}
            try:
                async with session.post(url, json=payload, headers=headers, timeout=15) as resp:
                    if resp.status != 200:
                        err = await resp.text()
                        logging.warning(f"Модель {model_name} вернула {resp.status}: {err[:120]}")
                        continue
                    data = await resp.json()
                    choices = data.get("choices") or []
                    if not choices:
                        continue
                    reply = (choices[0].get("message", {}).get("content") or "").strip()
                    if not reply:
                        continue
                    hist.append({"role": "assistant", "content": reply})
                    return reply
            except Exception as e:
                logging.warning(f"Сбой модели {model_name}: {e}")
                continue

    if hist and hist[-1] is user_entry:
        hist.pop()
    return None'''

assert old_ask in src, "old_ask not found"
src = src.replace(old_ask, new_ask, 1)

with open("bot_restored.py", "w", encoding="utf-8") as f:
    f.write(src)

print("Updated bot_restored.py successfully")
