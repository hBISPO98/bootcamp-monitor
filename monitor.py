import json
import os
import re
from datetime import date, datetime
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

# Credenciais vindas dos Secrets do GitHub Actions
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

# Arquivo que guarda as URLs dos bootcamps ativos na última execução
SEEN_FILE = Path("seen.json")

# Arquivo que guarda o texto da última notificação enviada (permite reenvio sob demanda)
LAST_MSG_FILE = Path("last_message.txt")

# Máximo de oportunidades enviadas na mensagem por execução
MAX_ITEMS = 40

# Empresas que aparecem no topo da notificação (⭐)
# Formato: ("Nome exibido", [palavras-chave para busca no título/URL])
PRIORITY_COMPANIES = [
    ("IBM", ["ibm"]),
    ("Bradesco", ["bradesco"]),
    ("Santander", ["santander"]),
    ("Microsoft", ["microsoft", "azure", "copilot"]),
    ("TOTVS", ["totvs"]),
    ("NTT DATA", ["ntt data", "ntt-data", "nttdata"]),
]

# Demais empresas mapeadas para exibir o nome corretamente no alerta
OTHER_COMPANIES = [
    ("Itaú", ["itau", "itaú"]),
    ("Nexa", ["nexa"]),
    ("GFT", ["gft"]),
    ("Sysvision", ["sysvision"]),
    ("Blip", ["blip"]),
    ("Suzano", ["suzano"]),
    ("Avanade", ["avanade"]),
    ("Riachuelo", ["riachuelo"]),
    ("Claro", ["claro"]),
    ("Vivo", ["vivo"]),
    ("Klabin", ["klabin"]),
    ("Nubank", ["nubank"]),
    ("XP", ["xp inc", "xp "]),
    ("BTG", ["btg"]),
    ("Caixa", ["caixa"]),
    ("Banco do Brasil", ["banco do brasil"]),
]

# Expressão regular para encontrar datas no formato brasileiro DD/MM/AAAA
DATE_RE = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")


def load_seen() -> set[str]:
    """Lê o seen.json e retorna um conjunto (set) com as URLs já vistas."""
    if SEEN_FILE.exists():
        try:
            data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return set(data)
        except json.JSONDecodeError:
            pass  # Se o arquivo estiver corrompido ou vazio, recomeça do zero
    return set()


def save_seen(seen: set[str]) -> None:
    """Salva o conjunto de URLs em seen.json em ordem alfabética."""
    SEEN_FILE.write_text(
        json.dumps(sorted(seen), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def send_telegram(text: str) -> None:
    """Envia mensagens ao Telegram, fatiando em blocos para não passar de 4096 caracteres."""
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    chunks = []
    current = ""

    # Agrupa linhas em blocos de até ~3900 caracteres (margem de segurança)
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > 3900:
            chunks.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    if current:
        chunks.append(current)

    for chunk in chunks:
        resp = requests.post(
            url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=30,
        )
        resp.raise_for_status()


def detect_company(title: str, url: str, source: str) -> tuple[str, bool]:
    """Identifica a empresa pelo título/URL e informa se ela é prioritária."""
    haystack = f"{title} {url}".lower()

    for name, keywords in PRIORITY_COMPANIES:
        if any(k in haystack for k in keywords):
            return name, True

    for name, keywords in OTHER_COMPANIES:
        if any(k in haystack for k in keywords):
            return name, False

    # Qualquer oportunidade vinda do Santander Open Academy entra como prioridade
    if "santander" in source.lower():
        return "Santander", True

    return source, False


def parse_date_br(date_str: str | None) -> date | None:
    """Converte string 'DD/MM/AAAA' em objeto date; retorna None se for inválida."""
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, "%d/%m/%Y").date()
    except ValueError:
        return None


def scrape_dio(page) -> list[dict]:
    """Coleta a lista de bootcamps disponíveis na DIO."""
    items = []
    url = "https://www.dio.me/bootcamp"
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)

    links = page.eval_on_selector_all(
        'a[href*="/bootcamp/"]',
        """els => els.map(e => ({
            href: e.href,
            text: (e.innerText || '').trim().replace(/\\s+/g, ' ')
        }))""",
    )
    seen_urls = set()
    for link in links:
        href = link["href"].split("?")[0].rstrip("/")
        if href in seen_urls or href == "https://www.dio.me/bootcamp":
            continue
        seen_urls.add(href)

        title = link["text"] or href.split("/")[-1].replace("-", " ").title()
        if title.lower() in {"matricule-se grátis", "saiba mais", "ver mais"}:
            title = href.split("/")[-1].replace("-", " ").title()

        items.append({"source": "DIO", "title": title, "url": href})
    return items


