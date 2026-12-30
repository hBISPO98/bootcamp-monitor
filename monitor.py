import json
import os
import re
from pathlib import Path
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

SEEN_FILE = Path("seen.json")

# URLs para monitorar
TARGETS = [
    {
        "name": "DIO Bootcamps",
        "url": "https://www.dio.me/bootcamp",
    },
    {
        "name": "Santander Open Academy",
        "url": "https://www.santanderopenacademy.com/pt_br/index.html",
    },
]

# Palavras-chave (empresas + temas de interesse)
KEYWORDS = [
    "bradesco", "santander", "ntt", "totvs", "microsoft", "ibm", "suzano", "sysvision",
    "python", "dados", "data", "power bi", "ia", "genai", "copilot", "automação", "automacao", "sql",
]

# Filtro para evitar falsos positivos (ex: "ia" dentro de outras palavras)
PATTERN = re.compile(r"\b(" + "|".join(re.escape(k) for k in KEYWORDS) + r")\b", re.IGNORECASE)


def load_seen() -> set:
    if SEEN_FILE.exists():
        return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
    return set()


def save_seen(seen: set) -> None:
    SEEN_FILE.write_text(json.dumps(sorted(seen), indent=2, ensure_ascii=False), encoding="utf-8")


def send_telegram(message: str) -> None:
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    resp = requests.post(url, json=payload, timeout=15)
    resp.raise_for_status()


def fetch_rendered_html(url: str) -> str:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )
        page.goto(url, wait_until="networkidle", timeout=60000)
        # Dá um tempo extra para lazy-load de cards
        page.wait_for_timeout(4000)
        html = page.content()
        browser.close()
        return html


def extract_matches(target: dict) -> list[dict]:
    html = fetch_rendered_html(target["url"])
    soup = BeautifulSoup(html, "html.parser")
    matches = []
    seen_links = set()

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        text = " ".join(a.get_text(" ", strip=True).split())
        if not text or len(text) < 8:
            continue

        # Normaliza links relativos
        if href.startswith("/"):
            base = "/".join(target["url"].split("/")[:3])
            href = base + href

        if href in seen_links:
            continue

        if PATTERN.search(text) or PATTERN.search(href):
            seen_links.add(href)
            matches.append({"source": target["name"], "title": text[:160], "url": href})

    return matches


def main():
    seen = load_seen()
    new_items = []

    for target in TARGETS:
        try:
            items = extract_matches(target)
            for item in items:
                if item["url"] not in seen:
                    new_items.append(item)
                    seen.add(item["url"])
        except Exception as e:
            send_telegram(f"⚠️ Erro ao checar <b>{target['name']}</b>:\n<code>{e}</code>")

    if new_items:
        # Envia em blocos para não estourar o limite de 4096 caracteres do Telegram
        header = f"🚀 <b>{len(new_items)} nova(s) oportunidade(s) encontrada(s):</b>\n\n"
        msg = header
        for item in new_items:
            line = f"• <b>[{item['source']}]</b> {item['title']}\n  {item['url']}\n\n"
            if len(msg) + len(line) > 3800:
                send_telegram(msg)
                msg = line
            else:
                msg += line
        send_telegram(msg)
        save_seen(seen)
    else:
        print("Nenhuma novidade encontrada.")


if __name__ == "__main__":
    main()
