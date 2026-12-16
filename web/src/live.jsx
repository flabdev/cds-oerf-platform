import { useCallback, useEffect, useRef, useState } from "react";

import { App } from "./App.jsx";
import {
  absorbDeskEvent,
  acceptDeskEvent,
  deskSubscriptions,
  insertFetchedRow,
  mergeDeskRows,
  replaceIncidentRow,
  subscribeBody,
} from "./deskEvents.js";
import {
  initialDeskRefresh,
  noteDeskMessage,
  socketPresenceFromRefs,
  takeDeskPoll,
} from "./deskRefresh.js";
import {
  ACCESS_TOKEN_KEY,
  ID_TOKEN_KEY,
  VERIFIER_KEY,
  authFailure,
  authorizeUrl,
  clearStoredSession,
  createVerifier,
  exchangeOnce,
  loadIncident,
  loadIncidents,
  loadDrivers,
  assignDriverToShipment,
  removeAudienceDriver,
  loadDeskMetadata,
  principalFromIdToken,
  sendDashboard,
  shouldOpenSocket,
  signOutTarget,
  socketAuthFailed,
  stripAuthCode,
} from "./session.js";

export function LiveDesk({ config }) {
  const [idToken, setIdToken] = useState(() => tokenFromStorage());
  const [accessToken, setAccessToken] = useState(() => sessionStorage.getItem(ACCESS_TOKEN_KEY) || "");
  const [principal, setPrincipal] = useState(() => principalFromIdToken(tokenFromStorage()));
  const [incidents, setIncidents] = useState(null);
  const [metadata, setMetadata] = useState(null);
  const [selectedDomain, setSelectedDomain] = useState("");
  const [drivers, setDrivers] = useState([]);
  const [watchId, setWatchId] = useState("");
  const [presence, setPresence] = useState("");
  const [expired, setExpired] = useState(false);
  const incidentsRef = useRef(incidents);
  const signingOut = useRef(false);
  const socketRef = useRef([]);
  const watchRef = useRef(watchId);
  const tokenRef = useRef(idToken);
  const refreshRef = useRef(null);
  incidentsRef.current = incidents;
  watchRef.current = watchId;
  tokenRef.current = idToken;
  const redirectUri = window.location.origin;

  const expireSession = useCallback(() => {
    if (signingOut.current) {
      return;
    }
    clearStoredSession();
    setIdToken("");
    setAccessToken("");
    setWatchId("");
    setPresence("");
    setIncidents(null);
    setMetadata(null);
    setPrincipal(principalFromIdToken(""));
    setExpired(true);
  }, []);

  useEffect(() => {
    const code = new URLSearchParams(window.location.search).get("code");
    const verifier = sessionStorage.getItem(VERIFIER_KEY);
    if (!code || !verifier || signingOut.current) {
      return undefined;
    }
    let cancel = false;
    exchangeOnce({ ...config, redirectUri, code, verifier })
      .then((session) => {
        if (signingOut.current) {
          return;
        }
        sessionStorage.setItem(ID_TOKEN_KEY, session.idToken);
        sessionStorage.setItem(ACCESS_TOKEN_KEY, session.accessToken);
        sessionStorage.removeItem(VERIFIER_KEY);
        stripAuthCode(window.location, window.history.replaceState.bind(window.history));
        if (cancel) {
          return;
        }
        setIdToken(session.idToken);
        setAccessToken(session.accessToken);
        setPrincipal(principalFromIdToken(session.idToken));
      })
      .catch((error) => {
        sessionStorage.removeItem(VERIFIER_KEY);
        stripAuthCode(window.location, window.history.replaceState.bind(window.history));
        if (!cancel) {
          setIncidents({ error: error.message });
        }
      });
    return () => {
      cancel = true;
    };
  }, [config, redirectUri]);

  useEffect(() => {
    if (!principal.authenticated || !idToken) {
      return undefined;
    }
    let cancel = false;
    setIncidents(null);
    Promise.all([
      loadIncidents(config.apiUrl, idToken),
      loadDeskMetadata(config.apiUrl, idToken, fetch, selectedDomain),
      loadDrivers(config.apiUrl, idToken).catch(() => []),
    ])
      .then(([rows, value, roster]) => {
        if (!cancel && !signingOut.current) {
          setIncidents(rows);
          setMetadata(value);
          setDrivers(roster);
        }
      })
      .catch((error) => {
        if (cancel) {
          return;
        }
        if (authFailure(error)) {
          expireSession();
          return;
        }
        setIncidents({ error: error.message });
      });
    return () => {
      cancel = true;
    };
  }, [config.apiUrl, expireSession, principal.authenticated, idToken, selectedDomain]);

  useEffect(() => {
    function onPageShow(event) {
      if (!event.persisted || sessionStorage.getItem(ID_TOKEN_KEY)) {
        return;
      }
      signingOut.current = true;
      setIdToken("");
      setAccessToken("");
      setWatchId("");
      setPresence("");
      setIncidents(null);
      setMetadata(null);
      setPrincipal(principalFromIdToken(""));
    }
    window.addEventListener("pageshow", onPageShow);
    return () => window.removeEventListener("pageshow", onPageShow);
  }, []);

  useEffect(() => {
    if (!principal.authenticated || !idToken) {
      refreshRef.current = null;
      return undefined;
    }
    let cancel = false;
    let timer = 0;
    let state = initialDeskRefresh(Date.now());

    function arm() {
      window.clearTimeout(timer);
      timer = window.setTimeout(run, Math.max(0, state.nextPollAt - Date.now()));
    }

    function run() {
      const now = Date.now();
      const next = takeDeskPoll(state, now);
      if (next === null) {
        arm();
        return;
      }
      state = next;
      refreshOpen().finally(() => {
        if (!cancel) {
          arm();
        }
      });
    }

    async function refreshOpen() {
      if (signingOut.current) {
        return;
      }
      const token = tokenRef.current;
      const openId = watchRef.current;
      const seen = state.lastMessageAt;
      if (!token) {
        return;
      }
      try {
        const pending = [
          loadIncidents(config.apiUrl, token),
          openId ? loadIncident(config.apiUrl, token, openId) : Promise.resolve(null),
        ];
        const [rows, detail] = await Promise.all(pending);
        if (cancel || signingOut.current || state.lastMessageAt !== seen) {
          return;
        }
        setIncidents((current) => {
          const base = Array.isArray(rows) ? rows : current;
          return detail ? replaceIncidentRow(base, detail) : base;
        });
      } catch (error) {
        if (!cancel && authFailure(error)) {
          expireSession();
        }
      }
    }

    refreshRef.current = (at) => {
      state = noteDeskMessage(state, at);
      arm();
    };
    arm();
    return () => {
      cancel = true;
      window.clearTimeout(timer);
      refreshRef.current = null;
    };
  }, [config.apiUrl, expireSession, idToken, principal.authenticated]);

  useEffect(() => {
    if (!shouldOpenSocket({
      signingOut: signingOut.current,
      authenticated: principal.authenticated,
      accessToken,
      wsUrl: config.wsUrl,
    })) {
      setPresence("");
      return undefined;
    }
    const pending = new Set();
    let cancel = false;
    function syncSocketPresence() {
      if (!cancel && !signingOut.current) {
        setPresence(socketPresenceFromRefs(socketRef.current));
      }
    }
    setPresence("reconnecting");
    const sockets = deskSubscriptions(watchId).map((subscription) => {
      let opened = false;
      const socket = new WebSocket(`${config.wsUrl}?token=${encodeURIComponent(accessToken)}`);
      socket.addEventListener("open", () => {
        opened = true;
        if (signingOut.current) {
          socket.close(1000);
          return;
        }
        socket.send(JSON.stringify(subscribeBody(subscription.scope, subscription.incidentId)));
        syncSocketPresence();
      });
      socket.addEventListener("close", (event) => {
        socketRef.current = socketRef.current.filter((item) => item !== socket);
        syncSocketPresence();
        if (socketAuthFailed({
          opened,
          code: event.code,
          signingOut: signingOut.current || cancel,
        })) {
          expireSession();
        }
      });
      socket.addEventListener("message", (message) => {
      refreshRef.current?.(Date.now());
      const accepted = acceptDeskEvent(message.data, {
        tenantId: principal.tenantId,
        scope: subscription.scope,
        incidentId: subscription.incidentId,
      });
      if (!accepted) {
        return;
      }
      const snapshot = incidentsRef.current;
      if (!Array.isArray(snapshot)) {
        return;
      }
      const incidentId = accepted.incident.incident_id;
      if (snapshot.some((item) => item.incident_id === incidentId)) {
        setIncidents((current) => mergeDeskRows(current, accepted));
        if (accepted.kind === "update") {
          loadIncident(config.apiUrl, idToken, incidentId)
            .then((detail) => {
              if (!cancel && !signingOut.current) {
                setIncidents((current) => replaceIncidentRow(current, detail));
              }
            })
            .catch((error) => {
              if (!cancel && authFailure(error)) {
                expireSession();
              }
            });
        }
        return;
      }
      if (pending.has(incidentId)) {
        return;
      }
      pending.add(incidentId);
      absorbDeskEvent(snapshot, accepted, (id) => loadIncident(config.apiUrl, idToken, id))
        .then((next) => {
          if (cancel || signingOut.current) {
            return;
          }
          const fetched = Array.isArray(next)
            ? next.find((item) => item.incident_id === incidentId)
            : null;
          setIncidents((current) => insertFetchedRow(current, fetched));
        })
        .catch((error) => {
          if (!cancel && authFailure(error)) {
            expireSession();
          }
        })
        .finally(() => pending.delete(incidentId));
      });
      return socket;
    });
    socketRef.current = sockets;
    return () => {
      cancel = true;
      socketRef.current = [];
      for (const socket of sockets) {
        socket.close(1000);
      }
    };
  }, [
    accessToken,
    config.apiUrl,
    config.wsUrl,
    expireSession,
    idToken,
    principal.authenticated,
    principal.tenantId,
    watchId,
  ]);

  async function signIn() {
    signingOut.current = false;
    setExpired(false);
    const { verifier, challenge } = await createVerifier();
    sessionStorage.setItem(VERIFIER_KEY, verifier);
    window.location.assign(authorizeUrl({ ...config, redirectUri, challenge }));
  }

  function signOut() {
    signingOut.current = true;
    const sockets = socketRef.current;
    socketRef.current = [];
    for (const socket of sockets) {
      if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
        socket.close(1000);
      }
    }
    clearStoredSession();
    setIncidents(null);
    setMetadata(null);
    setWatchId("");
    setPresence("");
    setIdToken("");
    setAccessToken("");
    setPrincipal(principalFromIdToken(""));
    const target = signOutTarget({
      domain: config.domain,
      clientId: config.clientId,
      logoutUri: redirectUri,
    });
    if (target) {
      window.location.replace(target);
      return;
    }
    const next = new URL(window.location.href);
    next.search = "";
    next.hash = "";
    window.location.replace(next.toString());
  }

  async function submit(request) {
    try {
      // Await the body so validation results reach the caller instead of being dropped.
      return await sendDashboard(config.apiUrl, idToken, request);
    } catch (error) {
      if (authFailure(error)) {
        expireSession();
        return;
      }
      throw error;
    }
  }

  const refreshIncident = useCallback(async (incidentId) => {
    if (!incidentId || !idToken || signingOut.current) {
      return;
    }
    try {
      const detail = await loadIncident(config.apiUrl, idToken, incidentId);
      if (!signingOut.current) {
        setIncidents((current) => replaceIncidentRow(current, detail));
      }
    } catch (error) {
      if (authFailure(error)) {
        expireSession();
      }
    }
  }, [config.apiUrl, expireSession, idToken]);

  const refreshDrivers = useCallback(async () => {
    if (!idToken || signingOut.current) {
      return;
    }
    try {
      setDrivers(await loadDrivers(config.apiUrl, idToken));
    } catch (error) {
      if (authFailure(error)) {
        expireSession();
      }
    }
  }, [config.apiUrl, expireSession, idToken]);

  const assignDriver = useCallback(async (contactId, shipmentId) => {
    await assignDriverToShipment(config.apiUrl, idToken, shipmentId, contactId);
    await refreshDrivers();
  }, [config.apiUrl, idToken, refreshDrivers]);

  const removeDriver = useCallback(async (contactId) => {
    await removeAudienceDriver(config.apiUrl, idToken, contactId);
    await refreshDrivers();
  }, [config.apiUrl, idToken, refreshDrivers]);

  const canAdmin =
    principal.role === "tenant_admin" || principal.role === "platform_admin";

  async function select(incidentId) {
    if (signingOut.current) {
      return;
    }
    setWatchId(incidentId);
    try {
      const detail = await loadIncident(config.apiUrl, idToken, incidentId);
      if (signingOut.current) {
        return;
      }
      setIncidents((current) => replaceIncidentRow(current, detail));
    } catch (error) {
      if (authFailure(error)) {
        expireSession();
      }
    }
  }

  if (!principal.authenticated) {
    return (
      <main className="gate">
        <section className="gate-card">
          <div className="brand">
            <img className="brand-mark" src="/logo.png" alt="" />
            <span className="brand-name">
              OERF
              <small>Operations desk</small>
            </span>
          </div>
          {expired ? (
            <>
              <h1>Your session expired</h1>
              <p>Sign in again to keep working on your incidents.</p>
              <button type="button" className="send" onClick={signOut}>Sign in again</button>
            </>
          ) : (
            <>
              <h1>Sign in to the operations desk</h1>
              <p>You will see the open incidents for your tenant.</p>
              {incidents?.error ? <p className="note" role="alert">{incidents.error}</p> : null}
              <button type="button" className="send" onClick={signIn}>Sign in</button>
            </>
          )}
        </section>
      </main>
    );
  }

  return (
    <App
      principal={principal}
      incidents={incidents}
      metadata={metadata}
      domains={metadata?.domains || []}
      selectedDomain={selectedDomain || metadata?.domain || ""}
      onSelectDomain={setSelectedDomain}
      drivers={drivers}
      onSubmit={submit}
      onSelect={select}
      onSignOut={signOut}
      onRefresh={refreshIncident}
      onDriverAssign={canAdmin ? assignDriver : undefined}
      onDriverRemove={canAdmin ? removeDriver : undefined}
      presence={presence}
    />
  );
}

function tokenFromStorage() {
  return sessionStorage.getItem(ID_TOKEN_KEY) || "";
}
