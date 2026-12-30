import calendar  # Usado para calcular o último dia do mês na janela móvel
import html  # Escapa textos para envio seguro com parse_mode="HTML" no Telegram
import json  # Lê e salva o histórico de URLs vistas em seen.json
import os  # Lê variáveis de ambiente e credenciais do runner
import re  # Expressões regulares para datas, encerramentos e matrícula expirada
from datetime import date, datetime  # Manipulação de datas e comparação com hoje
from pathlib import Path  # Caminhos portáteis para seen.json e last_message.txt

import requests  # Envia mensagens para a API HTTP do Telegram
from playwright.sync_api import sync_playwright  # Automação headless do Chromium para raspar a DIO

# Credenciais obrigatórias do bot e do chat de destino
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

SEEN_FILE = Path("seen.json")
LAST_MSG_FILE = Path("last_message.txt")

# Exige data de início ou fim no mês/ano atual por padrão
STRICT_CURRENT_MONTH = os.environ.get("STRICT_CURRENT_MONTH", "true").lower() == "true"

MAX_DETAIL_CHECKS = 40  # Limite de bootcamps aprovados por execução
MAX_PAGE_VISITS = 120  # Teto de páginas de detalhe visitadas para evitar timeout

# Empresas com prioridade máxima (recebem estrela ⭐ e ficam no topo)
PRIORITY_COMPANIES = [
    ("IBM", ["ibm"]),
    ("Bradesco", ["bradesco"]),
    ("Santander", ["santander"]),
    ("Microsoft", ["microsoft", "azure", "copilot"]),
    ("TOTVS", ["totvs"]),
    ("NTT DATA", ["ntt data", "ntt-data", "nttdata"]),
]

# Outras empresas mapeadas para exibição limpa (sem prioridade)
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

DATE_RE = re.compile(r"\b(\d{2}/\d{2}/\d{4})\b")  # Datas no formato brasileiro DD/MM/AAAA

CLOSED_RE = re.compile(
    r"\b(encerrad[oa]s?|finalizad[oa]s?|inscri[çc][õo]es encerradas|conclu[íi]d[oa]s?)\b",
    re.I,
)  # Filtra cards já encerrados na listagem

EXPIRED_ENROLLMENT_RE = re.compile(
    r"data\s+de\s+matr[ií]cula\s+expirou\s+em\s+(\d{2}/\d{2}/\d{4})",
    re.I,
)  # Captura o aviso de matrícula expirada na página do bootcamp


def load_seen() -> set[str]:
    # Carrega URLs já processadas; em JSON inválido, retorna conjunto vazio
    if SEEN_FILE.exists():
        try:
            data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return set(data)
        except json.JSONDecodeError:
            pass
    return set()


