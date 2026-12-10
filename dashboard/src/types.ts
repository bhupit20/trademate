export interface ShowConfig {
  dry_run?: boolean;
  state?: string;
  stake_currency?: string;
  bot_name?: string;
  strategy?: string;
  exchange?: string;
  timeframe?: string;
  max_open_trades?: number;
  runmode?: string;
  available_capital?: number | null;
  market_status?: string;
  market_label?: string;
  market_data?: string;
  placeholder_strategy?: boolean;
  account_message?: string | null;
  product?: string;
}

export interface BalanceCurrency {
  currency: string;
  free: number;
  balance: number;
  used: number;
  est_stake: number;
  stake?: string;
}

export interface Balance {
  currencies: BalanceCurrency[];
  total: number;
  stake: string;
  value?: number;
  symbol?: string;
  note?: string;
  starting_capital?: number;
}

export interface Order {
  pair?: string;
  order_id?: string;
  status?: string;
  amount?: number;
  filled?: number | null;
  remaining?: number | null;
  safe_price?: number;
  price?: number;
  ft_order_side?: string;
  order_type?: string;
  is_open?: boolean;
  order_date?: string | null;
  ft_is_entry?: boolean;
}

export interface Trade {
  trade_id: number;
  pair: string;
  is_open?: boolean;
  amount?: number;
  stake_amount?: number;
  open_rate?: number;
  close_rate?: number | null;
  current_rate?: number;
  profit_ratio?: number | null;
  profit_pct?: number | null;
  profit_abs?: number | null;
  open_date?: string;
  close_date?: string | null;
  exit_reason?: string | null;
  stop_loss_abs?: number | null;
  product?: string;
  orders?: Order[];
  is_short?: boolean;
}

export interface DailyRow {
  date: string;
  abs_profit: number;
  rel_profit: number;
  trade_count: number;
  starting_balance?: number;
}

export interface Daily {
  data: DailyRow[];
  stake_currency?: string;
  fiat_display_currency?: string;
}

export interface Whitelist {
  whitelist: string[];
}

export interface RiskSnapshot {
  active: boolean;
  state_found: boolean;
  halted: boolean;
  halt_reason: string;
  bot_state?: string | null;
  equity: number | null;
  sizing_equity: number | null;
  day_start_equity: number | null;
  week_start_equity: number | null;
  daily_loss_pct: number | null;
  weekly_loss_pct: number | null;
  daily_loss_limit_pct: number | null;
  weekly_loss_limit_pct: number | null;
  deployed: number;
  deployed_pct: number | null;
  max_deployed_pct: number | null;
  open_positions: number;
  max_open_positions: number | null;
  max_asset_exposure_pct: number | null;
  risk_per_trade_pct: number | null;
  min_reward_risk: number | null;
  remaining_daily_budget: number | null;
  max_capital_quote: number | null;
  day_key?: string | null;
  week_key?: string | null;
  dry_run?: boolean;
  stake_currency?: string | null;
  error?: string | null;
}

export interface Candle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface Quote {
  pair: string;
  base: string;
  quote: string;
  price: number | null;
  change: number | null;
}

export interface PnlReport {
  currency: string;
  gross: number;
  fees: number;
  slippage: number;
  tax_estimate: number;
  tds_estimate: number;
  net: number;
  tax_label: string;
  disclaimer: string;
  fees_label: string;
  trades: number;
  unrealized_gross?: number;
  dry_run?: boolean;
}

export interface BotSnapshot {
  config: ShowConfig | null;
  balance: Balance | null;
  positions: Trade[];
  trades: Trade[];
  daily: Daily | null;
  whitelist: string[] | null;
  risk: RiskSnapshot | null;
  riskMissing: boolean;
  errors: string[];
  orders?: Order[];
  pnl: PnlReport | null;
}
