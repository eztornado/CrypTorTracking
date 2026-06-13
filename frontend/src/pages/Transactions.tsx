import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, Movement } from "../api";
import { dateTime, eur, num, YEARS } from "../lib";

const TYPES = ["", "trade", "deposit", "withdrawal", "transfer", "staking", "airdrop", "interest", "reward"];

export default function Transactions() {
  const qc = useQueryClient();
  const [year, setYear] = useState<number | "">(2025);
  const [type, setType] = useState("");
  const [asset, setAsset] = useState("");
  const [onlyMissing, setOnlyMissing] = useState(false);

  const txs = useQuery({
    queryKey: ["txs", year, type, asset, onlyMissing],
    queryFn: () =>
      api.listTransactions({
        year: year || undefined, type: type || undefined,
        asset: asset || undefined, needs_price: onlyMissing || undefined, limit: 500,
      }),
  });

  const valuate = useMutation({
    mutationFn: ({ id, v }: { id: number; v: string }) => api.setValuation(id, v),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["txs"] }),
  });

  return (
    <div>
      <h1>Transacciones</h1>
      <p className="subtitle">Histórico normalizado. Haz clic en un valor “sin precio” para corregirlo.</p>

      <div className="card">
        <div className="row">
          <select value={year} onChange={(e) => setYear(e.target.value ? Number(e.target.value) : "")}>
            <option value="">Todos los años</option>
            {YEARS.map((y) => <option key={y} value={y}>{y}</option>)}
          </select>
          <select value={type} onChange={(e) => setType(e.target.value)}>
            {TYPES.map((t) => <option key={t} value={t}>{t ? t : "Todos los tipos"}</option>)}
          </select>
          <input placeholder="Activo (ej. SUI)" value={asset} onChange={(e) => setAsset(e.target.value)} />
          <label className="row" style={{ gap: 6 }}>
            <input type="checkbox" checked={onlyMissing} onChange={(e) => setOnlyMissing(e.target.checked)} />
            Solo sin precio
          </label>
        </div>
      </div>

      <div className="card" style={{ padding: 0 }}>
        <table>
          <thead>
            <tr>
              <th>Fecha</th><th>Tipo</th><th>Origen</th><th>Movimientos</th><th className="num">Valor EUR</th>
            </tr>
          </thead>
          <tbody>
            {(txs.data ?? []).map((tx) => (
              <tr key={tx.id}>
                <td className="muted">{dateTime(tx.datetime_utc)}</td>
                <td><span className={`pill ${tx.type}`}>{tx.type}</span></td>
                <td className="muted">
                  <span className="pill">{tx.source}</span>
                  {tx.wallet_label && <span style={{ marginLeft: 6 }}>{tx.wallet_label}</span>}
                </td>
                <td>
                  {tx.movements.map((m) => (
                    <div key={m.id} className="mono">
                      <span className={m.direction === "in" ? "pos" : m.direction === "out" ? "neg" : "muted"}>
                        {m.direction === "in" ? "+" : m.direction === "fee" ? "⛽" : "−"} {num(m.amount)} {m.symbol}
                      </span>
                    </div>
                  ))}
                </td>
                <td className="num">
                  {tx.movements.map((m) => (
                    <Valuation key={m.id} m={m} onSave={(v) => valuate.mutate({ id: m.id, v })} />
                  ))}
                </td>
              </tr>
            ))}
            {txs.data?.length === 0 && <tr><td colSpan={5} className="empty">Sin transacciones con esos filtros.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Valuation({ m, onSave }: { m: Movement; onSave: (v: string) => void }) {
  const [editing, setEditing] = useState(false);
  const [val, setVal] = useState(m.value_eur ?? "");
  if (editing) {
    return (
      <div className="row end" style={{ gap: 4 }}>
        <input style={{ width: 90 }} value={val} autoFocus onChange={(e) => setVal(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && (onSave(val), setEditing(false))} />
        <button className="btn sm" onClick={() => { onSave(val); setEditing(false); }}>✓</button>
      </div>
    );
  }
  if (m.needs_price) {
    return <div><span className="tag-need" onClick={() => setEditing(true)}>sin precio</span></div>;
  }
  return (
    <div onClick={() => setEditing(true)} style={{ cursor: "pointer" }}>
      {m.value_eur ? eur(Number(m.value_eur)) : "—"}
      {m.price_is_manual && <span className="muted"> ✎</span>}
    </div>
  );
}