def save_seen(seen: set[str]) -> None:
    # Persiste URLs ordenadas para diffs limpos no Git
    SEEN_FILE.write_text(
        json.dumps(sorted(seen), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def send_telegram(text: str) -> None:
    # Divide a mensagem em blocos <= 3900 chars para respeitar o limite do Telegram
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    chunks = []
    current = ""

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
    # Procura palavras-chave primeiro nas prioritárias e depois nas demais
    haystack = f"{title} {url}".lower()

    for name, keywords in PRIORITY_COMPANIES:
        if any(k in haystack for k in keywords):
            return name, True

    for name, keywords in OTHER_COMPANIES:
        if any(k in haystack for k in keywords):
            return name, False

    return source, False


def parse_date_br(date_str: str | None) -> date | None:
    # Converte DD/MM/AAAA para date; devolve None se inválido ou vazio
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, "%d/%m/%Y").date()
    except ValueError:
        return None


def parse_enrollment_status(body_text: str) -> tuple[bool, str | None]:
    # Marca como expirado apenas se houver data explícita anterior a hoje
    match = EXPIRED_ENROLLMENT_RE.search(body_text)
    if not match:
        return False, None
    exp_str = match.group(1)
    exp_date = parse_date_br(exp_str)
    if exp_date and exp_date < date.today():
        return True, exp_str
    return False, exp_str


def month_bounds(ref: date) -> tuple[date, date]:
    # Retorna o primeiro e o último dia do mês de referência
    last_day = calendar.monthrange(ref.year, ref.month)[1]
    return date(ref.year, ref.month, 1), date(ref.year, ref.month, last_day)


def evaluate_filter(
    start_date: str | None,
    end_date: str | None,
    days_left: int | None,
    body_text: str,
    strict_current_month: bool = STRICT_CURRENT_MONTH,
) -> tuple[bool, str]:
    # 1) Bloqueio duro para matrícula expirada
    is_expired, _ = parse_enrollment_status(body_text)
    if is_expired:
        return False, "expired_enrollment"

    today = date.today()
    start_obj = parse_date_br(start_date)
    end_obj = parse_date_br(end_date)

    # 2) Descarta prazos já vencidos
    if end_obj and end_obj < today:
        return False, "past_end"
    if days_left is not None and days_left < 0:
        return False, "past_days"

    # 3) Janela móvel: verifica se o intervalo [início, fim] encosta no mês atual
    if strict_current_month:
        month_start, month_end = month_bounds(today)
        effective_start = start_obj or month_start
        effective_end = end_obj or date.max

        overlaps_month = effective_start <= month_end and effective_end >= month_start
        if not overlaps_month:
            return False, "month_miss"

    return True, "ok"


def fetch_dates(page, url: str) -> tuple[str | None, str | None, int | None, str]:
    # Abre a página do bootcamp e extrai datas únicas do ano atual em diante
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1000)
        text = page.inner_text("body")
    except Exception:
        return None, None, None, ""

    found = DATE_RE.findall(text)
    parsed = []
    for d_str in found:
        d_obj = parse_date_br(d_str)
        if d_obj and d_obj.year >= date.today().year:
            parsed.append((d_str, d_obj))

    if not parsed:
        return None, None, None, text

    # Deduplica e ordena cronologicamente para inferir início e fim
    unique = []
    seen_dates = set()
    for d_str, d_obj in parsed:
        if d_obj not in seen_dates:
            seen_dates.add(d_obj)
            unique.append((d_str, d_obj))

    unique.sort(key=lambda x: x[1])
    today = date.today()

    if len(unique) >= 2:
        start_str, _ = unique[0]
        end_str, end_obj = unique[1]
        days_left = (end_obj - today).days
        return start_str, end_str, days_left, text

    # Com apenas uma data, assume-se como fim/prazo e deixa início vazio
    end_str, end_obj = unique[0]
    days_left = (end_obj - today).days
    return None, end_str, days_left, text


def scrape_dio(page) -> list[dict]:
    # Coleta links de /bootcamp/ na vitrine principal da DIO
    items = []
    url = "https://www.dio.me/bootcamp"
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)

    links = page.eval_on_selector_all(
        'a[href*="/bootcamp/"]',
        """els => els.map(e => {
            const card = e.closest('article, [class*="card"], li, div') || e;
            const cardText = (card.innerText || '').trim().replace(/\\s+/g, ' ');
            return {
                href: e.href,
                text: (e.innerText || '').trim().replace(/\\s+/g, ' '),
                cardText
            };
        })""",
    )
    seen_urls = set()
    for link in links:
        href = link["href"].split("?")[0].rstrip("/")
        if href in seen_urls or href == "https://www.dio.me/bootcamp":
            continue
        if CLOSED_RE.search(link.get("cardText", "")):
            continue
        seen_urls.add(href)

        # Fallback de título quando o texto do link é genérico
        title = link["text"] or href.split("/")[-1].replace("-", " ").title()
        if title.lower() in {"matricule-se grátis", "saiba mais", "ver mais"}:
            title = href.split("/")[-1].replace("-", " ").title()

        items.append({"source": "DIO", "title": title, "url": href})
    return items


def format_status_text(end_date_str: str | None, days_left: int | None) -> str:
    # Formata o texto de status e dias restantes (ou data de referência sem fim)
    today_str = date.today().strftime("%d/%m/%Y")
    if end_date_str and days_left is not None:
        escaped_end = html.escape(end_date_str)
        if days_left < 0:
            return f"encerrado ({escaped_end})"
        if days_left == 0:
            return f"aberto até o momento (último dia - {escaped_end})"
        if days_left == 1:
            return f"aberto até o momento (1 dia restante - {escaped_end})"
        return f"aberto até o momento ({days_left} dias restantes - {escaped_end})"
    return f"aberto até o momento ({today_str} - Não informado)"


