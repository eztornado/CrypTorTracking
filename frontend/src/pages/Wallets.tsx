import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, Chain } from "../api";
import { dateTime, truncate } from "../lib";

const CHAINS: Chain[] = ["bsc", "base", "linea", "hype", "solana", "sui", "hedera"];

export default function Wallets() {
  const qc = useQueryClient();
  const wallets = useQuery({ queryKey: ["wallets"], queryFn: api.listWallets });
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
    mutationFn: (id: number) => api.syncWallet(id),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["wallets"] });
      flash(`Sincronizada: ${r.new_transactions} nuevas, ${r.skipped_existing} ya existentes.`);
    },
    onError: (e: Error) => flash(e.message, true),
  });

  const del = useMutation({
    mutationFn: (id: number) => api.deleteWallet(id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["wallets"] }); flash("Wallet eliminada."); },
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
                <td>{w.label}</td>
                <td><span className="pill">{w.chain?.toUpperCase()}</span></td>
                <td className="mono">{truncate(w.address)}</td>
                <td className="num">{w.tx_count.toLocaleString("es-ES")}</td>
                <td className="muted">{w.last_synced_at ? dateTime(w.last_synced_at) : "nunca"}</td>
                <td className="row end">
                  <button className="btn sm secondary" disabled={sync.isPending} onClick={() => sync.mutate(w.id)}>
                    {sync.isPending && sync.variables === w.id ? "Sincronizando…" : "Sincronizar"}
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
