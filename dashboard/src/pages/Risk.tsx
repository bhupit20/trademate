import { useBot } from "../bot";
import { Empty } from "../components";
import { formatNumber, formatSignedPct } from "../format";
import { useMarket } from "../market";
import type { RiskSnapshot } from "../types";

function Meter({
  label,
  value,
  detail,
  ratio,
}: {
  label: string;
  value: string;
  detail: string;
  ratio: number | null;
}) {
  const width = ratio == null ? 0 : Math.max(0, Math.min(1, ratio)) * 100;
  const hot = ratio != null && ratio >= 0.85;
  return (
    <article className="meter-card">
      <div className="meter-top">
        <span>{label}</span>
        <strong>{value}</strong>
      </div>
      <div className="meter-track">
        <div className={hot ? "meter-fill hot" : "meter-fill"} style={{ width: `${width}%` }} />
      </div>
      <p>{detail}</p>
    </article>
  );
}

function lossRatio(current: number | null, limit: number | null): number | null {
  if (current == null || limit == null || limit <= 0) return null;
  return Math.max(0, current) / limit;
}

function meters(risk: RiskSnapshot, stake: string) {
  const equity = risk.sizing_equity ?? risk.equity;
  const capPct = risk.max_deployed_pct;
  const room = equity != null && capPct != null ? equity * capPct : null;
  const deployedRatio = room != null && room > 0 ? risk.deployed / room : null;
  return [
    {
      label: "Capital deployed",
      value: room == null ? "—" : `${formatNumber(risk.deployed, 2, stake)} / ${formatNumber(room, 2, stake)} ${stake}`,
      detail: capPct == null ? "Deployment cap is not set." : `Cap is ${formatSignedPct(capPct).replace("+", "")} of sizing equity.`,
      ratio: deployedRatio,
    },
    {
      label: "Daily loss",
      value:
        risk.daily_loss_pct == null || risk.daily_loss_limit_pct == null
          ? "Waiting for first loop"
          : `${formatSignedPct(Math.max(0, risk.daily_loss_pct))} / ${formatSignedPct(risk.daily_loss_limit_pct).replace("+", "")}`,
      detail:
        risk.daily_loss_pct != null && risk.daily_loss_pct < 0
          ? `Up ${formatSignedPct(Math.abs(risk.daily_loss_pct))} versus the day baseline.`
          : "Measured against start-of-day equity, UTC.",
      ratio: lossRatio(risk.daily_loss_pct, risk.daily_loss_limit_pct),
    },
    {
      label: "Weekly loss",
      value:
        risk.weekly_loss_pct == null || risk.weekly_loss_limit_pct == null
          ? "Waiting for first loop"
          : `${formatSignedPct(Math.max(0, risk.weekly_loss_pct))} / ${formatSignedPct(risk.weekly_loss_limit_pct).replace("+", "")}`,
      detail: "A weekly halt lasts until the next UTC week.",
      ratio: lossRatio(risk.weekly_loss_pct, risk.weekly_loss_limit_pct),
    },
    {
      label: "Open positions",
      value:
        risk.max_open_positions == null ? String(risk.open_positions) : `${risk.open_positions} / ${risk.max_open_positions}`,
      detail: "New entries stop at the cap. Adding to an open pair is blocked.",
      ratio: risk.max_open_positions ? risk.open_positions / risk.max_open_positions : null,
    },
  ];
}

export function Risk() {
  const { snapshot } = useBot();
  const { market } = useMarket();
  const risk = snapshot?.risk ?? null;
  const stake = risk?.stake_currency || snapshot?.balance?.stake || snapshot?.config?.stake_currency || (market === "stocks" ? "INR" : "USDT");

  if (market === "stocks" && !snapshot?.config && !risk) {
    return (
      <div className="page">
        <h1 className="page-title">Risk</h1>
        <section className="card">
          <Empty
            title="Stock engine is not running"
            body="Start it with trademate-cli stocks paper. The same 50% cap, 2% daily halt, 4% weekly halt, and 0.5% per trade apply in INR."
          />
        </section>
      </div>
    );
  }

  if (snapshot?.riskMissing) {
    return (
      <div className="page">
        <h1 className="page-title">Risk</h1>
        <section className="card">
          <Empty
            title="Risk status is not published"
            body={
              snapshot?.config?.stake_currency === "INR"
                ? "Start the stock engine with trademate-cli stocks paper so this panel can read the Risk Engine."
                : "Restart the bot with trademate-cli so the risk route is loaded. Limits stay in the config until then."
            }
          />
        </section>
      </div>
    );
  }

  if (!risk || !risk.active) {
    return (
      <div className="page">
        <h1 className="page-title">Risk</h1>
        <section className="card">
          <Empty title="Risk Engine is not configured" body={risk?.error || "The bot config has no trademate_risk block."} />
        </section>
      </div>
    );
  }

  return (
    <div className="page">
      <h1 className="page-title">Risk</h1>
      {risk.halted ? (
        <section className="card halt-card">
          <strong>Trading halted</strong>
          <p>{risk.halt_reason || "A loss limit is latched. New entries are blocked."}</p>
        </section>
      ) : null}
      {!risk.state_found ? (
        <p className="hint">Loss baselines appear after the bot finishes its first loop. The caps below are the configured rules.</p>
      ) : null}
      <div className="meter-grid">
        {meters(risk, stake).map((meter) => (
          <Meter key={meter.label} {...meter} />
        ))}
      </div>
      <section className="card rules">
        <h2>Rules in force</h2>
        <div className="rules-grid">
          {[
            ["Capital at work", risk.max_deployed_pct == null ? "—" : formatSignedPct(risk.max_deployed_pct).replace("+", "")],
            ["Per asset", risk.max_asset_exposure_pct == null ? "—" : formatSignedPct(risk.max_asset_exposure_pct).replace("+", "")],
            ["Risk per trade", risk.risk_per_trade_pct == null ? "—" : formatSignedPct(risk.risk_per_trade_pct).replace("+", "")],
            ["Minimum reward : risk", risk.min_reward_risk == null ? "—" : `1 : ${risk.min_reward_risk}`],
            ["Daily budget left", risk.remaining_daily_budget == null ? "—" : `${formatNumber(risk.remaining_daily_budget, 2, stake)} ${stake}`],
            ["Capital cap", risk.max_capital_quote == null ? "Not set" : `${formatNumber(risk.max_capital_quote, 2, stake)} ${stake}`],
            ["Day baseline", risk.day_key || "—"],
            ["Week baseline", risk.week_key || "—"],
          ].map(([label, value]) => (
            <div className="rule" key={label}>
              <span>{label}</span>
              <strong>{value}</strong>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