def format_message(items: list[dict]) -> str:
    # Ordena cada grupo pelo menor prazo restante; sem prazo vai para o fim
    def sort_key(item: dict):
        d = item["days_left"]
        if d is None or d < 0:
            return (1, 99999)
        return (0, d)

    priority = sorted([i for i in items if i["is_priority"]], key=sort_key)
    others = sorted([i for i in items if not i["is_priority"]], key=sort_key)

    lines = ["🚀 <b>Novas oportunidades de Bootcamp encontradas</b>\n"]
    idx = 1

    def render_item(item: dict) -> str:
        star = "⭐ " if item["is_priority"] else ""
        company = html.escape(item["company"])
        title = html.escape(item["title"])
        url = html.escape(item["url"])
        start = html.escape(item["start_date"] or "Não informado")
        status = format_status_text(item["end_date"], item["days_left"])
        return (
            f"<b>{idx}.</b> {star}<b>{company}</b> — {title}\n"
            f"📅 Início: {start} | Status: {status}\n"
            f"🔗 {url}\n"
        )

    if priority:
        lines.append("⭐ <b>Prioridade Máxima</b> (ordenadas pelo prazo mais curto)\n")
        for item in priority:
            lines.append(render_item(item))
            idx += 1

    if others:
        lines.append("📌 <b>Demais oportunidades</b> (ordenadas pelo prazo mais curto)\n")
        for item in others:
            lines.append(render_item(item))
            idx += 1

    return "\n".join(lines).strip()


def main() -> None:
    print("START monitor.py", flush=True)

    # Modo de reenvio rápido sem raspar o site novamente
    if os.environ.get("RESEND_LAST", "").lower() == "true":
        if LAST_MSG_FILE.exists():
            last_msg = LAST_MSG_FILE.read_text(encoding="utf-8").strip()
            if last_msg:
                send_telegram(last_msg)
                print("Última mensagem reenviada com sucesso.", flush=True)
                return
        print("Nenhuma mensagem anterior salva para reenviar.", flush=True)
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

        try:
            results = scrape_dio(page)
            if not results:
                has_errors = True
                send_telegram("⚠️ Nenhum link encontrado em <b>DIO</b>; mantendo seen.json anterior.")
            else:
                collected.extend(results)
        except Exception as exc:
            has_errors = True
            send_telegram(f"⚠️ Erro ao checar <b>DIO</b>:\n<code>{html.escape(str(exc))}</code>")

        # Considera apenas URLs inéditas (salvo se IGNORE_SEEN estiver ativo)
        candidate_items = [
            item for item in collected
            if item.get("url") and (ignore_seen or item["url"] not in seen)
        ]
        filtered_items: list[dict] = []
        accepted_urls: set[str] = set()
        visited_pages = 0
        reject_counts = {
            "expired_enrollment": 0,
            "past_end": 0,
            "past_days": 0,
            "month_miss": 0,
        }

        for item in candidate_items:
            if len(filtered_items) >= MAX_DETAIL_CHECKS or visited_pages >= MAX_PAGE_VISITS:
                break

            visited_pages += 1
            company, is_priority = detect_company(
                item["title"], item["url"], item["source"]
            )
            start_date, end_date, days_left, body_text = fetch_dates(page, item["url"])

            passed, reason = evaluate_filter(
                start_date, end_date, days_left, body_text
            )
            if not passed:
                reject_counts[reason] = reject_counts.get(reason, 0) + 1
                continue

            item.update(
                {
                    "company": company,
                    "is_priority": is_priority,
                    "start_date": start_date,
                    "end_date": end_date,
                    "days_left": days_left,
                }
            )
            filtered_items.append(item)
            accepted_urls.add(item["url"])

        browser.close()

    # Resumo de auditoria para os logs do GitHub Actions
    print(
        f"coletados={len(collected)} | candidatos={len(candidate_items)} | "
        f"visitados={visited_pages} | filtrados={len(filtered_items)} | "
        f"rejeitados={reject_counts} | strict_month={STRICT_CURRENT_MONTH}",
        flush=True,
    )

    if filtered_items:
        msg = format_message(filtered_items)
        send_telegram(msg)
        LAST_MSG_FILE.write_text(msg, encoding="utf-8")
    else:
        print("Nenhuma nova oportunidade dentro do filtro encontrada.", flush=True)
        if not has_errors:
            send_telegram(
                "📍 <b>Sem novidades por enquanto</b>. Varredura concluída hoje: "
                "nenhuma oportunidade nova passou nos filtros."
            )

    # Mantém apenas URLs ainda ativas na coleta somadas às aceitas hoje
    active_urls = {item["url"] for item in collected if item.get("url")}
    kept_seen = (seen & active_urls) | accepted_urls

    if not has_errors and active_urls:
        save_seen(kept_seen)
    else:
        save_seen(seen.union(accepted_urls))


if __name__ == "__main__":
    main()
