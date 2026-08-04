-- =========================================================
-- Schema do Supabase para o Bot BTC/USDT — Suporte em EMA
-- =========================================================
-- Como aplicar: Supabase Dashboard -> SQL Editor -> colar este arquivo -> Run
-- (ou via Supabase CLI: supabase db push)

create table if not exists trades (
    id                bigserial primary key,
    trade_id          integer not null,
    evento            text not null check (evento in ('ENTRADA', 'SAIDA')),
    timestamp_iso     timestamptz not null,
    data              date,
    hora              time,
    direcao           text,
    motivo            text,
    ema21             numeric,
    ema200            numeric,
    atr14             numeric,
    banda_inferior    numeric,
    banda_superior    numeric,
    preco_esperado    numeric,
    preco_executado   numeric,
    diferenca_pct     numeric,
    qty_btc           numeric,
    notional_usdt     numeric,
    margem_usdt       numeric,
    alavancagem       numeric,
    banca_antes_usdt  numeric,
    banca_depois_usdt numeric,
    risco_alvo_pct    numeric,
    risco_alvo_usdt   numeric,
    stop_definido     numeric,
    candles_mantidos  integer,
    pnl_pct           numeric,
    pnl_usdt          numeric,
    taxa_okx          text,
    cooldown_ate      timestamptz,
    order_id_okx      text,
    status            text,
    observacoes       text,
    created_at        timestamptz not null default now()
);

-- Índices para consultas comuns do dashboard (histórico por data, busca por trade)
create index if not exists idx_trades_trade_id on trades (trade_id);
create index if not exists idx_trades_timestamp on trades (timestamp_iso desc);
create index if not exists idx_trades_evento on trades (evento);

-- Row Level Security: habilitada por padrão no Supabase.
-- O bot escreve usando a service_role key (ignora RLS, é de confiança).
-- O dashboard (Vercel) deve ler usando a anon key, com uma policy de leitura pública
-- (ajuste conforme necessidade de privacidade — por padrão, deixamos leitura aberta
-- porque este é um painel interno, não uma aplicação com múltiplos usuários).
alter table trades enable row level security;

create policy "Permitir leitura publica de trades"
    on trades for select
    using (true);

-- Nenhuma policy de INSERT/UPDATE/DELETE para o público — só a service_role key
-- (usada pelo bot no backend) pode escrever, o que já ignora RLS por padrão.


-- =========================================================
-- Tabela opcional: snapshot do estado do bot (complementar ao bot_state.json local)
-- =========================================================
create table if not exists bot_state (
    id                bigint primary key default 1,
    position_open     boolean not null default false,
    position          jsonb,
    blocked_until_ts  timestamptz,
    last_candle_ts    timestamptz,
    trade_counter     integer not null default 0,
    updated_at        timestamptz not null default now(),
    constraint single_row check (id = 1)
);

alter table bot_state enable row level security;

create policy "Permitir leitura publica do estado"
    on bot_state for select
    using (true);
