# Bot BTC/USDT — Suporte em EMA (4h)

Bot de trading automatizado para BTC/USDT (futuros perpétuos, OKX), validado com backtesting
rigoroso sobre 5+ anos de dados históricos (2021-2026). Documentação técnica completa em
[`docs/Bot_BTC_Documentacao_Tecnica.docx`](docs/Bot_BTC_Documentacao_Tecnica.docx).

## Resultado validado

Retorno mensal composto de **~3,35%**, fora da amostra (2022-2026), drawdown máximo histórico
de **35%**, usando 1% de risco da banca por operação. Ver a documentação técnica completa para
metodologia de validação (walk-forward, sem look-ahead) e a lista completa do que foi testado
e descartado ao longo do desenvolvimento.

> Nenhum resultado histórico garante desempenho futuro. Leia a Seção 6 (Riscos e Avisos) da
> documentação técnica antes de usar capital real.

## Estrutura do repositório

```
.
├── bot/                    # O bot em si (Python) — processo contínuo, roda 24/7
│   ├── bot.py
│   └── requirements.txt
├── supabase/
│   └── schema.sql          # Schema do banco de dados (tabela de trades + estado)
├── dashboard/               # Painel web (Next.js) — hospedado na Vercel
├── docs/
│   └── Bot_BTC_Documentacao_Tecnica.docx
├── .env.example             # Template de credenciais (copie para .env, nunca commite o .env)
└── .gitignore
```

## Arquitetura

Este projeto usa três plataformas com papéis bem separados — **importante entender isso antes
de mexer**:

| Plataforma | Papel | Por quê |
|---|---|---|
| **GitHub** | Guarda o código | Versionamento, histórico, colaboração |
| **Supabase** | Banco de dados na nuvem | O bot grava cada operação lá; o dashboard lê de lá |
| **Vercel** | Hospeda o dashboard (frontend) | Painel web para acompanhar o histórico |
| *(seu servidor / VPS)* | Roda o bot em si | **Vercel não hospeda processos contínuos** — o bot precisa de um lugar sempre ligado (sua máquina, uma VPS, Railway, Render, etc.) |

O bot escreve cada operação em **dois lugares**: um arquivo `trades_log.csv` local (fonte de
verdade robusta, nunca depende de rede externa) e, se configurado, também na tabela `trades`
do Supabase (para o dashboard conseguir ler em tempo real). Se as credenciais do Supabase não
forem configuradas, o bot funciona normalmente só com o CSV.

## Como rodar o bot

```bash
cd bot
pip install -r requirements.txt
cp ../.env.example ../.env   # preencha com suas credenciais
python bot.py
```

Veja a Seção 7 da documentação técnica para o passo a passo completo, incluindo configuração
de variáveis de ambiente no Windows/PowerShell e o checklist de validação em Demo Trading.

## Status do projeto

- [x] Estratégia validada (backtesting + walk-forward)
- [x] Bot funcional com integração OKX (Demo Trading)
- [x] Log estruturado de operações (CSV + Supabase)
- [ ] Dashboard web (Vercel) — em desenvolvimento
- [ ] Validação em Demo Trading (15-20 operações)
- [ ] Produção com capital real
