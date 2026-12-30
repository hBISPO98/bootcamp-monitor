# Bootcamp Monitor 🤖

Monitor automático em Python com **Playwright** (automação de navegadores para renderizar páginas com JavaScript) que acompanha bootcamps da **DIO**, prioriza empresas em destaque, filtra itens encerrados, com matrícula expirada ou fora do mês atual e envia alertas em HTML pelo **Telegram** via **GitHub Actions**.

## Como funciona

- **Coleta:** acessa exclusivamente a DIO (`/bootcamp`) usando Playwright em modo headless.
- **Filtragem:** ignora cartões com termos de encerramento (`CLOSED_RE`), bloqueia avisos de matrícula expirada (`EXPIRED_ENROLLMENT_RE`), descarta datas/prazos vencidos (`past_end` / `past_days`) e, quando `STRICT_CURRENT_MONTH = True`, aplica uma janela móvel (`month_bounds`) exigindo sobreposição com o mês/ano atual.
- **Priorização e ordenação:** separa empresas prioritárias (`⭐`) das demais e ordena cada grupo pelo menor prazo restante (`days_left`).
- **Deduplicação:** guarda os URLs ativos e aprovados em `seen.json` para evitar envios repetidos entre execuções diárias.
- **Recuperação de conversa:** guarda o último texto enviado em `last_message.txt` para permitir o reenvio manual caso o histórico do Telegram seja apagado.

## Estrutura do projeto

```text
monitor-bootcamps/
├── .github/
│   └── workflows/
│       └── monitor.yml       # Agendamento diário (09:00 BRT / 12:00 UTC) e disparo manual
├── monitor.py                # Scraping (coleta automática de dados web), filtragem, envio ao Telegram e gestão de status
├── seen.json                 # Lista persistida de URLs já vistas/ativas
├── last_message.txt          # Cópia da última notificação enviada ao Telegram
└── requirements.txt          # Dependências Python do projeto
```

## Como criar e rodar o seu próprio monitor

1. **Crie o repositório:** faça um *fork* ou clone este projeto para a sua conta no GitHub.

   
3. **Limpe o estado herdado (recomendado):** para não herdar o histórico de outra pessoa, zere `seen.json` para `[]` e remova ou esvazie `last_message.txt` antes da primeira execução.


4. **Crie o bot no Telegram:**
   - Fale com o `@BotFather`, crie um bot e copie o token.
   - Abra a conversa com o bot, envie `/start` e consulte `https://api.telegram.org/bot<SEU_TOKEN>/getUpdates` para obter o `chat.id`.

    
5. **Configure os Secrets no GitHub:** em *Settings → Secrets and variables → Actions*, cadastre:
   - `TELEGRAM_TOKEN` — token do bot.
   - `TELEGRAM_CHAT_ID` — ID do chat privado, grupo ou canal.

     
6. **Ative permissões de escrita no Actions:** em *Settings → Actions → General → Workflow permissions*, marque *Read and write permissions* (ou mantenha `permissions: contents: write` no workflow) para o robô conseguir commitar `seen.json` e `last_message.txt`.


7. **Personalize (opcional):** ajuste `PRIORITY_COMPANIES`, `OTHER_COMPANIES`, `STRICT_CURRENT_MONTH` ou o `cron` em `.github/workflows/monitor.yml`.


8. **Teste manualmente:** vá em *Actions → Monitor de Bootcamps → Run workflow* com `resend_last: "false"`.

## Execução e reenvio manual

- **Automática:** executa uma vez por dia às **09:00 BRT** (`0 12 * * *` em UTC).
- **Manual (*Run workflow*):**
  - `resend_last: "false"` — executa o fluxo completo de coleta, filtragem e notificação de novidades.
  - `resend_last: "true"` — não abre o navegador nem consulta a DIO; reenvia o conteúdo de `last_message.txt` (se existir).

## Modelos de saída

Quando há bootcamps aprovados nos filtros:

```text
🚀 Novas oportunidades de Bootcamp encontradas

⭐ Prioridade Máxima (ordenadas pelo prazo mais curto)
1. ⭐ Santander — Bootcamp Santander 2026
📅 Início: 05/12/2026 | Status: aberto até o momento (10 dias restantes - 09/01/2027)
🔗 [https://www.dio.me/bootcamp/santander-2026](https://www.dio.me/bootcamp/santander-2026)

📌 Demais oportunidades (ordenadas pelo prazo mais curto)
2. DIO — Bootcamp Exemplo
📅 Início: Não informado | Status: aberto até o momento (30/12/2026 - Não informado)
🔗 [https://www.dio.me/bootcamp/exemplo](https://www.dio.me/bootcamp/exemplo)
```

Quando nenhum bootcamp passa nos filtros:

```text
📍 Sem novidades por enquanto. Varredura concluída hoje: nenhuma oportunidade nova passou nos filtros.
```

