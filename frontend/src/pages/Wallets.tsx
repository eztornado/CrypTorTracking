import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, Chain } from "../api";
import { dateTime, truncate } from "../lib";

const CHAINS: Chain[] = ["linea", "base", "bsc", "arbitrum", "polygon", "avax", "hype", "solana", "sui", "hedera"];

export default function Wallets() {
  const qc = useQueryClient();
  const wallets = useQuery({
    queryKey: ["wallets"],
    queryFn: api.listWallets,
    // Poll while any wallet is mid-sync so progress updates live.
    refetchInterval: (q) =>
      (q.state.data ?? []).some((w) => w.sync_status === "running") ? 2000 : false,
  });
  const [label, setLabel] = useState("");
  const [address, setAddress] = useState("");
  const [chain, setChain] = useState<Chain>("linea");
  const [msg, setMsg] = useState<{ text: string; err?: boolean } | null>(null);

  const flash = (text: string, err = false) => {
    setMsg({ text, err });
    setTimeout(() => setMsg(null), 4000);
  };

  const create = useMutation({
    mutationFn: () => api.createWallet({ label, address, chain }),
    onSuccess: () => {
      setLabel(""); setAddress("");
      qc.invalidateQueries({ queryKey: ["wallets"] });
      flash("Wallet añadida.");
    },
    onError: (e: Error) => flash(e.message, true),
  });

  const sync = useMutation({
    mutationFn: ({ id, reset }: { id: number; reset?: boolean }) => api.syncWallet(id, reset),
    onSuccess: (_d, v) => {
      qc.invalidateQueries({ queryKey: ["wallets"] });
      flash(v.reset
        ? "Re-sync limpio iniciado: borra y vuelve a traer todo."
        : "Sincronización iniciada en segundo plano. El progreso se actualiza solo.");
    },
    onError: (e: Error) => flash(e.message, true),
  });

  const del = useMutation({
    mutationFn: (id: number) => api.deleteWallet(id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["wallets"] }); flash("Wallet eliminada."); },
  });

  const rename = useMutation({
    mutationFn: ({ id, label }: { id: number; label: string }) => api.renameWallet(id, label),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["wallets"] }); flash("Nombre actualizado."); },
    onError: (e: Error) => flash(e.message, true),
  });

  return (
    <div>
      <h1>Wallets</h1>
      <p className="subtitle">Añade direcciones on-chain y sincronízalas con la red.</p>

      <div className="card">
        <div className="row">
          <input placeholder="Etiqueta (ej. Linea principal)" value={label} onChange={(e) => setLabel(e.target.value)} style={{ flex: 1 }} />
          <input placeholder="Dirección" value={address} onChange={(e) => setAddress(e.target.value)} style={{ flex: 2 }} className="mono" />
          <select value={chain} onChange={(e) => setChain(e.target.value as Chain)}>
            {CHAINS.map((c) => <option key={c} value={c}>{c.toUpperCase()}</option>)}
          </select>
          <button className="btn" disabled={!label || !address || create.isPending} onClick={() => create.mutate()}>
            Añadir
          </button>
        </div>
        <p className="muted" style={{ margin: "10px 2px 0", fontSize: 12 }}>
          Las wallets EVM escanean <strong>todas</strong> las redes EVM (Linea, Base, Arbitrum,
          Polygon, AVAX…) automáticamente al sincronizar. BSC requiere un plan de pago de Etherscan.
        </p>
      </div>

      <div className="card" style={{ padding: 0 }}>
        <table>
          <thead>
            <tr>
              <th>Etiqueta</th><th>Cadena</th><th>Dirección</th>
              <th className="num">Tx</th><th>Últ. sync</th><th></th>
            </tr>
          </thead>
          <tbody>
            {(wallets.data ?? []).map((w) => (
              <tr key={w.id}>
                <td><WalletName label={w.label} onSave={(label) => rename.mutate({ id: w.id, label })} /></td>
                <td>
                  <div className="row" style={{ gap: 4 }}>
                    {(w.chains.length > 0 ? w.chains : w.chain ? [w.chain] : []).map((c) => (
                      <span key={c} className="pill">{c.toUpperCase()}</span>
                    ))}
                    {w.chains.length === 0 && !w.chain && <span className="muted">—</span>}
                  </div>
                </td>
                <td className="mono">{truncate(w.address)}</td>
                <td className="num">{w.tx_count.toLocaleString("es-ES")}</td>
                <td className="muted">
                  {w.sync_status === "running" ? (
                    <span style={{ color: "var(--accent)" }}>⟳ {w.sync_detail ?? "sincronizando…"}</span>
                  ) : w.sync_status === "error" ? (
                    <span className="neg" title={w.sync_detail ?? ""}>✕ error</span>
                  ) : w.last_synced_at ? (
                    dateTime(w.last_synced_at)
                  ) : (
                    "nunca"
                  )}
                </td>
                <td className="row end">
                  <button
                    className="btn sm secondary"
                    disabled={w.sync_status === "running"}
                    onClick={() => sync.mutate({ id: w.id })}
                  >
                    {w.sync_status === "running" ? "Sincronizando…" : "Sincronizar"}
                  </button>
                  <button
                    className="btn sm secondary"
                    disabled={w.sync_status === "running"}
                    title="Borra y vuelve a traer todo (usar tras el fix de Solana/Sui)"
                    onClick={() => {
                      if (confirm(`¿Re-sync limpio de "${w.label}"? Borra sus transacciones y las vuelve a traer.`))
                        sync.mutate({ id: w.id, reset: true });
                    }}
                  >
                    ↻ limpio
                  </button>
                  <button className="btn sm danger" onClick={() => del.mutate(w.id)}>Eliminar</button>
                </td>
              </tr>
            ))}
            {wallets.data?.length === 0 && (
              <tr><td colSpan={6} className="empty">Aún no hay wallets. Añade una arriba.</td></tr>
            )}
          </tbody>
        </table>
      </div>

      {msg && <div className={`toast ${msg.err ? "err" : ""}`}>{msg.text}</div>}
    </div>
  );
}

function WalletName({ label, onSave }: { label: string; onSave: (label: string) => void }) {
  const [editing, setEditing] = useState(false);
  const [val, setVal] = useState(label);

  const commit = () => {
    const next = val.trim();
    setEditing(false);
    if (next && next !== label) onSave(next);
    else setVal(label);
  };

  if (editing) {
    return (
      <input
        autoFocus
        value={val}
        style={{ width: 180 }}
        onChange={(e) => setVal(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit();
          if (e.key === "Escape") { setVal(label); setEditing(false); }
        }}
      />
    );
  }
  return (
    <span
      onClick={() => { setVal(label); setEditing(true); }}
      style={{ cursor: "pointer" }}
      title="Clic para renombrar"
    >
      {label} <span className="muted">✎</span>
    </span>
  );
}
