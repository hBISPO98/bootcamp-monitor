import html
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

# True = exige data de início ou fim no mês/ano atual (pode zerar resultados sem data no HTML)
# False = aceita bootcamps abertos sem data vencida e exibe "Não informado" quando faltar
STRICT_CURRENT_MONTH = os.environ.get("STRICT_CURRENT_MONTH", "false").lower() == "true"

# Máximo de oportunidades válidas retornadas por execução
MAX_DETAIL_CHECKS = 40

# Teto de segurança de páginas internas abertas por execução para evitar timeout no GitHub Actions
MAX_PAGE_VISITS = 120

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

# Termos que indicam inscrição/programa encerrado nos cards da listagem
CLOSED_RE = re.compile(
    r"\b(encerrad[oa]s?|finalizad[oa]s?|inscri[çc][õo]es encerradas|conclu[íi]d[oa]s?)\b",
    re.I,
)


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


def evaluate_filter(
    start_date: str | None,
    end_date: str | None,
    days_left: int | None,
    strict_current_month: bool = STRICT_CURRENT_MONTH,
) -> tuple[bool, str]:
    """Avalia se o bootcamp deve entrar e retorna (aprovado, motivo_se_rejeitado)."""
    today = date.today()
    start_obj = parse_date_br(start_date)
    end_obj = parse_date_br(end_date)

    # Descarta se a data de encerramento já passou ou se o prazo restante é negativo
    if end_obj and end_obj < today:
        return False, "past_end"
    if days_left is not None and days_left < 0:
        return False, "past_days"

    if strict_current_month:
        in_month = (
            (start_obj and start_obj.year == today.year and start_obj.month == today.month)
            or (end_obj and end_obj.year == today.year and end_obj.month == today.month)
        )
        if not in_month:
            return False, "month_miss"

    return True, "ok"


