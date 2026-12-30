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


def parse_date_br(date_str: str) -> date | None:
    """Converte string 'DD/MM/AAAA' em objeto date; retorna None se for inválida."""
    try:
        return datetime.strptime(date_str, "%d/%m/%Y").date()
    except ValueError:
        return None


def fetch_dates(page, url: str) -> tuple[str | None, str | None, int | None]:
    """Acessa a página individual do bootcamp para extrair datas de início, fim e dias restantes."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1000)  # Pequena pausa para renderização de conteúdo dinâmico
        text = page.inner_text("body")
    except Exception:
        return None, None, None

    found = DATE_RE.findall(text)
    parsed = []
    for d_str in found:
        d_obj = parse_date_br(d_str)
        # Ignora datas de anos anteriores para evitar ruído
        if d_obj and d_obj.year >= date.today().year:
            parsed.append((d_str, d_obj))

    if not parsed:
        return None, None, None

    # Remove datas repetidas mantendo apenas uma ocorrência de cada
    unique = []
    seen_dates = set()
    for d_str, d_obj in parsed:
        if d_obj not in seen_dates:
            seen_dates.add(d_obj)
            unique.append((d_str, d_obj))

    # Ordena cronologicamente: a primeira costuma ser início e a segunda, o fim
    unique.sort(key=lambda x: x[1])
    today = date.today()

    if len(unique) >= 2:
        start_str, _ = unique[0]
        end_str, end_obj = unique[1]
        days_left = (end_obj - today).days
        return start_str, end_str, days_left

    # Se encontrou apenas uma data, trata como data de encerramento
    end_str, end_obj = unique[0]
    days_left = (end_obj - today).days
    return None, end_str, days_left


def scrape_dio(page) -> list[dict]:
    """Coleta a lista de bootcamps disponíveis na DIO."""
    items = []
    url = "https://www.dio.me/bootcamp"
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)

    # Extrai todos os links que apontam para páginas de bootcamp
    links = page.eval_on_selector_all(
        'a[href*="/bootcamp/"]',
        """els => els.map(e => ({
            href: e.href,
            text: (e.innerText || '').trim().replace(/\\s+/g, ' ')
        }))""",
    )
    seen_urls = set()
    for link in links:
        href = link["href"].split("?")[0].rstrip("/")  # Remove parâmetros de rastreio (?utm=...)
        if href in seen_urls or href == "https://www.dio.me/bootcamp":
            continue
        seen_urls.add(href)

        # Usa o texto do link; se for genérico, monta o título a partir da URL
        title = link["text"] or href.split("/")[-1].replace("-", " ").title()
        if title.lower() in {"matricule-se grátis", "saiba mais", "ver mais"}:
            title = href.split("/")[-1].replace("-", " ").title()

        items.append({"source": "DIO", "title": title, "url": href})
    return items


def scrape_santander(page) -> list[dict]:
    """Coleta a lista de programas disponíveis no Santander Open Academy."""
    items = []
    url = "https://www.santanderopenacademy.com/pt_br/index.html"
    # domcontentloaded + pausa evita timeout causado por scripts contínuos da página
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


def format_days(days_left: int | None) -> str:
    """Transforma a contagem numérica de dias em um texto amigável."""
    if days_left is None:
        return "prazo não informado"
    if days_left < 0:
        return "encerrado"
    if days_left == 0:
        return "último dia!"
    if days_left == 1:
        return "1 dia restante"
    return f"{days_left} dias restantes"


def format_message(items: list[dict]) -> str:
    """Separa por prioridade, ordena pelo menor prazo e monta o texto HTML para o Telegram."""
    def sort_key(item: dict):
        d = item["days_left"]
        # Itens sem data ou já encerrados ficam no final do grupo
        if d is None or d < 0:
            return (1, 99999)
        return (0, d)

    priority = sorted([i for i in items if i["is_priority"]], key=sort_key)
    others = sorted([i for i in items if not i["is_priority"]], key=sort_key)

    lines = ["🚀 <b>Novas oportunidades de Bootcamp encontradas</b>\n"]
    idx = 1

    if priority:
        lines.append("⭐ <b>Prioridade Máxima</b> (ordenadas pelo prazo mais curto)\n")
        for item in priority:
            start = item["start_date"] or "Não informado"
            end = item["end_date"] or "Não informado"
            remaining = format_days(item["days_left"])
            lines.append(
                f"<b>{idx}.</b> ⭐ <b>{item['company']}</b> — {item['title']}\n"
                f"📅 Início: {start} | Fim: {end} <i>({remaining})</i>\n"
                f"🔗 {item['url']}\n"
            )
            idx += 1

    if others:
        lines.append("📌 <b>Demais oportunidades</b> (ordenadas pelo prazo mais curto)\n")
        for item in others:
            start = item["start_date"] or "Não informado"
            end = item["end_date"] or "Não informado"
            remaining = format_days(item["days_left"])
            lines.append(
                f"<b>{idx}.</b> <b>{item['company']}</b> — {item['title']}\n"
                f"📅 Início: {start} | Fim: {end} <i>({remaining})</i>\n"
                f"🔗 {item['url']}\n"
            )
            idx += 1

    return "\n".join(lines).strip()


def main() -> None:
    """Fluxo principal: coleta, compara com o estado anterior, busca datas, notifica e salva."""
    seen = load_seen()
    collected: list[dict] = []
    has_errors = False  # Trava de segurança para não limpar seen.json em caso de falha

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        # User-agent de navegador comum para evitar bloqueios simples
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()

        # Executa cada scraper isoladamente para que a falha de um não impeça o outro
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

        # Separa o que está no ar agora e o que é novidade em relação ao seen.json
        active_urls = {item["url"] for item in collected if item.get("url")}
        new_items = [item for item in collected if item["url"] not in seen]

        # Só abre as páginas individuais das oportunidades novas (evita lentidão)
        for item in new_items:
            company, is_priority = detect_company(
                item["title"], item["url"], item["source"]
            )
            start_date, end_date, days_left = fetch_dates(page, item["url"])
            item.update(
                {
                    "company": company,
                    "is_priority": is_priority,
                    "start_date": start_date,
                    "end_date": end_date,
                    "days_left": days_left,
                }
            )

        browser.close()

    if new_items:
        send_telegram(format_message(new_items))
    else:
        print("Nenhuma nova oportunidade encontrada.")

    # Se tudo rodou sem erros, mantém apenas os ativos (remove encerrados)
    # Se houve erro em alguma fonte, preserva os antigos somados aos novos coletados
    if not has_errors and active_urls:
        save_seen(active_urls)
    else:
        save_seen(seen.union(active_urls))


if __name__ == "__main__":
    main()
