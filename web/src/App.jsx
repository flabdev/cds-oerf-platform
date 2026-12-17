import { useEffect, useMemo, useRef, useState } from "react";

import { ActivityFeed } from "./components/ActivityFeed.jsx";
import { StageStepper } from "./components/StageStepper.jsx";
import { StatePill } from "./components/StatePill.jsx";
import { TemperatureChart } from "./components/TemperatureChart.jsx";
import { SchemaForm } from "./components/SchemaForm.jsx";
import { socketPresenceLabel } from "./deskRefresh.js";
import { buildDesk, heroNote } from "./deskView.js";
import {
  actionNotice,
  actionRequest,
  canReviewQa,
  qaReviewRequest,
  incidentListView,
  isTerminal,
  matchesSearch,
  needsWaitingEngagement,
  sessionView,
  textField,
} from "./model.js";
import { stageProgress } from "./states.js";
import { publishDomainConfig } from "./session.js";
import { formatTenths } from "./utils/format.js";

const PENDING = {
  cancel: "Cancel requested. Waiting for the workflow.",
  confirm_transfer: "Transfer confirmation requested. Waiting for the workflow.",
  pick_option: "Option requested. Waiting for the workflow.",
  review_qa: "QA review requested. Waiting for the workflow.",
};

const ICONS = {
  thermo: (
    <>
      <path d="M10 13.6V5a2 2 0 1 1 4 0v8.6a4 4 0 1 1-4 0Z" />
      <path d="M12 9.5v6" />
    </>
  ),
  timer: (
    <>
      <circle cx="12" cy="13.5" r="7" />
      <path d="M12 13.5V10M9.5 3.5h5" />
    </>
  ),
  info: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 11v5.5" />
      <circle className="fill" cx="12" cy="7.8" r="1.1" />
    </>
  ),
  out: <path d="M14 7.5V5.5a1.5 1.5 0 0 0-1.5-1.5h-6A1.5 1.5 0 0 0 5 5.5v13A1.5 1.5 0 0 0 6.5 20h6a1.5 1.5 0 0 0 1.5-1.5v-2M10 12h10M17 9l3 3-3 3" />,
  close: <path d="M7 7l10 10M17 7 7 17" />,
  left: <path d="M14.5 6 8.5 12l6 6" />,
  right: <path d="M9.5 6l6 6-6 6" />,
};

function Icon({ name }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      {ICONS[name]}
    </svg>
  );
}

const RATIO_BAR_MAX = 1000;

function clampRatio(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) {
    return 0;
  }
  return Math.max(0, Math.min(1, n));
}

function RatioBar({ value, fillClass }) {
  return (
    <svg
      className="ratio-bar"
      viewBox={`0 0 ${RATIO_BAR_MAX} 10`}
      preserveAspectRatio="none"
      aria-hidden="true"
      focusable="false"
    >
      <rect className={fillClass} x="0" y="0" width={clampRatio(value) * RATIO_BAR_MAX} height="10" />
    </svg>
  );
}

function Meter({ allowance, size = "thin" }) {
  const unknown = allowance.ratio == null;
  return (
    <span
      className={`meter ${size} ${unknown ? "unknown" : allowance.level}`}
      aria-hidden="true"
    >
      {unknown ? null : <RatioBar value={allowance.ratio} fillClass="meter-fill" />}
    </span>
  );
}

function MeterTicks({ total }) {
  const ticks = Math.max(Math.round(Number(total) / 5), 1);
  if (!Number.isFinite(ticks) || ticks < 2) {
    return null;
  }
  return (
    <svg
      className="hero-meter-ticks"
      viewBox={`0 0 ${RATIO_BAR_MAX} 10`}
      preserveAspectRatio="none"
      aria-hidden="true"
      focusable="false"
    >
      {Array.from({ length: ticks - 1 }, (_, index) => {
        const x = ((index + 1) / ticks) * RATIO_BAR_MAX;
        return <line key={index} x1={x} x2={x} y1="0" y2="10" />;
      })}
    </svg>
  );
}