def scrape_santander(page) -> list[dict]:
    """Coleta a lista de programas disponíveis no Santander Open Academy."""
    items = []
    url = "https://www.santanderopenacademy.com/pt_br/index.html"
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)

    links = page.eval_on_selector_all(
        'a[href*="/program/"]',
        """els => els.map(e => ({
            href: e.href,
            text: (e.innerText || '').trim().replace(/\\s+/g, ' ')
        }))""",
    )
    seen_urls = set()
    for link in links:
        href = link["href"].split("?")[0].rstrip("/")
        if href in seen_urls:
            continue
        seen_urls.add(href)

        title = link["text"] or href.split("/")[-1].replace("-", " ").title()
        items.append({"source": "Santander Open Academy", "title": title, "url": href})
    return items


def format_message(items: list[dict]) -> str:
    """Separa por prioridade e monta o texto HTML para o Telegram."""
    priority = [i for i in items if i["is_priority"]]
    others = [i for i in items if not i["is_priority"]]

    lines = ["🚀 <b>Novas oportunidades de Bootcamp encontradas</b>\n"]
    idx = 1

    if priority:
        lines.append("⭐ <b>Prioridade Máxima</b>\n")
        for item in priority:
            lines.append(
                f"<b>{idx}.</b> ⭐ <b>{item['company']}</b> — {item['title']}\n"
                f"🔗 {item['url']}\n"
            )
            idx += 1

    if others:
        lines.append("📌 <b>Demais oportunidades</b>\n")
        for item in others:
            lines.append(
                f"<b>{idx}.</b> <b>{item['company']}</b> — {item['title']}\n"
                f"🔗 {item['url']}\n"
            )
            idx += 1

    return "\n".join(lines).strip()


def main() -> None:
    """Fluxo principal: coleta, compara com seen.json, notifica (até MAX_ITEMS) e salva."""
    # Reenvio sob demanda da última mensagem salva
    if os.environ.get("RESEND_LAST", "").lower() == "true":
        if LAST_MSG_FILE.exists():
            last_msg = LAST_MSG_FILE.read_text(encoding="utf-8").strip()
            if last_msg:
                send_telegram(last_msg)
                print("Última mensagem reenviada com sucesso.")
                return
        print("Nenhuma mensagem anterior salva para reenviar.")
        return

    seen = load_seen()
    ignore_seen = os.environ.get("IGNORE_SEEN", "").lower() == "true"
    collected: list[dict] = []
    has_errors = False

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()

        for label, scraper in [
            ("DIO", scrape_dio),
            ("Santander Open Academy", scrape_santander),
        ]:
            try:
                results = scraper(page)
                if not results:
                    has_errors = True
                    send_telegram(f"⚠️ Nenhum link encontrado em <b>{label}</b>; mantendo seen.json anterior.")
                else:
                    collected.extend(results)
            except Exception as exc:
                has_errors = True
                send_telegram(f"⚠️ Erro ao checar <b>{label}</b>:\n<code>{exc}</code>")

        browser.close()

    candidate_items = [
        item for item in collected
        if item.get("url") and (ignore_seen or item["url"] not in seen)
    ]

    selected_items: list[dict] = []
    for item in candidate_items[:MAX_ITEMS]:
        company, is_priority = detect_company(
            item["title"], item["url"], item["source"]
        )
        item_copy = dict(item)
        item_copy["company"] = company
        item_copy["is_priority"] = is_priority
        selected_items.append(item_copy)

    print(
        f"coletados={len(collected)} | candidatos={len(candidate_items)} | "
        f"enviados={len(selected_items)}"
    )

    if selected_items:
        msg = format_message(selected_items)
        send_telegram(msg)
        LAST_MSG_FILE.write_text(msg, encoding="utf-8")
    else:
        print("Nenhuma nova oportunidade encontrada.")
        if not has_errors:
            send_telegram(
                "📍 <b>Sem novidades por enquanto</b>. Varredura concluída hoje: "
                "nenhuma oportunidade nova passou nos filtros."
            )

    active_urls = {item["url"] for item in collected if item.get("url")}
    selected_urls = {item["url"] for item in selected_items}

    if not has_errors and active_urls:
        save_seen((seen & active_urls) | selected_urls)
    else:
        save_seen(seen | selected_urls)


if __name__ == "__main__":
    main()
