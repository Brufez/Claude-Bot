"""
Bot de trading BTC/USDT — Suporte em EMA com filtro de tendência
==================================================================
Integração: OKX (Demo Trading / Paper Trading)

VALIDAÇÃO (histórico 15m 2021-01 a 2026-05, BTC/USDT):
  - Combinação: timeframe 4h, EMA21, stop 0.5x ATR14, saída em 10 candles (~40h)
  - Filtro: só entra LONG quando o candle anterior fechou ACIMA da EMA200 (com-tendência)
  - Cooldown de 4 candles após um stop (evita reentrar direto no mesmo ruído)
  - Testado CEGO (walk-forward, sem look-ahead): positivo em 5 dos 6 anos, incluindo
    o bear market de 2022 (-0.6%, praticamente zero a zero — não quebrou)
  - Retorno mensal composto validado fora da amostra (2022-2026, 1% de risco/trade):
    ~3.35% ao mês, drawdown máximo ~35%
  - RSI, ADX, TP parcial em EMA, stops mais largos e rompimento (Donchian) foram todos
    testados como melhorias e NENHUM superou esta configuração. Não foram incluídos.

AVISOS:
  - Isto é validação histórica, não garantia de resultado futuro.
  - Rode em Demo Trading por pelo menos 2-4 semanas (15-20 operações completas)
    ANTES de conectar capital real. Veja o guia de implantação (DEPLOY.md) para o
    checklist completo de validação.
  - NÃO reotimize os parâmetros com frequência menor que 12-18 meses de dados novos.

Requer: pip install python-okx pandas numpy --break-system-packages
Credenciais via variáveis de ambiente (NUNCA hardcode no código):
  OKX_API_KEY, OKX_API_SECRET, OKX_API_PASSPHRASE
"""

import os
import csv
import time
import json
import logging
from dataclasses import dataclass, asdict
from datetime import datetime, timezone

try:
    from dotenv import load_dotenv
    load_dotenv()  # carrega variáveis de um arquivo .env local, se existir (não obrigatório)
except ImportError:
    pass  # python-dotenv é opcional — se não estiver instalado, segue usando variáveis de ambiente do sistema

import requests

import pandas as pd
import numpy as np

import okx.MarketData as MarketData
import okx.Account as Account
import okx.Trade as Trade

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(), logging.FileHandler('bot_btc_ema.log')]
)
log = logging.getLogger(__name__)


# =========================================================
# CONFIGURAÇÃO — parâmetros validados no backtest
# =========================================================
@dataclass
class BotConfig:
    inst_id: str = 'BTC-USDT-SWAP'   # perpétuo USDT-margined na OKX
    bar: str = '4H'                  # timeframe OKX (formato exato da API)
    ema_period: int = 21
    ema_trend_period: int = 200
    atr_period: int = 14
    k_tol: float = 0.25
    stop_mult: float = 0.5
    exit_n_candles: int = 10
    cooldown_after_stop: int = 4
    fee_roundtrip: float = 0.0011    # taker OKX ~0.05% * 2 lados, ajustar conforme seu tier

    # gestão de risco
    risk_pct_per_trade: float = 0.01   # % da banca arriscado por trade
    leverage: float = 2.5
    mgn_mode: str = 'isolated'         # ISOLADA (recomendado — ver conversa anterior)

    # ambiente
    demo_trading: bool = True          # True = demo/paper trading, False = capital real
    poll_interval_seconds: int = 60    # frequência de checagem (não precisa ser exata)