def fetch_dates(page, url: str) -> tuple[str | None, str | None, int | None, str]:
    """Acessa a página individual do bootcamp para extrair datas e texto do corpo."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(1000)  # Pequena pausa para renderização de conteúdo dinâmico
        text = page.inner_text("body")
    except Exception:
        return None, None, None, ""

    found = DATE_RE.findall(text)
    parsed = []
    for d_str in found:
        d_obj = parse_date_br(d_str)
        # Ignora datas de anos anteriores para evitar ruído (ex.: 2024)
        if d_obj and d_obj.year >= date.today().year:
            parsed.append((d_str, d_obj))

    if not parsed:
        return None, None, None, text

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
        return start_str, end_str, days_left, text

    # Se encontrou apenas uma data, trata como data de encerramento
    end_str, end_obj = unique[0]
    days_left = (end_obj - today).days
    return None, end_str, days_left, text


def scrape_dio(page) -> list[dict]:
    """Coleta a lista de bootcamps disponíveis na DIO descartando cards marcados como encerrados."""
    items = []
    url = "https://www.dio.me/bootcamp"
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)

    # Lê o link e o texto do card/ancestral mais próximo para ignorar encerrados na listagem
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
        href = link["href"].split("?")[0].rstrip("/")  # Remove parâmetros de rastreio (?utm=...)
        if href in seen_urls or href == "https://www.dio.me/bootcamp":
            continue
        if CLOSED_RE.search(link.get("cardText", "")):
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


def format_days_range(end_date_str: str | None, days_left: int | None) -> str:
    """Formata 'tempo atual - tempo de conclusão de inscrições' (ou 'Não informado')."""
    today_str = date.today().strftime("%d/%m/%Y")
    if not end_date_str or days_left is None:
        return f"{today_str} - Não informado"
    if days_left < 0:
        return f"{today_str} - Encerrado ({html.escape(end_date_str)})"
    if days_left == 0:
        return f"{today_str} - Último dia ({html.escape(end_date_str)})"
    if days_left == 1:
        return f"{today_str} - 1 dia ({html.escape(end_date_str)})"
    return f"{today_str} - {days_left} dias ({html.escape(end_date_str)})"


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

    def render_item(item: dict, star_prefix: str) -> str:
        priority_label = "Alta (⭐)" if item["is_priority"] else "Normal"
        company = html.escape(item["company"])
        title = html.escape(item["title"])
        url = html.escape(item["url"])
        start = html.escape(item["start_date"] or "Não informado")
        end = html.escape(item["end_date"] or "Não informado")
        window = format_days_range(item["end_date"], item["days_left"])
        return (
            f"<b>{idx}.</b> {star_prefix}<b>Prioridade:</b> {priority_label}\n"
            f"🏢 <b>Empresa:</b> {company}\n"
            f"🎓 <b>Bootcamp:</b> {title}\n"
            f"📅 <b>Início:</b> {start} | <b>Fim:</b> {end}\n"
            f"⏳ <b>Prazo:</b> {window}\n"
            f"🔗 {url}\n"
        )

    if priority:
        lines.append("⭐ <b>Prioridade Máxima</b> (ordenadas pelo prazo mais curto)\n")
        for item in priority:
            lines.append(render_item(item, "⭐ "))
            idx += 1

    if others:
        lines.append("📌 <b>Demais oportunidades</b> (ordenadas pelo prazo mais curto)\n")
        for item in others:
            lines.append(render_item(item, ""))
            idx += 1

    return "\n".join(lines).strip()


def main() -> None:
    """Fluxo principal: coleta, compara, filtra encerrados/mês, notifica e salva."""
    print("START monitor.py", flush=True)

    # Reenvio sob demanda da última mensagem salva (evita depender de detecção de chat apagado)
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
                send_telegram(f"⚠️ Erro ao checar <b>{label}</b>:\n<code>{html.escape(str(exc))}</code>")

        candidate_items = [
            item for item in collected
            if item.get("url") and (ignore_seen or item["url"] not in seen)
        ]
        filtered_items: list[dict] = []
        accepted_urls: set[str] = set()
        visited_pages = 0
        reject_counts = {"past_end": 0, "past_days": 0, "month_miss": 0}

        # Verifica candidatos até atingir MAX_DETAIL_CHECKS válidos (com teto de visitas por segurança)
        for item in candidate_items:
            if len(filtered_items) >= MAX_DETAIL_CHECKS or visited_pages >= MAX_PAGE_VISITS:
                break

            visited_pages += 1
            company, is_priority = detect_company(
                item["title"], item["url"], item["source"]
            )
            start_date, end_date, days_left, _ = fetch_dates(page, item["url"])

            passed, reason = evaluate_filter(start_date, end_date, days_left)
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

    # Diagnóstico no log do GitHub Actions para entender quando o envio é pulado
    print(
        f"coletados={len(collected)} | candidatos={len(candidate_items)} | "
        f"visitados={visited_pages} | filtrados={len(filtered_items)} | "
        f"rejeitados={reject_counts} | strict_month={STRICT_CURRENT_MONTH}",
        flush=True,
    )

    if filtered_items:
        msg = format_message(filtered_items)
        send_telegram(msg)
        # Persiste o último texto enviado para recuperação manual caso o chat seja apagado
        LAST_MSG_FILE.write_text(msg, encoding="utf-8")
    else:
        print("Nenhuma nova oportunidade dentro do filtro encontrada.", flush=True)
        if not has_errors:
            send_telegram(
                "📍 <b>Sem novidades por enquanto</b>. Varredura concluída hoje: "
                "nenhuma oportunidade nova passou nos filtros."
            )

    # Mantém URLs já vistas que continuam ativas + aprovadas nesta rodada
    # (não inclui descartadas pelo filtro para permitir reavaliação se mudarem)
    active_urls = {item["url"] for item in collected if item.get("url")}
    kept_seen = (seen & active_urls) | accepted_urls

    if not has_errors and active_urls:
        save_seen(kept_seen)
    else:
        save_seen(seen.union(accepted_urls))


if __name__ == "__main__":
    main()