export function App({
  principal,
  incidents,
  metadata,
  domains = [],
  selectedDomain = "",
  onSelectDomain,
  drivers = [],
  onSubmit,
  onSelect,
  onSignOut,
  onRefresh,
  onDriverAssign,
  onDriverRemove,
  presence,
}) {
  const session = sessionView(principal);
  const selectedTenant = session.tenantId || "";
  const [settings, setSettings] = useState(() => metadata?.settings || {});
  const [draftText, setDraftText] = useState("");
  const [notice, setNotice] = useState(null);
  const [actionError, setActionError] = useState("");
  const [pendingAction, setPendingAction] = useState("");
  const [busy, setBusy] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  const [accountOpen, setAccountOpen] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const accountRef = useRef(null);
  const searchRef = useRef(null);
  const listRef = useRef(null);
  const closeRef = useRef(null);
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState("open");
  const [section, setSection] = useState("incidents");
  const [selectedId, setSelectedId] = useState("");
  const [choice, setChoice] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const showSettings = session.canAdmin && Boolean(metadata?.schema);
  const records = incidents;

  useEffect(() => {
    setSettings(metadata?.settings || {});
    setDraftText(JSON.stringify(metadata?.settings || {}, null, 2));
  }, [metadata]);

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    function onKey(event) {
      const tag = event.target?.tagName;
      const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
      if (event.key === "/" && !typing) {
        event.preventDefault();
        setSection("incidents");
        requestAnimationFrame(() => searchRef.current?.focus());
      }
      if (event.key === "Escape") {
        setInfoOpen(false);
        setConfirming(false);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (infoOpen) {
      closeRef.current?.focus();
    }
  }, [infoOpen]);

  useEffect(() => {
    if (!notice) {
      return undefined;
    }
    const timer = setTimeout(() => setNotice(null), 6000);
    return () => clearTimeout(timer);
  }, [notice]);

  useEffect(() => {
    if (!accountOpen) {
      return undefined;
    }
    function onPointer(event) {
      if (!accountRef.current?.contains(event.target)) {
        setAccountOpen(false);
      }
    }
    function onKey(event) {
      if (event.key === "Escape") {
        setAccountOpen(false);
      }
    }
    window.addEventListener("pointerdown", onPointer);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("pointerdown", onPointer);
      window.removeEventListener("keydown", onKey);
    };
  }, [accountOpen]);

  useEffect(() => {
    setPendingAction("");
    setActionError("");
    setConfirming(false);
    setChoice("");
  }, [selectedId]);

  const visible = useMemo(() => {
    if (!Array.isArray(records)) {
      return records;
    }
    return records.filter((item) => !item.tenant_id || item.tenant_id === selectedTenant);
  }, [records, selectedTenant]);
  const openList = incidentListView(session.state === "signed-out" ? { error: "Sign in required" } : visible);
  const list = scope === "all" ? allIncidents(visible, session) : openList;
  const rows = list.state === "ready"
    ? list.incidents.filter((item) => matchesSearch(item, query))
    : [];
  const current = rows.find((item) => item.incident_id === selectedId) || rows[0] || null;
  const view = current ? buildDesk(current, now, metadata?.desk) : null;
  const progress = current ? stageProgress(current, metadata?.desk) : null;
  const openCount = Array.isArray(visible) ? visible.filter((item) => !isTerminal(item.state)).length : 0;
  const canPick = Boolean(view?.actions.pick) && !view?.terminalLabel && !pendingAction;
  const pickable = view ? view.options.filter((option) => option.feasible).map((option) => option.id) : [];
  const picked = pickable.includes(choice) ? choice : (view?.recommendationId || "");
  const pickedName = view?.options.find((option) => option.id === picked)?.name || picked;

  const currentId = current?.incident_id || "";
  const currentState = current?.state || "";
  const selectRef = useRef(onSelect);
  selectRef.current = onSelect;
  useEffect(() => {
    if (currentId) {
      selectRef.current?.(currentId);
    }
  }, [currentId]);
  useEffect(() => {
    if (!pendingAction || !currentId) {
      return undefined;
    }
    if (pendingAction === "cancel" && isTerminal(currentState)) {
      setPendingAction("");
      return undefined;
    }
    let cancel = false;
    const timer = setTimeout(() => {
      Promise.resolve()
        .then(() => onRefresh?.(currentId))
        .catch(() => {})
        .finally(() => {
          if (!cancel) {
            setPendingAction("");
          }
        });
    }, 3000);
    return () => {
      cancel = true;
      clearTimeout(timer);
    };
  }, [pendingAction, currentId, currentState, onRefresh]);

  function say(text, tone = "ok") {
    setNotice({ text, tone, stamp: Date.now() });
  }

  function choose(item) {
    setSection("incidents");
    setSelectedId(item.incident_id);
    onSelect?.(item.incident_id);
  }

  function moveSelection(event) {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
      return;
    }
    event.preventDefault();
    const index = rows.findIndex((item) => item.incident_id === current?.incident_id);
    const step = event.key === "ArrowDown" ? 1 : -1;
    const next = rows[Math.min(Math.max(index + step, 0), rows.length - 1)];
    if (!next) {
      return;
    }
    choose(next);
    listRef.current?.querySelector(`[data-id="${next.incident_id}"]`)?.focus();
  }

  async function submit(action, optionId) {
    if (!current || isTerminal(current.state) || pendingAction) {
      return;
    }
    const engagement = typeof current.engagement_id === "string" ? current.engagement_id.trim() : "";
    if (needsWaitingEngagement(action) && !engagement) {
      setActionError(actionNotice(action, { missingEngagement: true }));
      return;
    }
    if (action === "review_qa" && !canReviewQa(session.role)) {
      return;
    }
    const actionId = globalThis.crypto?.randomUUID?.() || `${action}-${Date.now()}`;
    const request = action === "review_qa"
      ? qaReviewRequest(current.incident_id, actionId, optionId)
      : actionRequest(current.incident_id, action, optionId, actionId, engagement);
    setActionError("");
    setConfirming(false);
    setPendingAction(action);
    try {
      await onSubmit(request);
      say(queuedNote(action, action === "pick_option" ? pickedName : reviewLabel(optionId)));
    } catch (error) {
      setPendingAction("");
      setActionError(error instanceof Error ? error.message : "Action failed");
      if (error && error.status === 409) {
        onRefresh?.(current.incident_id);
      }
    }
  }

  function signOut() {
    setAccountOpen(false);
    if (onSignOut) {
      onSignOut();
      return;
    }
    const url = new URL(window.location.href);
    url.searchParams.set("signedOut", "1");
    window.location.replace(url);
  }

  async function publishSettings() {
    let draft;
    try {
      draft = JSON.parse(draftText);
    } catch {
      say("Settings must be valid JSON", "warn");
      return;
    }
    setBusy("settings");
    try {
      await publishDomainConfig(onSubmit, selectedTenant, metadata.domain, draft);
      setSettings(draft);
      say("Settings published successfully");
    } catch (error) {
      say(error instanceof Error ? error.message : "Settings could not be published", "warn");
    } finally {
      setBusy("");
    }
  }

  const shipment = textField(view?.shipmentId, textField(current?.incident_id, "this incident"));
  const initial = session.displayName.slice(0, 1).toUpperCase();
  const kpiAllowance = view?.kpis.allowance;
  const showActions = view && !pendingAction && !view.terminalLabel;
  const noActionYet = showActions && !view.actions.pick && !view.actions.confirm && !view.actions.qa;
  const showQa = showActions && view.actions.qa && canReviewQa(session.role);

  return (
    <div className={sidebarOpen ? "desk" : "desk rail-closed"}>
      <aside className="rail" id="sidebar">
        <div className="brand">
          <img className="brand-mark" src="/logo.png" alt={sidebarOpen ? "" : "OERF"} />
          {sidebarOpen ? (
            <span className="brand-name">
              OERF
              <small>{metadata?.desk?.labels?.desk || "Operations desk"}</small>
            </span>
          ) : null}
        </div>

        <nav aria-label="Desk" className="nav">
          <button
            type="button"
            className={section === "incidents" ? "nav-item active" : "nav-item"}
            aria-current={section === "incidents" ? "page" : undefined}
            title={sidebarOpen ? undefined : "Incidents"}
            onClick={() => setSection("incidents")}
          >
            <Icon name="thermo" />
            {sidebarOpen ? <span>{metadata?.desk?.labels?.product_plural || "Incidents"}</span> : <span className="sr-only">Incidents</span>}
            {sidebarOpen ? <em className="count">{openCount}</em> : null}
          </button>
          {showSettings ? (
            <button
              type="button"
              className={section === "settings" ? "nav-item active" : "nav-item"}
              aria-current={section === "settings" ? "page" : undefined}
              title={sidebarOpen ? undefined : "Settings"}
              onClick={() => setSection("settings")}
            >
              <Icon name="timer" />
              {sidebarOpen ? <span>Settings</span> : <span className="sr-only">Settings</span>}
            </button>
          ) : null}
        </nav>

        <div className="rail-foot">
          {session.state === "ready" ? (
            <div className="account" ref={accountRef}>
              <button
                type="button"
                className="profile"
                aria-haspopup="menu"
                aria-expanded={accountOpen}
                aria-controls="account-menu"
                aria-label="Account"
                onClick={() => setAccountOpen((open) => !open)}
              >
                <span className="avatar" aria-hidden="true">{initial}</span>
                {sidebarOpen ? (
                  <span className="profile-copy">
                    <strong>{session.displayName}</strong>
                    <span>Tenant {selectedTenant}</span>
                  </span>
                ) : null}
              </button>
              {accountOpen ? (
                <div id="account-menu" className="account-menu" role="menu" aria-label="Account">
                  <dl>
                    <div>
                      <dt>Signed in as</dt>
                      <dd>{session.displayName}</dd>
                    </div>
                    <div>
                      <dt>Tenant</dt>
                      <dd>
{session.tenantId || "None"}
                      </dd>
                    </div>
                    <div>
                      <dt>Role</dt>
                      <dd>{roleLabel(session.role)}</dd>
                    </div>
                  </dl>
                  <button type="button" role="menuitem" className="menu-item" onClick={signOut}>
                    <Icon name="out" />
                    Sign out
                  </button>
                </div>
              ) : null}
            </div>
          ) : (
            <div className="profile">
              <span className="avatar" aria-hidden="true">{initial}</span>
              {sidebarOpen ? (
                <span className="profile-copy">
                  <strong>{session.displayName}</strong>
                  <span>Tenant {selectedTenant}</span>
                </span>
              ) : null}
            </div>
          )}
          <div className="rail-tools">
            <button type="button" className="icon-btn" aria-label="About this desk" onClick={() => setInfoOpen(true)}>
              <Icon name="info" />
            </button>
            <button
              type="button"
              className="icon-btn"
              aria-expanded={sidebarOpen}
              aria-controls="sidebar"
              onClick={() => setSidebarOpen((open) => !open)}
            >
              <Icon name={sidebarOpen ? "left" : "right"} />
              <span className="sr-only">{sidebarOpen ? "Collapse sidebar" : "Expand sidebar"}</span>
            </button>
          </div>
        </div>
      </aside>

      <section className="queue" aria-label="Incidents">
        <header className="queue-head">
          <div className="queue-title">
            <h1>
              {metadata?.desk?.labels?.product_plural || "Incidents"}
              {list.state === "ready" ? <span className="head-count">{rows.length}</span> : null}
            </h1>
            {socketPresenceLabel(presence) ? (
              <span className={presence === "live" ? "live on" : "live"}>
                <span className="live-dot" aria-hidden="true" />
                {socketPresenceLabel(presence)}
              </span>
            ) : null}
          </div>
          <p>{scope === "all" ? `Every ${metadata?.desk?.labels?.product?.toLowerCase() || "incident"} for tenant ${selectedTenant}` : `Open ${metadata?.desk?.labels?.product_plural?.toLowerCase() || "incidents"} for tenant ${selectedTenant}`}</p>
        </header>
        <div className="filters" role="group" aria-label="Incident filter">
          <button type="button" className={scope === "open" ? "seg on" : "seg"} aria-pressed={scope === "open"} onClick={() => setScope("open")}>Open</button>
          <button type="button" className={scope === "all" ? "seg on" : "seg"} aria-pressed={scope === "all"} onClick={() => setScope("all")}>All</button>
        </div>
        <label className="search">
          <span className="sr-only">Search incidents</span>
          <input
            ref={searchRef}
            type="search"
            value={query}
            placeholder={`Search ${metadata?.desk?.labels?.product?.toLowerCase() || "shipment"} or state`}
            onChange={(event) => setQuery(event.target.value)}
          />
          <kbd aria-hidden="true">/</kbd>
        </label>

        {list.state === "loading" ? (
          <ul className="rows" aria-busy="true" aria-label="Loading incidents">
            {[0, 1, 2].map((key) => <li key={key} className="skeleton" />)}
          </ul>
        ) : null}
        {list.state === "error" ? (
          <div className="empty" role="alert">
            <strong>{list.message}</strong>
            <p>Sign out and sign in again. If it keeps happening, your account may be missing a tenant.</p>
          </div>
        ) : null}
        {list.state !== "loading" && list.state !== "error" && rows.length === 0 ? (
          <div className="empty">
            {query.trim() ? (
              <>
                <strong>Nothing matches “{query.trim()}”</strong>
                <p>Search by shipment, incident, or state.</p>
              </>
            ) : (
              <>
                <strong>{scope === "all" ? "No incidents yet" : `No open ${metadata?.desk?.labels?.product_plural?.toLowerCase() || "incidents"}`}</strong>
                <p>A new incident appears here when your domain's configured conditions are met.</p>
              </>
            )}
          </div>
        ) : null}

        {rows.length ? (
          <ul className="rows" ref={listRef} onKeyDown={moveSelection}>
            {rows.map((item) => {
              const row = buildDesk(item, now, metadata?.desk);
              const stage = stageProgress(item, metadata?.desk);
              const active = current?.incident_id === item.incident_id;
              const minutes = formatTenths(row.kpis.allowance.remaining);
              return (
                <li key={item.incident_id}>
                  <button
                    type="button"
                    data-id={item.incident_id}
                    className={active ? "row selected" : "row"}
                    aria-current={active ? "true" : undefined}
                    onClick={() => choose(item)}
                  >
                    <span className="row-top">
                      <strong>{textField(item.shipment_id, textField(item.incident_id, "?"))}</strong>
                      {textField(item.shipment_id, "") && textField(item.incident_id, "") ? (
                        <span className="row-id">{textField(item.incident_id)}</span>
                      ) : null}
                      {row.aboveLimit ? (
                        <span className="hot-dot" title="Above the limit">
                          <span className="sr-only">Above the limit</span>
                        </span>
                      ) : null}
                      {row.elapsed ? <time>{row.elapsed}</time> : null}
                    </span>
                    <span className="row-mid">
                      <StatePill state={item.state} metadata={metadata?.desk} />
                      {stage.activeLabel ? <span className="row-stage">{stage.activeLabel}</span> : null}
                      {minutes != null && !isTerminal(item.state) ? (
                        <span className={`row-min ${row.kpis.allowance.level}`}>{minutes} min left</span>
                      ) : null}
                    </span>
                    {!isTerminal(item.state) ? <Meter allowance={row.kpis.allowance} /> : null}
                  </button>
                </li>
              );
            })}
          </ul>
        ) : null}
      </section>

      <main className="detail">
          {section === "settings" && showSettings ? (
            <div className="allowance-page">
              <header className="detail-head">
                <div>
                  <p className="incident-id">Tenant {selectedTenant}</p>
                  <h2 className="shipment-id">{metadata?.pack?.title || metadata?.domain || "Settings"}</h2>
                </div>
                {domains.length > 1 && onSelectDomain ? (
                  <label className="schema-field">
                    <span>Domain</span>
                    <select
                      aria-label="Domain"
                      value={selectedDomain || metadata?.domain || ""}
                      onChange={(event) => onSelectDomain(event.target.value)}
                    >
                      {domains.map((item) => (
                        <option key={item} value={item}>
                          {item}
                        </option>
                      ))}
                    </select>
                  </label>
                ) : null}
              </header>
              <div className="detail-body">
                <section className="side-panel">
                  <SchemaForm
                    schema={metadata.schema}
                    value={settings}
                    onChange={(next) => {
                      setSettings(next);
                      setDraftText(JSON.stringify(next, null, 2));
                    }}
                  />
                  <details className="schema-raw">
                    <summary>Advanced JSON</summary>
                    <label className="schema-field">
                      <span>Configuration document</span>
                      <textarea aria-label="Configuration document" rows="12" value={draftText} onChange={(event) => setDraftText(event.target.value)} />
                    </label>
                  </details>
                  <button
                    type="button"
                    className="btn primary"
                    disabled={Boolean(busy) || !onSubmit}
                    onClick={publishSettings}
                  >
                    {busy === "settings" ? "Publishing…" : "Validate and publish"}
                  </button>
                  {showSettings ? (
                    <section className="driver-roster" aria-label="Drivers">
                      <h3>Drivers</h3>
                      <p className="driver-roster-help">
                        Masked numbers only. Assign a shipment id per row; audience drivers can be removed.
                      </p>
                      {drivers.length ? (
                        <ul className="driver-roster-list">
                          {drivers.map((row) => (
                            <li key={row.contact_id} className="driver-roster-row">
                              <div className="driver-roster-card">
                                <div className="driver-roster-head">
                                  <strong>{row.name}</strong>
                                  {row.audience === "true" ? (
                                    <span className="driver-roster-tag">Audience</span>
                                  ) : null}
                                </div>
                                <p className="driver-roster-meta">{row.number}</p>
                                <label className="driver-roster-shipment">
                                  <span>Shipment</span>
                                  <input
                                    type="text"
                                    name={`shipment-${row.contact_id}`}
                                    defaultValue={row.shipment_id || ""}
                                    key={`${row.contact_id}:${row.shipment_id}`}
                                    placeholder="PH-P01"
                                    disabled={Boolean(busy) || !onDriverAssign}
                                    onBlur={(event) => {
                                      const shipmentId = event.target.value.trim();
                                      if (!shipmentId || shipmentId === row.shipment_id || !onDriverAssign) {
                                        return;
                                      }
                                      onDriverAssign(row.contact_id, shipmentId);
                                    }}
                                  />
                                </label>
                                {row.audience === "true" && onDriverRemove ? (
                                  <button
                                    type="button"
                                    className="btn danger"
                                    disabled={Boolean(busy)}
                                    onClick={() => onDriverRemove(row.contact_id)}
                                  >
                                    Remove
                                  </button>
                                ) : null}
                              </div>
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <p className="note">No driver contacts for this tenant yet.</p>
                      )}
                    </section>
                  ) : null}
                </section>
              </div>
            </div>
          ) : null}

        {section !== "settings" && list.state === "loading" && !current ? (
          <div className="detail-body" aria-busy="true" aria-label="Loading incident">
            <div className="skeleton wide" />
            <div className="skeleton" />
            <div className="skeleton tall" />
          </div>
        ) : null}

        {section !== "settings" && current && view ? (
          <>
            <header className="detail-head">
              <div>
                <p className="incident-id">{textField(current.incident_id)}</p>
                <div className="title-line">
                  <h2 className="shipment-id">{textField(view.shipmentId, textField(current.incident_id, "?"))}</h2>
                  <StatePill state={current.state} metadata={metadata?.desk} />
                </div>
                <p className="head-meta">
                  {view.driverName ? <span>Driver {view.driverName}</span> : null}
                  {view.profileName ? <span>{view.profileName}</span> : null}
                  {view.rangeLabel ? <span>{metadata?.desk?.labels?.range || "Safe range"} {view.rangeLabel}</span> : null}
                  {view.opened ? (
                    <span>
                      Opened <time dateTime={current.opened_at} title={view.opened.title}>{view.opened.label}</time>
                    </span>
                  ) : null}
                </p>
              </div>
            </header>

            <StageStepper progress={progress} />

            <div className="detail-body">
              <div className="hero-row">
                <section className={`hero ${kpiAllowance.level}`} aria-label="Allowance left">
                  <div className="readout">
                    <span className="figure">
                      {kpiAllowance.remaining == null ? "—" : formatTenths(kpiAllowance.remaining)}
                    </span>
                    <span className="figure-label">
                      <strong>{metadata?.desk?.labels?.allowance || "Allowance"} left</strong>
                      {kpiAllowance.total != null ? (
                        <span>
                          out of {formatTenths(kpiAllowance.total)} min
                          {kpiAllowance.estimated ? ", estimated from readings" : ""}
                        </span>
                      ) : null}
                    </span>
                  </div>
                  <div
                    role="meter"
                    aria-label="Allowance left"
                    aria-valuemin={0}
                    aria-valuemax={kpiAllowance.total ?? undefined}
                    aria-valuenow={kpiAllowance.remaining ?? undefined}
                    className="hero-meter"
                    key={current.incident_id}
                  >
                    <Meter allowance={kpiAllowance} size="big" />
                    {kpiAllowance.total ? <MeterTicks total={kpiAllowance.total} /> : null}
                  </div>
                  <p className="hero-note">{heroNote(view)}</p>
                </section>

                <dl className="kpis">
                  <div className={view.kpis.temperature.hot ? "kpi hot" : "kpi"}>
                    <dt>{metadata?.desk?.labels?.temperature || "Temperature"}</dt>
                    <dd>
                      {view.kpis.temperature.value}
                      {view.kpis.temperature.hot ? <em>Outside the band</em> : null}
                    </dd>
                  </div>
                  <div className="kpi">
                    <dt>{view.kpis.above.title}</dt>
                    <dd>{view.kpis.above.value}</dd>
                  </div>
                  <div className="kpi">
                    <dt>Evidence</dt>
                    <dd>{view.kpis.evidence.value}</dd>
                  </div>
                </dl>
              </div>

              <div className="grid">
                <section className="block temps" aria-labelledby="temp-title">
                  <div className="block-head">
                    <h3 id="temp-title">{metadata?.desk?.labels?.temperature || "Temperature"}</h3>
                    {view.rangeLabel ? <p>{metadata?.desk?.labels?.range || "Safe range"} {view.rangeLabel}</p> : null}
                  </div>
                  <TemperatureChart plot={view.chart} />
                </section>

                <section className="block feed" aria-labelledby="feed-title">
                  <div className="block-head">
                    <h3 id="feed-title">Activity</h3>
                  </div>
                  <ActivityFeed items={view.feed} />
                </section>

                <section className="block options-block" aria-labelledby="options-title">
                  <div className="block-head">
                    <h3 id="options-title">Where it can go</h3>
                    <p>{canPick ? "Choose an option, then pick it below" : "Spare time against the allowance"}</p>
                  </div>
                  {view.options.length ? (
                    <div
                      className={canPick ? "options" : "options static"}
                      role={canPick ? "radiogroup" : undefined}
                      aria-labelledby="options-title"
                    >
                      {view.options.map((option) => (
                        <label key={option.id} className={optionClass(option, canPick && picked === option.id)}>
                          {canPick ? (
                            <input
                              type="radio"
                              name="facility"
                              value={option.id}
                              checked={picked === option.id}
                              disabled={!option.feasible}
                              onChange={() => setChoice(option.id)}
                            />
                          ) : null}
                          <span className="option-name">
                            {option.name}
                            {option.recommended ? <em className="badge rec">Recommended</em> : null}
                            {option.selected ? <em className="badge sel">Selected</em> : null}
                          </span>
                          <span className="option-figure">{option.etaLabel || option.projectedLabel}</span>
                          <span className="option-bar" aria-hidden="true">
                            {option.bar != null ? <RatioBar value={option.bar} fillClass="option-bar-fill" /> : null}
                          </span>
                          <span className="option-fit">
                            {option.feasible ? "Feasible" : "Infeasible"}
                            {option.spareLabel ? `, ${option.spareLabel}` : ""}
                            {option.reason ? `. ${option.reason}` : ""}
                          </span>
                        </label>
                      ))}
                    </div>
                  ) : (
                    <p className="quiet">
                      {view.recommendationLabel
                        || "Facility options appear once the incident is assessed."}
                    </p>
                  )}
                  {view.why.length ? (
                    <details className="why">
                      <summary>Why this recommendation?</summary>
                      <table>
                        <thead>
                          <tr>
                            <th scope="col">Option</th>
                            <th scope="col">Projected</th>
                            <th scope="col">Spare</th>
                          </tr>
                        </thead>
                        <tbody>
                          {view.why.map((row) => (
                            <tr key={row.id}>
                              <th scope="row">{row.name}</th>
                              <td>{[row.projected, row.eta].filter(Boolean).join(", ") || "—"}</td>
                              <td>{row.spare || "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      {view.why[0].above || view.why[0].allowance ? (
                        <p>
                          {view.why[0].above ? `${view.why[0].above} above the limit so far. ` : ""}
                          {view.why[0].allowance ? `The allowance is ${view.why[0].allowance}.` : ""}
                        </p>
                      ) : null}
                    </details>
                  ) : null}
                </section>
              </div>
            </div>

            <footer className="action-bar" role="group" aria-label="Incident actions">
              {actionError ? <p className="form-error" role="alert">{actionError}</p> : null}
              {pendingAction ? <p className="pending" role="status">{PENDING[pendingAction]}</p> : null}
              {!pendingAction && view.terminalLabel ? <p className="locked">{view.terminalLabel}. Actions are off.</p> : null}
              {view.actions.qa ? <p className="pending">QA review pending</p> : null}
              {noActionYet ? <p className="locked">Pick and confirm appear when the workflow needs them.</p> : null}
              {showActions && view.actions.pick ? (
                <button
                  type="button"
                  className="btn primary"
                  disabled={!picked}
                  onClick={() => submit("pick_option", picked)}
                >
                  {picked ? `Pick ${pickedName}` : "Pick option"}
                </button>
              ) : null}
              {showActions && view.actions.confirm ? (
                <button type="button" className="btn primary" onClick={() => submit("confirm_transfer")}>
                  Confirm transfer
                </button>
              ) : null}
              {showQa ? (
                <>
                  <button
                    type="button"
                    className="btn primary"
                    onClick={() => submit("review_qa", { approved: true, disposition: "release" })}
                  >
                    Approve
                  </button>
                  <button
                    type="button"
                    className="btn danger"
                    onClick={() => submit("review_qa", { approved: false, disposition: "quarantine" })}
                  >
                    Reject — quarantine
                  </button>
                  <button
                    type="button"
                    className="btn danger"
                    onClick={() => submit("review_qa", { approved: false, disposition: "reject" })}
                  >
                    Reject
                  </button>
                </>
              ) : null}
              {showActions && view.actions.cancel ? (
                <button type="button" className="btn danger" onClick={() => setConfirming(true)}>
                  Cancel incident
                </button>
              ) : null}
            </footer>
          </>
        ) : null}

        {section !== "settings" && list.state !== "loading" && !current ? (
          <div className="detail-empty">
            <strong>No {metadata?.desk?.labels?.product?.toLowerCase() || "incident"} open</strong>
            <p>Pick an incident on the left to see its stage, readings, allowance, and options.</p>
          </div>
        ) : null}
      </main>

      <div className="toasts" role="status" aria-live="polite">
        {notice ? (
          <p className={`toast ${notice.tone}`} key={notice.stamp}>
            <span>{notice.text}</span>
            <button type="button" className="icon-btn" aria-label="Dismiss" onClick={() => setNotice(null)}>
              <Icon name="close" />
            </button>
          </p>
        ) : null}
      </div>

      {confirming && current ? (
        <div className="popup-backdrop" onClick={() => setConfirming(false)}>
          <div
            className="popup"
            role="dialog"
            aria-modal="true"
            aria-labelledby="cancel-title"
            aria-describedby="cancel-copy"
            onClick={(event) => event.stopPropagation()}
          >
            <h2 id="cancel-title">Cancel {shipment}?</h2>
            <p id="cancel-copy">Engagements stop and the shipment lock is released.</p>
            <div className="popup-actions">
              <button type="button" className="btn" autoFocus onClick={() => setConfirming(false)}>Keep open</button>
              <button type="button" className="btn danger solid" onClick={() => submit("cancel")}>Cancel incident</button>
            </div>
          </div>
        </div>
      ) : null}

      {infoOpen ? (
        <div className="popup-backdrop" onClick={() => setInfoOpen(false)}>
          <div
            className="popup"
            role="dialog"
            aria-modal="true"
            aria-labelledby="about-title"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="popup-head">
              <h2 id="about-title">How this desk works</h2>
              <button ref={closeRef} type="button" className="icon-btn" aria-label="Close" onClick={() => setInfoOpen(false)}>
                <Icon name="close" />
              </button>
            </div>
            <p>
              OERF uses the active domain pack to present incidents, units, stages, and settings for your tenant.
            </p>
            <ul>
              <li>The roadmap follows stages configured by the active domain pack.</li>
              <li>The allowance bar shows how many minutes the product can still spend out of range.</li>
              <li>Pick option, confirm transfer, and cancel are queued. The page updates when the incident changes. Cancel asks you to confirm.</li>
              <li>Tenant admins can edit settings using the active domain schema.</li>
              <li>Press / to search and the arrow keys to move through incidents.</li>
            </ul>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function queuedNote(action, optionName) {
  if (action === "pick_option" && optionName) {
    return `Pick ${optionName} requested`;
  }
  if (action === "cancel") {
    return "Cancel incident requested";
  }
  if (action === "confirm_transfer") {
    return "Confirm transfer requested";
  }
  if (action === "review_qa" && optionName) {
    return `QA review requested: ${optionName}`;
  }
  return "Action requested";
}

function reviewLabel(review) {
  if (!review || typeof review !== "object") {
    return "";
  }
  if (review.approved === true) {
    return "release";
  }
  return typeof review.disposition === "string" ? review.disposition : "";
}

function roleLabel(role) {
  if (role === "platform_admin") return "Platform admin";
  if (role === "tenant_admin") return "Tenant admin";
  return "Ops user";
}

function allIncidents(incidents, session) {
  if (session.state === "signed-out") {
    return { state: "error", message: "Sign in required" };
  }
  if (incidents == null) {
    return { state: "loading" };
  }
  if (incidents.error) {
    return { state: "error", message: incidents.error };
  }
  if (!Array.isArray(incidents) || incidents.length === 0) {
    return { state: "empty" };
  }
  return { state: "ready", incidents };
}

function optionClass(option, picked) {
  const names = ["option"];
  if (!option.feasible) names.push("blocked");
  if (option.recommended) names.push("recommended");
  if (picked) names.push("picked");
  return names.join(" ");
}