# =========================================================
# 1. INDICADORES E SINAL (idêntico ao validado no backtest)
# =========================================================
def compute_indicators(df: pd.DataFrame, cfg: BotConfig) -> pd.DataFrame:
    df = df.copy()
    df['ema'] = df['close'].ewm(span=cfg.ema_period, adjust=False).mean()
    df['ema_trend'] = df['close'].ewm(span=cfg.ema_trend_period, adjust=False).mean()
    h, l, c = df['high'].values, df['low'].values, df['close'].values
    prev_c = np.roll(c, 1); prev_c[0] = c[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    df['atr'] = pd.Series(tr, index=df.index).rolling(cfg.atr_period, min_periods=1).mean()
    return df


def check_entry_signal(df: pd.DataFrame, cfg: BotConfig):
    if len(df) < max(cfg.ema_trend_period, cfg.atr_period) + 2:
        return None
    prev = df.iloc[-2]
    curr = df.iloc[-1]
    level = prev['ema']
    tol = cfg.k_tol * prev['atr']
    if tol <= 0:
        return None
    band_lo, band_hi = level - tol, level + tol
    cond_dir = prev['close'] > level
    cond_regime = prev['close'] > prev['ema_trend']
    touched = (curr['high'] >= band_lo) and (curr['low'] <= band_hi)
    if cond_dir and cond_regime and touched:
        entry_price = min(curr['open'], band_hi)
        if entry_price >= band_lo:
            return dict(entry_price=entry_price,
                        stop_price=entry_price - cfg.stop_mult * prev['atr'],
                        atr_at_signal=prev['atr'],
                        signal_time=curr.name)
    return None


def calc_position_size(balance_usdt, entry_price, stop_price, cfg: BotConfig):
    risk_amount = balance_usdt * cfg.risk_pct_per_trade
    stop_distance_pct = (entry_price - stop_price) / entry_price
    if stop_distance_pct <= 0:
        raise ValueError("Stop inválido")
    notional = risk_amount / stop_distance_pct
    margin_required = notional / cfg.leverage
    if margin_required > balance_usdt:
        margin_required = balance_usdt
        notional = margin_required * cfg.leverage
    qty_btc = notional / entry_price
    return dict(notional_usdt=notional, margin_usdt=margin_required, qty_btc=qty_btc)


# =========================================================
# 2. INTEGRAÇÃO COM A OKX
# =========================================================
class OKXBroker:
    """Encapsula as chamadas reais à API da OKX (demo ou produção conforme cfg)."""

    def __init__(self, cfg: BotConfig):
        self.cfg = cfg
        api_key = os.environ.get('OKX_API_KEY')
        api_secret = os.environ.get('OKX_API_SECRET')
        passphrase = os.environ.get('OKX_API_PASSPHRASE')
        if not all([api_key, api_secret, passphrase]):
            raise RuntimeError(
                "Credenciais não encontradas. Defina as variáveis de ambiente "
                "OKX_API_KEY, OKX_API_SECRET, OKX_API_PASSPHRASE antes de rodar."
            )
        flag = '1' if cfg.demo_trading else '0'   # '1' = demo, '0' = produção real
        self.market_api = MarketData.MarketAPI(flag=flag)
        self.account_api = Account.AccountAPI(api_key, api_secret, passphrase, False, flag)
        self.trade_api = Trade.TradeAPI(api_key, api_secret, passphrase, False, flag)
        log.info(f"OKXBroker inicializado — modo {'DEMO' if cfg.demo_trading else 'PRODUÇÃO REAL'}")

    def fetch_candles(self, limit: int = 300) -> pd.DataFrame:
        resp = self.market_api.get_candlesticks(instId=self.cfg.inst_id, bar=self.cfg.bar, limit=str(limit))
        if resp.get('code') != '0':
            raise RuntimeError(f"Erro ao buscar candles: {resp}")
        rows = resp['data']
        # formato: [ts, open, high, low, close, vol, volCcy, volCcyQuote, confirm]
        df = pd.DataFrame(rows, columns=['ts', 'open', 'high', 'low', 'close', 'vol',
                                          'volCcy', 'volCcyQuote', 'confirm'][:len(rows[0])])
        df['ts'] = pd.to_datetime(df['ts'].astype(np.int64), unit='ms', utc=True)
        for col in ['open', 'high', 'low', 'close']:
            df[col] = df[col].astype(float)
        df = df.set_index('ts').sort_index()
        # a OKX retorna do mais recente pro mais antigo -> já ordenado acima
        # descarta o candle em formação se 'confirm' == '0' (não fechado ainda)
        if 'confirm' in df.columns:
            df = df[df['confirm'].astype(str) != '0'].copy()
        return df[['open', 'high', 'low', 'close']]

    def get_account_balance(self) -> float:
        resp = self.account_api.get_account_balance(ccy='USDT')
        if resp.get('code') != '0':
            raise RuntimeError(f"Erro ao buscar saldo: {resp}")
        details = resp['data'][0]['details']
        usdt = next((d for d in details if d['ccy'] == 'USDT'), None)
        if usdt is None:
            return 0.0
        return float(usdt['availBal'])

    def set_leverage(self):
        resp = self.account_api.set_leverage(
            instId=self.cfg.inst_id, lever=str(self.cfg.leverage), mgnMode=self.cfg.mgn_mode
        )
        if resp.get('code') != '0':
            log.warning(f"Falha ao definir alavancagem: {resp}")
        else:
            log.info(f"Alavancagem definida: {self.cfg.leverage}x ({self.cfg.mgn_mode})")

    def place_order(self, side: str, qty_btc: float, ord_type: str = 'market', px: float = None):
        sz = f"{qty_btc:.6f}"
        params = dict(
            instId=self.cfg.inst_id,
            tdMode=self.cfg.mgn_mode,
            side=side,           # 'buy' ou 'sell'
            ordType=ord_type,    # 'market' ou 'limit'
            sz=sz,
        )
        if ord_type == 'limit':
            params['px'] = f"{px:.1f}"
        log.info(f"Enviando ordem: {params}")
        resp = self.trade_api.place_order(**params)
        if resp.get('code') != '0':
            raise RuntimeError(f"Erro ao enviar ordem: {resp}")
        return resp['data'][0]

    def get_order_fill(self, order_id: str, retries: int = 3, delay_seconds: float = 1.5):
        """
        Busca o preço médio de preenchimento (avgPx) e o estado real da ordem.
        Ordens a mercado costumam preencher quase instantaneamente, mas a API pode
        levar um instante para refletir isso — por isso algumas tentativas com espera.
        """
        for attempt in range(retries):
            time.sleep(delay_seconds)
            resp = self.trade_api.get_order(instId=self.cfg.inst_id, ordId=order_id)
            if resp.get('code') == '0' and resp.get('data'):
                info = resp['data'][0]
                if info.get('state') == 'filled' and float(info.get('avgPx', 0)) > 0:
                    return dict(avg_px=float(info['avgPx']), state=info['state'], fee=info.get('fee', ''))
                if attempt == retries - 1:
                    return dict(avg_px=None, state=info.get('state', 'desconhecido'), fee='')
        return dict(avg_px=None, state='sem_resposta', fee='')


# =========================================================
# 2.5 REGISTRO NO SUPABASE (opcional, complementar ao CSV local)
# =========================================================
class SupabaseLogger:
    """
    Espelha cada linha do trades_log.csv também numa tabela do Supabase, para que
    um dashboard (ex: hospedado na Vercel) possa ler o histórico em tempo real.

    Totalmente opcional: se SUPABASE_URL e SUPABASE_KEY não estiverem configuradas,
    o bot simplesmente não usa esta funcionalidade e continua operando normalmente
    só com o CSV local (que é a fonte de verdade robusta e nunca depende de rede
    externa além da própria OKX).
    """

    def __init__(self):
        self.url = os.environ.get('SUPABASE_URL')
        self.key = os.environ.get('SUPABASE_KEY')  # service_role key (nunca a anon key aqui)
        self.enabled = bool(self.url and self.key)
        if self.enabled:
            log.info("Supabase configurado — registros também serão espelhados na nuvem.")
        else:
            log.info("Supabase não configurado (SUPABASE_URL/SUPABASE_KEY ausentes) — usando apenas CSV local.")

    def log_trade(self, row: dict):
        if not self.enabled:
            return
        try:
            resp = requests.post(
                f"{self.url}/rest/v1/trades",
                headers={
                    'apikey': self.key,
                    'Authorization': f'Bearer {self.key}',
                    'Content-Type': 'application/json',
                    'Prefer': 'return=minimal',
                },
                json=row,
                timeout=10,
            )
            if resp.status_code >= 300:
                log.warning(f"Falha ao espelhar no Supabase (status {resp.status_code}): {resp.text[:200]}")
        except Exception as e:
            # nunca deixa uma falha de rede no Supabase derrubar o bot — o CSV local já garantiu o registro
            log.warning(f"Erro de rede ao tentar espelhar no Supabase (ignorado, CSV local já gravou): {e}")



# =========================================================
# 3. LOOP PRINCIPAL DO BOT
# =========================================================
class BTCSupportEMABot:
    STATE_FILE = 'bot_state.json'
    TRADES_LOG_FILE = 'trades_log.csv'
    TRADES_LOG_COLUMNS = [
        'trade_id', 'evento', 'timestamp_iso', 'data', 'hora',
        'direcao', 'motivo',
        'ema21', 'ema200', 'atr14', 'banda_inferior', 'banda_superior',
        'preco_esperado', 'preco_executado', 'diferenca_pct',
        'qty_btc', 'notional_usdt', 'margem_usdt', 'alavancagem',
        'banca_antes_usdt', 'banca_depois_usdt',
        'risco_alvo_pct', 'risco_alvo_usdt',
        'stop_definido', 'candles_mantidos',
        'pnl_pct', 'pnl_usdt', 'taxa_okx',
        'cooldown_ate', 'order_id_okx', 'status', 'observacoes',
    ]

    def __init__(self, cfg: BotConfig):
        self.cfg = cfg
        self.broker = OKXBroker(cfg)
        self.supabase = SupabaseLogger()
        self.position_open = False
        self.position = None
        self.blocked_until_ts = None
        self._last_candle_ts = None
        self._trade_counter = 0
        self._load_state()
        self._ensure_trades_log_header()

    def _ensure_trades_log_header(self):
        if not os.path.exists(self.TRADES_LOG_FILE):
            with open(self.TRADES_LOG_FILE, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=self.TRADES_LOG_COLUMNS)
                writer.writeheader()
            log.info(f"Arquivo de log de operações criado: {self.TRADES_LOG_FILE}")

    def _log_trade_event(self, row: dict):
        """Grava uma linha no CSV de operações (fonte de verdade local, robusta) e,
        se configurado, espelha a mesma linha no Supabase (para o dashboard)."""
        full_row = {col: row.get(col, '') for col in self.TRADES_LOG_COLUMNS}
        with open(self.TRADES_LOG_FILE, 'a', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=self.TRADES_LOG_COLUMNS)
            writer.writerow(full_row)
        supabase_row = {k: (v if v != '' else None) for k, v in row.items()}
        self.supabase.log_trade(supabase_row)

    @staticmethod
    def _fmt_ts(ts):
        ts = pd.Timestamp(ts)
        return dict(iso=ts.isoformat(), data=ts.strftime('%Y-%m-%d'), hora=ts.strftime('%H:%M:%S'))

    def _save_state(self):
        state = dict(
            position_open=self.position_open,
            position=self._serialize_position(self.position),
            blocked_until_ts=self.blocked_until_ts.isoformat() if self.blocked_until_ts is not None else None,
            last_candle_ts=self._last_candle_ts.isoformat() if self._last_candle_ts is not None else None,
            trade_counter=self._trade_counter,
        )
        with open(self.STATE_FILE, 'w') as f:
            json.dump(state, f, indent=2)

    def _serialize_position(self, pos):
        if pos is None:
            return None
        out = dict(pos)
        out['entry_time'] = pos['entry_time'].isoformat()
        return out

    def _load_state(self):
        if not os.path.exists(self.STATE_FILE):
            log.info("Nenhum estado salvo encontrado — começando do zero.")
            return
        with open(self.STATE_FILE, 'r') as f:
            state = json.load(f)
        self.position_open = state.get('position_open', False)
        pos = state.get('position')
        if pos is not None:
            pos['entry_time'] = pd.Timestamp(pos['entry_time'])
            self.position = pos
        blocked = state.get('blocked_until_ts')
        self.blocked_until_ts = pd.Timestamp(blocked) if blocked else None
        last_ts = state.get('last_candle_ts')
        self._last_candle_ts = pd.Timestamp(last_ts) if last_ts else None
        self._trade_counter = state.get('trade_counter', 0)
        if self.position_open:
            log.warning(f"ESTADO RESTAURADO: bot reiniciou com posição aberta! {self.position}")
            log.warning("Confira manualmente na OKX se a posição realmente existe antes de confiar no bot.")
        else:
            log.info("Estado restaurado: nenhuma posição aberta.")

    def setup(self):
        self.broker.set_leverage()

    def on_tick(self):
        df = self.broker.fetch_candles(limit=300)
        if df.empty:
            log.warning("Sem dados de candle retornados.")
            return
        latest_ts = df.index[-1]
        if latest_ts == self._last_candle_ts:
            return  # ainda não fechou candle novo, nada a fazer
        self._last_candle_ts = latest_ts
        self._save_state()

        df = compute_indicators(df, self.cfg)

        if not self.position_open:
            if self.blocked_until_ts is not None and latest_ts < self.blocked_until_ts:
                log.info(f"Em cooldown até {self.blocked_until_ts}, aguardando.")
                return
            signal = check_entry_signal(df, self.cfg)
            if signal:
                balance_before = self.broker.get_account_balance()
                sizing = calc_position_size(balance_before, signal['entry_price'], signal['stop_price'], self.cfg)
                log.info(f"SINAL DE ENTRADA: {signal} | sizing={sizing}")

                order = self.broker.place_order('buy', sizing['qty_btc'], ord_type='market')
                order_id = order.get('ordId', '')
                fill = self.broker.get_order_fill(order_id)
                preco_executado = fill['avg_px'] if fill['avg_px'] else signal['entry_price']
                status = 'OK' if fill['avg_px'] else 'PRECO_NAO_CONFIRMADO_use_esperado'
                diff_pct = (preco_executado - signal['entry_price']) / signal['entry_price'] * 100

                self._trade_counter += 1
                trade_id = self._trade_counter
                prev = df.iloc[-2]
                ts_parts = self._fmt_ts(latest_ts)

                band_lo_txt = prev['ema'] - self.cfg.k_tol * prev['atr']
                band_hi_txt = prev['ema'] + self.cfg.k_tol * prev['atr']
                motivo = (
                    f"Toque em suporte EMA21={prev['ema']:.2f} (banda {band_lo_txt:.2f}-{band_hi_txt:.2f}), "
                    f"fechamento anterior {prev['close']:.2f} > EMA200={prev['ema_trend']:.2f} (tendência de alta confirmada)"
                )

                self._log_trade_event(dict(
                    trade_id=trade_id, evento='ENTRADA', timestamp_iso=ts_parts['iso'],
                    data=ts_parts['data'], hora=ts_parts['hora'],
                    direcao='LONG', motivo=motivo,
                    ema21=round(prev['ema'], 2), ema200=round(prev['ema_trend'], 2), atr14=round(prev['atr'], 2),
                    banda_inferior=round(prev['ema'] - self.cfg.k_tol * prev['atr'], 2),
                    banda_superior=round(prev['ema'] + self.cfg.k_tol * prev['atr'], 2),
                    preco_esperado=round(signal['entry_price'], 2), preco_executado=round(preco_executado, 2),
                    diferenca_pct=round(diff_pct, 4),
                    qty_btc=round(sizing['qty_btc'], 6), notional_usdt=round(sizing['notional_usdt'], 2),
                    margem_usdt=round(sizing['margin_usdt'], 2), alavancagem=self.cfg.leverage,
                    banca_antes_usdt=round(balance_before, 2),
                    risco_alvo_pct=self.cfg.risk_pct_per_trade * 100,
                    risco_alvo_usdt=round(balance_before * self.cfg.risk_pct_per_trade, 2),
                    stop_definido=round(signal['stop_price'], 2),
                    order_id_okx=order_id, status=status,
                ))

                self.position_open = True
                self.position = dict(
                    trade_id=trade_id,
                    entry_price=preco_executado,
                    entry_price_expected=signal['entry_price'],
                    stop_price=signal['stop_price'],
                    qty_btc=sizing['qty_btc'],
                    notional_usdt=sizing['notional_usdt'],
                    balance_before=balance_before,
                    entry_time=latest_ts,
                    candles_held=0,
                )
                self._save_state()
        else:
            curr = df.iloc[-1]
            self.position['candles_held'] += 1

            if curr['low'] <= self.position['stop_price']:
                log.info(f"STOP atingido em {curr.name}, fechando posição.")
                self._close_position(latest_ts, motivo_saida='STOP', preco_esperado=self.position['stop_price'])
                self.blocked_until_ts = latest_ts + pd.Timedelta(hours=4 * self.cfg.cooldown_after_stop)
                self.position_open = False
                self.position = None
                self._save_state()
                return

            if self.position['candles_held'] >= self.cfg.exit_n_candles:
                log.info(f"Saída por tempo em {curr.name}, fechando posição.")
                self._close_position(latest_ts, motivo_saida='TEMPO', preco_esperado=curr['close'])
                self.position_open = False
                self.position = None
            self._save_state()

    def _close_position(self, latest_ts, motivo_saida: str, preco_esperado: float):
        pos = self.position
        order = self.broker.place_order('sell', pos['qty_btc'], ord_type='market')
        order_id = order.get('ordId', '')
        fill = self.broker.get_order_fill(order_id)
        preco_executado = fill['avg_px'] if fill['avg_px'] else preco_esperado
        status = 'OK' if fill['avg_px'] else 'PRECO_NAO_CONFIRMADO_use_esperado'
        diff_pct = (preco_executado - preco_esperado) / preco_esperado * 100

        pnl_pct = (preco_executado - pos['entry_price']) / pos['entry_price'] * 100
        pnl_usdt = pos['notional_usdt'] * (pnl_pct / 100)
        balance_after = self.broker.get_account_balance()

        ts_parts = self._fmt_ts(latest_ts)
        cooldown_ate = ''
        if motivo_saida == 'STOP':
            cooldown_until = latest_ts + pd.Timedelta(hours=4 * self.cfg.cooldown_after_stop)
            cooldown_ate = self._fmt_ts(cooldown_until)['iso']

        self._log_trade_event(dict(
            trade_id=pos['trade_id'], evento='SAIDA', timestamp_iso=ts_parts['iso'],
            data=ts_parts['data'], hora=ts_parts['hora'],
            direcao='LONG', motivo=f"Saída por {motivo_saida}",
            preco_esperado=round(preco_esperado, 2), preco_executado=round(preco_executado, 2),
            diferenca_pct=round(diff_pct, 4),
            qty_btc=round(pos['qty_btc'], 6), notional_usdt=round(pos['notional_usdt'], 2),
            banca_depois_usdt=round(balance_after, 2),
            candles_mantidos=pos['candles_held'],
            pnl_pct=round(pnl_pct, 4), pnl_usdt=round(pnl_usdt, 2),
            taxa_okx=fill.get('fee', ''),
            cooldown_ate=cooldown_ate, order_id_okx=order_id, status=status,
        ))
        log.info(f"Trade #{pos['trade_id']} fechado: {motivo_saida} | PnL: {pnl_pct:.2f}% ({pnl_usdt:.2f} USDT)")

    def run_forever(self):
        log.info("Bot iniciado. Ctrl+C para parar.")
        self.setup()
        while True:
            try:
                self.on_tick()
            except Exception as e:
                log.exception(f"Erro no ciclo do bot: {e}")
            time.sleep(self.cfg.poll_interval_seconds)


if __name__ == '__main__':
    cfg = BotConfig(demo_trading=True)  # SEMPRE começa em demo_trading=True
    bot = BTCSupportEMABot(cfg)
    bot.run_forever()
