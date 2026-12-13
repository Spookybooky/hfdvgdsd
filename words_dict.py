import re

with open("russiaword.py", "r", encoding="utf-8") as f:
    raw_lines = f.read().splitlines()

# Clean words: keep Russian words (>= 2 chars, no leading hyphen fragments, no HTML entities/symbols/numbers/latin)
cleaned = []
seen = set()

for line in raw_lines:
    w = line.strip().lower()
    if not w:
        continue
    # Skip fragments starting with hyphen like -то, -ка, -петербург, -йорк, -во-первых
    if w.startswith("-"):
        continue
    # Only allow Russian letters (а-яё) and optional internal hyphens
    if not re.fullmatch(r"[а-яё]+(?:-[а-яё]+)*", w):
        continue
    w = w.strip("-")
    if len(w) < 2:
        continue
    if w not in seen:
        seen.add(w)
        cleaned.append(w)

print("Cleaned count:", len(cleaned))

# Write words_dict.py with the cleaned words list/set
words_literal = ", ".join(repr(w) for w in cleaned)
words_dict_code = f'''# Автоматически очищенный словарь из russiaword.py (без матов не резали)
# Всего уникальных слов: {len(cleaned)}

RU_WORDS: set[str] = {{
    {words_literal}
}}

EN_WORDS: set[str] = set()
ALL_WORDS: set[str] = RU_WORDS | EN_WORDS
'''

with open("words_dict.py", "w", encoding="utf-8") as f:
    f.write(words_dict_code)

print("Saved words_dict.py, size bytes:", len(words_dict_code.encode("utf-8")))
