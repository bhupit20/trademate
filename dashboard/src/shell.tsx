import { useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";

import { useAuth } from "./auth";
import { useBot } from "./bot";
import { Dialog, Icon, Mark, ModeBadge } from "./components";
import { pauseEngine, resumeEngine, stopAll, useEnginePanel } from "./controls";
import { isLive, normalizeState, titleCase } from "./format";
import { MarketSwitch, useMarket } from "./market";
import type { Trade } from "./types";

export interface PageControls {
  askStop: () => void;
  askKill: () => void;
  askExit: (trade: Trade) => void;
}

interface NavItem {
  to: string;
  label: string;
  icon: string;
  children?: { to: string; label: string }[];
}

const NAV: NavItem[] = [
  { to: "/", label: "Dashboard", icon: "dashboard" },
  { to: "/assets", label: "Assets", icon: "assets", children: [{ to: "/assets", label: "Balances" }] },
  { to: "/positions", label: "Positions", icon: "positions" },
  {
    to: "/orders",
    label: "Orders",
    icon: "orders",
    children: [
      { to: "/orders", label: "Open orders" },
      { to: "/history", label: "Trade history" },
    ],
  },
  { to: "/markets", label: "Markets", icon: "markets" },
  { to: "/risk", label: "Risk", icon: "risk" },
  { to: "/signals", label: "Signals", icon: "signals" },
];

function EngineButtons({
  label,
  view,
  busy,
  onPause,
  onResume,
}: {
  label: string;
  view: { state: string; signedIn: boolean };
  busy: boolean;
  onPause: () => void;
  onResume: () => void;
}) {
  const running = view.state === "running";
  return (
    <div className="engine-toggle" aria-label={`${label} controls`}>
      <strong>{label}</strong>
      <button type="button" className="btn-line" disabled={busy || !view.signedIn || !running} onClick={onPause}>
        Pause
      </button>
      <button type="button" className="btn-line" disabled={busy || !view.signedIn || running} onClick={onResume}>
        Resume
      </button>
    </div>
  );
}

function SideItem({ item }: { item: NavItem }) {
  const location = useLocation();
  const navigate = useNavigate();
  const childActive = item.children?.some((child) => location.pathname === child.to) ?? false;
  const [open, setOpen] = useState(false);
  const expanded = open || childActive;
  const active = item.to === "/" ? location.pathname === "/" : location.pathname === item.to || childActive;
  return (
    <div className="side-group">
      <div className={active ? "side-row active" : "side-row"}>
        <button
          type="button"
          className="side-link"
          onClick={() => {
            navigate(item.to);
            if (item.children) setOpen(true);
          }}
        >
          <Icon name={item.icon} />
          <span>{item.label}</span>
        </button>
        {item.children ? (
          <button
            type="button"
            className={expanded ? "chevron open" : "chevron"}
            aria-label={expanded ? `Collapse ${item.label}` : `Expand ${item.label}`}
            onClick={() => setOpen((value) => !value)}
          >
            <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
              <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
            </svg>
          </button>
        ) : null}
      </div>
      {item.children && expanded ? (
        <div className="side-children">
          {item.children.map((child) => (
            <NavLink
              key={child.label}
              to={child.to}
              end
              className={({ isActive }) => (isActive ? "side-child active" : "side-child")}
            >
              {child.label}
            </NavLink>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function Shell() {
  const { logout } = useAuth();
  const { market } = useMarket();
  const bot = useBot();
  const snapshot = bot.snapshot;
  const live = isLive(snapshot?.config?.dry_run, snapshot?.risk?.dry_run);
  const state = normalizeState(snapshot?.config?.state);
  const [pending, setPending] = useState<null | { kind: "stop" } | { kind: "stopall" } | { kind: "exit"; trade: Trade }>(null);
  const engines = useEnginePanel();
  const stateLabel =
    state === "running" ? "Running" : state === "paused" ? "Paused" : state === "stopped" ? "Stopped" : "Connecting";

  const controls: PageControls = {
    askStop: () => setPending({ kind: "stop" }),
    askKill: () => setPending({ kind: "stopall" }),
    askExit: (trade) => setPending({ kind: "exit", trade }),
  };

  return (
    <div className="app" data-market={market}>
      <header className="topnav">
        <div className="topnav-left">
          <NavLink to="/" className="brand" end>
            <Mark />
            <span>TradeMate</span>
          </NavLink>
          <MarketSwitch />
          <nav className="top-links">
            <NavLink to="/" end className={({ isActive }) => (isActive ? "top-link active" : "top-link")}>
              Dashboard
            </NavLink>
            <NavLink to="/markets" className={({ isActive }) => (isActive ? "top-link active" : "top-link")}>
              Markets
            </NavLink>
            <NavLink to="/positions" className={({ isActive }) => (isActive ? "top-link active" : "top-link")}>
              Positions
            </NavLink>
            <NavLink to="/risk" className={({ isActive }) => (isActive ? "top-link active" : "top-link")}>
              Risk
            </NavLink>
            <NavLink to="/signals" className={({ isActive }) => (isActive ? "top-link active" : "top-link")}>
              Signals
            </NavLink>
          </nav>
        </div>
        <div className="topnav-right">
          {market === "stocks" ? (
            <span className={`mkt mkt-${snapshot?.config?.market_status || "closed"}`}>
              {snapshot?.config?.market_label || "Market closed"}
            </span>
          ) : null}
          <ModeBadge live={live} />
          <span className={`state-pill state-${state}`}>{stateLabel}</span>
          <EngineButtons
            label="Crypto"
            view={engines.crypto}
            busy={engines.busy}
            onPause={() => void engines.run(() => pauseEngine("crypto"))}
            onResume={() => void engines.run(() => resumeEngine("crypto"))}
          />
          <EngineButtons
            label="Stocks"
            view={engines.stocks}
            busy={engines.busy}
            onPause={() => void engines.run(() => pauseEngine("stocks"))}
            onResume={() => void engines.run(() => resumeEngine("stocks"))}
          />
          <button type="button" className="btn-stopall" disabled={engines.busy} onClick={controls.askKill}>
            Stop all
          </button>
          <button type="button" className="btn-line" onClick={logout}>
            Sign out
          </button>
        </div>
      </header>
      <div className="frame">
        <aside className="sidebar">
          <nav>
            {NAV.map((item) => (
              <SideItem key={item.label} item={item} />
            ))}
          </nav>
        </aside>
        <main className="main">
          {snapshot?.config?.account_message ? (
            <div className="banner warn" role="status">
              {snapshot.config.account_message}
            </div>
          ) : null}
          {engines.notice ? (
            <div className="banner warn" role="status">
              <span>{engines.notice}</span>
              <button type="button" onClick={() => engines.setNotice(null)}>
                Dismiss
              </button>
            </div>
          ) : null}
          {bot.actionError ? (
            <div className="banner" role="alert">
              <span>{bot.actionError}</span>
              <button type="button" onClick={bot.clearActionError}>
                Dismiss
              </button>
            </div>
          ) : null}
          {snapshot?.errors.length ? <div className="banner warn">{snapshot.errors[0]}</div> : null}
          <Outlet context={controls} />
          <footer className="page-foot">
            {market === "stocks"
              ? `Upstox · NSE cash · ${snapshot?.config?.market_label || "Market closed"} · ${live ? "Live orders can be sent" : "Paper mode — no real orders"}`
              : `${titleCase(snapshot?.config?.exchange)} · ${snapshot?.config?.timeframe || "—"} · ${live ? "Live orders can be sent" : "Paper mode — no real orders"}`}
          </footer>
        </main>
      </div>
      {pending?.kind === "stop" ? (
        <Dialog
          title="Stop the bot?"
          confirmLabel="Stop"
          danger
          busy={bot.busy}
          onClose={() => setPending(null)}
          onConfirm={() => {
            void bot.stop().finally(() => setPending(null));
          }}
        >
          <p>Open positions stay on the book and are not managed until you start again.</p>
        </Dialog>
      ) : null}
      {pending?.kind === "stopall" ? (
        <Dialog
          title="Stop all?"
          confirmLabel="Stop all"
          danger
          busy={engines.busy}
          onClose={() => setPending(null)}
          onConfirm={() => {
            void engines.run(() => stopAll()).finally(() => setPending(null));
          }}
        >
          <p>
            This flattens every open paper or live position on crypto and on stocks, then stops both engines. A market
            that is closed reports that instead of inventing a fill.
          </p>
        </Dialog>
      ) : null}
      {pending?.kind === "exit" ? (
        <Dialog
          title={`Exit ${pending.trade.pair}?`}
          confirmLabel="Exit position"
          danger
          busy={bot.busy}
          onClose={() => setPending(null)}
          onConfirm={() => {
            const id = pending.trade.trade_id;
            void bot.forceExit(id).finally(() => setPending(null));
          }}
        >
          <p>This sends a market order to close the position. It does not wait for the target.</p>
        </Dialog>
      ) : null}
    </div>
  );
}
