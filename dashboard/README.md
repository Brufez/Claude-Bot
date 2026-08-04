# Dashboard (Vercel) — próxima etapa

Esta pasta vai conter o painel web (Next.js) que lê os dados do Supabase e mostra:

- Histórico de operações (a partir da tabela `trades`)
- Saldo e evolução da banca ao longo do tempo
- Estatísticas: win rate, profit factor, retorno mensal realizado vs. validado no backtest
- Status atual do bot (posição aberta, cooldown, etc.)

Ainda não foi construído — é o próximo passo depois de:
1. Subir este repositório pro GitHub ✅ (estamos aqui)
2. Criar o projeto no Supabase e aplicar o `supabase/schema.sql`
3. Configurar o bot para escrever no Supabase (variáveis `SUPABASE_URL` / `SUPABASE_KEY`)
4. Construir e implantar este dashboard na Vercel, lendo do Supabase (usando a chave `anon`,
   nunca a `service_role`)
